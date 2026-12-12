from collections import defaultdict
from dataclasses import asdict, dataclass
from mimetypes import guess_type
from pathlib import PurePosixPath
from types import SimpleNamespace
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.db import transaction
from django.db.models.functions import Trim, Upper
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.parsers import MultiPartParser

from core.permissions import ApiPermission, field_access, scoped_queryset
from core.responses import success
from plugins.erp_base.models import SourceDyeAttachment
from plugins.erp_base.source_documents import SourceRecord
from plugins.erp_base.source_execution_state import active
from system.catalog import ENTITIES
from system.serializers import validate_attachment_size

from . import posting
from .models import Voucher, VoucherAttachment, VoucherGenerationLog
from .views import FinanceView, validated


ATTACHMENTS = 'finance_vouchers:attachments'
FILE = 'finance_vouchers:attachment-file'
SOURCE = 'finance_vouchers:attachment-source'
SOURCE_MODELS = {model._meta.label: model for model in ENTITIES.values()
                 if issubclass(model, SourceRecord) and len(model.SOURCE_KEY) == 1}
SOURCE_FIELDS = ('old_data_table_name', 'old_field_values', 'old_file_path', 'old_file_name', 'old_file_size')


def storage(kind):
    root = settings.FINANCE_SOURCE_FILES_ROOT if kind == 'source' else settings.FINANCE_FILES_ROOT
    return FileSystemStorage(location=root)


def file_name(name):
    return PurePosixPath(name.replace('\\', '/')).name.replace('\r', '').replace('\n', '')


@dataclass(frozen=True)
class Original:
    kind: str
    id: int
    name: str
    key: str
    size: int | None
    mime: str

    @property
    def can_preview(self):
        return self.mime in {'application/pdf', 'image/jpeg', 'image/png', 'image/gif', 'image/webp', 'image/bmp'}

    def metadata(self):
        return {'kind': self.kind, 'id': self.id, 'name': self.name, 'size': self.size, 'preview': self.can_preview}

    def spool_record(self):
        return asdict(self)


def local_original(row):
    return Original('voucher', row.pk, row.name, row.storage_key, row.size, row.mime_type)


def source_scope(user, model, fields):
    entity = f'{model._meta.app_label}_{model._meta.model_name}'
    # The standard detail grant applies to every id in this bulk lookup.
    scope = SimpleNamespace(user=user, method='GET', path=f'/api/system/{entity}/{{id}}/')
    if not ApiPermission().has_permission(scope, None):
        return None
    access = field_access(user, model)
    if any(name in access and not access[name]['is_query'] for name in fields):
        return None
    return active(scoped_queryset(model.objects.all(), scope))


def old_original(row, prefix):
    name = file_name(row.old_file_name or '')
    path = (row.old_file_path or '').strip().replace('\\', '/')
    batch = row.source_batch_id or 'local'
    # The original path is metadata. Storage is partitioned by import batch and source document.
    parts = PurePosixPath(path)
    matched = (name and name not in {'.', '..'} and ':' not in name and parts.name == name
               and '..' not in parts.parts and '://' not in path)
    key = f'{batch}/{prefix}/{name}' if matched else ''
    return Original('source', row.pk, name, key, row.old_file_size, guess_type(name)[0] or 'application/octet-stream')


def source_originals(vouchers, user):
    originals, gaps = defaultdict(list), defaultdict(list)
    grouped = defaultdict(lambda: defaultdict(set))
    voucher_ids = [voucher.pk for voucher in vouchers if voucher.is_readonly_source]
    if not voucher_ids:
        return originals, gaps
    links = VoucherGenerationLog.objects.filter(voucher_id__in=voucher_ids, source_pk__isnull=False)
    oa_sources = defaultdict(set)
    equipment_sources = {}
    links_by_voucher = list(links.values_list('voucher_id', 'source_model', 'source_pk').distinct())
    oa_vouchers = {voucher_id for voucher_id, label, _ in links_by_voucher if label == 'erp_oa.OaInstance'}
    for voucher_id, label, source_id in links_by_voucher:
        if label == 'erp_oa.EquipmentAcceptance':
            equipment_sources[source_id] = voucher_id
            continue
        if label == 'erp_oa.OaInstance':
            oa_sources[source_id].add(voucher_id)
            continue
        if not label and voucher_id in oa_vouchers:
            continue
        if label in SOURCE_MODELS:
            grouped[label][source_id].add(voucher_id)
        else:
            gaps[voucher_id].append('源单原件关联待核对。')
    if equipment_sources:
        from plugins.erp_oa.equipment_models import EquipmentAcceptance
        for receipt in EquipmentAcceptance.objects.filter(pk__in=equipment_sources):
            for row in receipt.order.instance.attachments.filter(field_key=receipt.number).select_related('file'):
                file = row.file
                originals[equipment_sources[receipt.pk]].append(Original(
                    'source', file.pk, file_name(file.name), 'oa-file:' + file.url.name, file.size, file.mime_type))
    if oa_sources:
        from plugins.erp_oa.models import OaAttachment
        for row in OaAttachment.objects.filter(instance_id__in=oa_sources).select_related('file').order_by('file_id'):
            file = row.file
            original = Original('source', file.pk, file_name(file.name), 'oa-file:' + file.url.name,
                                file.size, file.mime_type)
            for voucher_id in oa_sources[row.instance_id]:
                if original not in originals[voucher_id]:
                    originals[voucher_id].append(original)
    attachments = source_scope(user, SourceDyeAttachment, SOURCE_FIELDS) if grouped else None
    if grouped and attachments is None:
        for group in grouped.values():
            for voucher_ids_by_source in group.values():
                for voucher_id in voucher_ids_by_source:
                    gaps[voucher_id].append('无源单附件查询权限。')
        return originals, gaps
    mapped = set()
    for label, links_by_source in grouped.items():
        model = SOURCE_MODELS[label]
        key_field = model.SOURCE_FIELDS[model.SOURCE_KEY[0]]
        heads = source_scope(user, model, (key_field,))
        if heads is None:
            continue
        refs = defaultdict(list)
        for pk, batch, key in heads.filter(pk__in=links_by_source).values_list('pk', 'source_batch_id', key_field):
            key = str(key).strip() if key is not None else ''
            if key not in {'.', '..', ''} and all(ch not in key for ch in ('/', '\\', ':')):
                refs[(batch, key.upper())].append((pk, key))
        table = model.SOURCE_TABLE
        matches = attachments.annotate(series=Upper(Trim('old_field_values'))).alias(table=Upper(Trim('old_data_table_name'))).filter(
            table__in=[table.upper(), f'{model.SOURCE_SCHEMA}.{table}'.upper()],
            series__in={ref for _, ref in refs},
        ).order_by('pk')
        for row in matches:
            for source_id, series in refs.get((row.source_batch_id, row.series), []):
                original = old_original(row, f'{model.SOURCE_SCHEMA}/{table}/{series}')
                for voucher_id in links_by_source[source_id]:
                    originals[voucher_id].append(original)
                    mapped.add((voucher_id, label, source_id))
    for label, links_by_source in grouped.items():
        for source_id, related_vouchers in links_by_source.items():
            for voucher_id in related_vouchers:
                if (voucher_id, label, source_id) not in mapped:
                    gaps[voucher_id].append('源单原件缺失、关联待核对或超出读取权限。')
    for voucher_id in voucher_ids:
        if voucher_id not in originals and voucher_id not in gaps:
            gaps[voucher_id].append('未找到可核实的源单原件关联。')
    return originals, gaps


def open_original(original):
    if not original.key:
        raise FileNotFoundError
    if original.kind == 'source' and original.key.startswith('oa-file:'):
        from plugins.erp_oa.attachments import open_file
        return open_file(original.key.removeprefix('oa-file:'))
    return storage(original.kind).open(original.key, 'rb')


def inline_type(stream, original):
    head = stream.read(12)
    stream.seek(0)
    signatures = {'application/pdf': b'%PDF-', 'image/jpeg': b'\xff\xd8\xff', 'image/png': b'\x89PNG\r\n\x1a\n',
                  'image/gif': b'GIF8', 'image/bmp': b'BM'}
    if original.mime == 'image/webp':
        return original.mime if head[:4] == b'RIFF' and head[8:12] == b'WEBP' else None
    signature = signatures.get(original.mime)
    return original.mime if signature and head.startswith(signature) else None


def original_response(request, original):
    try:
        stream = open_original(original)
    except OSError as exc:
        raise Http404('原件文件缺失。') from exc
    media = inline_type(stream, original) if request.query_params.get('preview') == '1' else None
    response = FileResponse(stream, as_attachment=media is None, filename=original.name,
                            content_type=media or 'application/octet-stream')
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def editable_voucher(book_id, voucher_id):
    try:
        voucher, _ = posting.locked_voucher(posting.lock_book(book_id), voucher_id)
    except Voucher.DoesNotExist as exc:
        raise Http404 from exc
    posting.require_draft(voucher)
    if voucher.is_readonly_source or voucher.correction == Voucher.Correction.RED:
        raise ValidationError('此凭证的附件只能从原业务单据查看。')
    return voucher


class Upload(serializers.Serializer):
    file = serializers.FileField(max_length=255, validators=[validate_attachment_size])

    def validate_file(self, upload):
        allowed = {'.pdf', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.ofd', '.xml',
                   '.xlsx', '.xls', '.docx', '.doc', '.csv', '.txt'}
        if PurePosixPath(file_name(upload.name).strip()).suffix.lower() not in allowed:
            raise serializers.ValidationError('不支持该凭证附件扩展名。')
        return upload


class VoucherAttachments(FinanceView):
    book_scope = True
    parser_classes = [MultiPartParser]

    def get(self, request, pk):
        voucher = get_object_or_404(Voucher, book=self.book(), pk=pk)
        grant = request.finance_grant
        own = [local_original(row).metadata() for row in voucher.attachments.all()]
        originals, gaps = source_originals([voucher], request.user) if grant.allows(SOURCE) else ({}, {})
        source = originals.get(pk, [])
        issues = list(gaps.get(pk, []))
        if any(not item.key for item in source):
            issues.append('源单附件已登记，原件路径待核对。')
        return success({'electronic_count': len(own), 'files': own,
                        'source_files': [item.metadata() for item in source if item.key],
                        'source_gaps': list(dict.fromkeys(issues))})

    def post(self, request, pk):
        upload = validated(Upload, request.data)['file']
        book = self.book()
        target = storage('voucher')
        key = None
        try:
            with transaction.atomic():
                voucher = editable_voucher(book.pk, pk)
                key = target.save(f'{voucher.pk}/{uuid4().hex}', upload)
                row = VoucherAttachment.objects.create(
                    audit_request=request, voucher=voucher, storage_key=key, name=file_name(upload.name),
                    size=upload.size, mime_type=guess_type(upload.name)[0] or 'application/octet-stream',
                )
        except Exception:
            if key:
                target.delete(key)
            raise
        return success(local_original(row).metadata())


class VoucherAttachmentFile(FinanceView):
    book_scope = True
    def get(self, request, pk, file_id):
        row = get_object_or_404(VoucherAttachment, voucher__book=self.book(), voucher_id=pk, pk=file_id)
        return original_response(request, local_original(row))

    def delete(self, request, pk, file_id):
        book = self.book()
        with transaction.atomic():
            voucher = editable_voucher(book.pk, pk)
            row = get_object_or_404(VoucherAttachment, voucher=voucher, pk=file_id)
            key = row.storage_key
            row.delete()
            transaction.on_commit(lambda: storage('voucher').delete(key))
        return success()


class VoucherSourceAttachment(FinanceView):
    book_scope = True
    def get(self, request, pk, file_id):
        voucher = get_object_or_404(Voucher, book=self.book(), pk=pk)
        originals, _ = source_originals([voucher], request.user)
        for original in originals.get(pk, []):
            if original.id == file_id:
                return original_response(request, original)
        raise Http404
