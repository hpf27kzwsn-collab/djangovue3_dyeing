from datetime import timedelta
from secrets import token_urlsafe
from urllib.parse import urlsplit

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.views import APIView

from core.responses import success
from .models import PdfDocumentShare
from .pdf_forms import DISPATCH, DOCUMENTS, PUBLIC_FIELDS, QUOTE
from .pdf_layout import display
from .pdf_output import document_data, document_item, output_settings, settings_for
from system.catalog import ENTITIES


LEGACY_HEADERS = {
    DISPATCH: {'单号': 'old_sheet_no', '日期': 'old_sheet_date', '收货单位': 'old_customer_code'},
    QUOTE: {'表单编号': 'old_sheet_no', '单据日期': 'old_sheet_date', '客户': 'old_customer_id', '币别': 'old_currency_id'},
}
CUSTOMER_HEADERS = {DISPATCH: {'old_sheet_no': '送货单号', 'old_customer_code': '收货单位'}}


def public_base():
    url = urlsplit(settings.PUBLIC_BASE_URL)
    return settings.PUBLIC_BASE_URL if url.scheme == 'https' and url.hostname else ''


def active_shares():
    return PdfDocumentShare.objects.filter(expires_at__gt=timezone.now())


def share_url(share):
    return f'{public_base()}/share/{share.token}'


def document_codes(request, entry, item, header, *, share=None):
    spec = DOCUMENTS[entry]
    codes = []
    if spec.get('qr') and not share:
        from .pdf_output import columns_for
        code = columns_for(request.user, type(item), [(spec['qr'], '业务扫码')])
        if code and (value := getattr(item, code[0][0])):
            codes.append(('业务扫码', value))
    base = public_base()
    if not base:
        return codes, header
    if share:
        codes.append(('客户查看', share_url(share)))
    else:
        codes.append(('扫码查看', f'{base}/s/{entry}/{item.pk}'))
    if urlsplit(base).hostname.split('.')[0] == 'erp-test':
        header = [('环境', '测试环境'), *header]
    return codes, header


def readable_document(entry, header, columns, rows, totals, *, snapshot=False):
    header = ([{'key': key, 'value': display(value)} for key, _, value in header] if snapshot else
              [(label, display(value)) for _, label, value in header])
    return {'title': DOCUMENTS[entry]['title'], 'header': header,
            'columns': columns,
            'rows': [{key: display(value) for key, value in row.items()} for row in rows],
            'totals': {key: display(value) for key, value in totals.items()}}


def shared_document(share):
    entry = share.entry
    content = share.content
    fields = ENTITIES[entry]._meta
    aliases = CUSTOMER_HEADERS.get(entry, {})
    header = []
    for item in content['header']:
        if isinstance(item, dict):
            key, value = item['key'], item['value']
        else:
            old_title, value = item
            key = LEGACY_HEADERS[entry].get(old_title)
            if key is None:
                header.append((old_title, value))
                continue
        if entry == QUOTE and key == 'old_currency_id':
            continue
        header.append((aliases.get(key) or str(fields.get_field(key).verbose_name), value))
    detail = ENTITIES[DOCUMENTS[entry]['detail']]._meta
    column_aliases = {'old_lot_no': '成品批号'} if entry == DISPATCH else {}
    return {**content, 'header': header,
            'columns': [(key, column_aliases.get(key) or str(detail.get_field(key).verbose_name))
                        for key, _ in content['columns']]}


def private_response(data, *, audit=None):
    response = success(data)
    response['Cache-Control'] = 'private, no-store'
    if audit is not None:
        response.audit_result = audit
    return response


class EmployeeDocument(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, entry, pk):
        item = document_item(request, entry, pk)
        data = document_data(request, entry, item, settings_for(entry))
        return private_response(readable_document(entry, *data), audit={})


class ShareInput(serializers.Serializer):
    days = serializers.ChoiceField(choices=[1, 7, 30], default=7)


class DocumentSharing(APIView):
    permission_classes = [IsAuthenticated]

    def share_item(self, request, entry, pk):
        return document_item(request, entry, pk, export=True)

    def get(self, request, entry, pk):
        self.share_item(request, entry, pk)
        share = active_shares().filter(entry=entry, document_id=pk).first()
        data = {'url': share_url(share), 'expires_at': share.expires_at} if share and public_base() else {}
        return private_response(data, audit={})

    def post(self, request, entry, pk):
        item = self.share_item(request, entry, pk)
        if not public_base():
            raise ValidationError('配置 HTTPS 访问域名后才能签发分享链接。')
        output_settings(entry)
        form = ShareInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = document_data(request, entry, item, {'regions': PUBLIC_FIELDS[entry]})
        snapshot = readable_document(entry, *data, snapshot=True)
        share, _ = PdfDocumentShare.objects.update_or_create(entry=entry, document_id=pk, defaults={
            'token': token_urlsafe(24), 'expires_at': timezone.now() + timedelta(days=form.validated_data['days']),
            'content': snapshot,
        })
        return private_response({'url': share_url(share), 'expires_at': share.expires_at},
                                audit={'data': {'action': '签发客户分享', 'expires_at': share.expires_at}})

    def delete(self, request, entry, pk):
        self.share_item(request, entry, pk)
        PdfDocumentShare.objects.filter(entry=entry, document_id=pk).delete()
        return private_response({}, audit={'data': {'action': '撤销客户分享'}})


class PublicDocument(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        share = get_object_or_404(active_shares(), token=request.query_params.get('token'))
        response = private_response(shared_document(share), audit={})
        response['Referrer-Policy'] = 'no-referrer'
        return response
