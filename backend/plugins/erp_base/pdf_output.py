from types import SimpleNamespace

from django.core.exceptions import ValidationError as SourceValidationError
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from core.permissions import ApiPermission, field_access, scoped_queryset
from core.responses import success
from system.catalog import ENTITIES
from .models import PdfPrintSettings
from .pdf_forms import DISPATCH, DOCUMENTS, PUBLIC_FIELDS, PURCHASE_ORDER_NUMBER, REPORT_OUTPUTS
from .pdf_layout import page_layout, pdf_response
from .pdf_references import populate_references, reference_inputs
from .reports import FUNCTIONS, REPORTS, Reader, ReportInput, display_rows


ROW_LIMIT = 1000


def guard(request, path):
    scope = SimpleNamespace(user=request.user, method='GET', path=path)
    if not ApiPermission().has_permission(scope, None):
        raise PermissionDenied('没有此单据或报表的输出权限。')
    return scope


def columns_for(user, model, columns):
    access = field_access(user, model)
    return [(model.SOURCE_FIELDS[key], title) for key, title in columns
            if user.is_superuser or access.get(model.SOURCE_FIELDS[key], {}).get('is_query')]


def regions(entry):
    if entry.startswith('report:'):
        return {'columns': REPORTS[entry.removeprefix('report:')]['columns']}
    spec = DOCUMENTS[entry]
    return {key: spec[key] for key in ('head', 'columns') if spec.get(key)}


def settings_for(entry):
    stored = PdfPrintSettings.objects.filter(entry=entry).values_list('settings', flat=True).first()
    printing = REPORT_OUTPUTS[entry.removeprefix('report:')] if entry.startswith('report:') else DOCUMENTS[entry].get('printing', True)
    return {'enabled': True, 'printing': printing, 'paper': 'a4', 'orientation': 'auto',
            'regions': {key: list(dict(fields)) for key, fields in regions(entry).items()}, **(stored or {})}


def selected_fields(entry, region, settings):
    fields = dict(regions(entry)[region])
    return [(key, fields[key]) for key in settings['regions'][region] if key in fields]


def metadata(entry):
    settings = settings_for(entry)
    if entry.startswith('report:'):
        report = entry.removeprefix('report:')
        return {'enabled': settings['enabled'], 'printing': settings['printing'],
                'title': REPORTS[report]['title']}
    spec = DOCUMENTS[entry]
    from .pdf_sharing import public_base
    return {'enabled': settings['enabled'], 'printing': settings['printing'], 'title': spec['title'],
            'sharing': entry in PUBLIC_FIELDS and bool(public_base())}


def output_settings(entry):
    settings = settings_for(entry)
    if not settings['enabled']:
        raise PermissionDenied('此表单的 PDF 输出已关闭。')
    return settings


class PdfInput(serializers.Serializer):
    paper = serializers.ChoiceField(choices=['a4', 'a5'], required=False)
    orientation = serializers.ChoiceField(choices=['auto', 'portrait', 'landscape'], required=False)
    download = serializers.BooleanField(default=False)


def options(request, settings):
    form = PdfInput(data=request.query_params)
    form.is_valid(raise_exception=True)
    data = form.validated_data
    if data['download'] or not settings['printing']:
        return {'paper': 'a4', 'orientation': 'auto', 'download': True}
    return {'paper': data.get('paper', settings['paper']), 'orientation': data.get('orientation', settings['orientation']),
            'download': False}


class DocumentPdf(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, entry, pk):
        spec = DOCUMENTS[entry]
        from .pdf_sharing import active_shares, document_codes, shared_document

        settings = output_settings(entry)
        item = document_item(request, entry, pk, export=True)
        title = spec['title']
        share = None
        if entry == 'erp_production_sourcedyestuffweight':
            from .source_phase6_printing import WEIGHT_ENTRIES, before_print
            source_entry = item.entry_name
            if source_entry in WEIGHT_ENTRIES:
                try:
                    before_print(item, source_entry, request.user)
                except SourceValidationError as exc:
                    raise ValidationError(exc.message_dict) from exc
            title = {'NormalStuffWeight': '染色领料单', 'AddStuffWeight': '染色加料单',
                     'AfterNormalStuffWeight': '后处理领料单',
                     'NormalStuffWeight_Wash': '洗缸料单'}.get(source_entry, title)
        if request.query_params.get('customer_share') == 'true':
            share = get_object_or_404(active_shares(), entry=entry, document_id=pk)
            snapshot = shared_document(share)
            header, columns, rows, totals = (snapshot[key] for key in ('header', 'columns', 'rows', 'totals'))
        else:
            header, columns, rows, totals = document_data(request, entry, item, settings)
            header = [(title, value) for _, title, value in header]
        codes, header = document_codes(request, entry, item, header, share=share)
        footer = ['发货人 ____________________　　收货人 ____________________'] if entry == DISPATCH else ()
        return pdf_response(title, columns, rows, header=header, totals=totals, footer=footer,
                            codes=codes, row_code=spec.get('row_qr'), **options(request, settings))


def document_item(request, entry, pk, *, export=False):
    model = ENTITIES[entry]
    base = f'/api/system/{entry}/'
    query = scoped_queryset(model.objects.all(), guard(request, base + f'{pk}/'))
    if export:
        query = scoped_queryset(query, guard(request, base + 'export/'))
    return get_object_or_404(query, pk=pk)


def document_data(request, entry, item, settings):
    spec = DOCUMENTS[entry]
    header = [(key, title, getattr(item, key)) for key, title in
              columns_for(request.user, type(item), selected_fields(entry, 'head', settings))]
    columns, rows, totals = [], [], {}
    if spec.get('detail'):
        detail = ENTITIES[spec['detail']]
        scope = guard(request, '/api/system/' + spec['detail'] + '/')
        selected = selected_fields(entry, 'columns', settings)
        physical = dict(columns_for(request.user, detail, [(key, title) for key, title in selected if key != PURCHASE_ORDER_NUMBER]))
        columns = [(detail.SOURCE_FIELDS.get(key, key), title) for key, title in selected
                   if key == PURCHASE_ORDER_NUMBER or detail.SOURCE_FIELDS[key] in physical]
        references = Reader(request).materials
        inputs = reference_inputs(references, entry, detail, columns)
        if not inputs:
            columns = [(key, title) for key, title in columns if key != PURCHASE_ORDER_NUMBER]
        query = scoped_queryset(detail.objects.all(), scope)
        if spec['parent'] == 'series':
            from .source_business_updates import matching
            field = 'SheetSeries' if 'SheetSeries' in detail.SOURCE_FIELDS else 'Sheetseries'
            query = matching(query.filter(source_batch_id=item.source_batch_id), **{field: item.old_sheet_series}) if item.old_sheet_series else query.none()
        else:
            query = query.filter(**{spec['parent']: item})
        if columns:
            rows = list(query.order_by('pk').values(*dict.fromkeys([*physical, *inputs]))[:ROW_LIMIT + 1])
        if len(rows) > ROW_LIMIT:
            raise ValidationError(f'明细超过 {ROW_LIMIT} 行。')
        if inputs:
            populate_references(references, entry, item.source_batch_id, rows, inputs)
            rows = [{key: row.get(key) for key, _ in columns} for row in rows]
        for name in spec.get('total', ()):
            field = detail.SOURCE_FIELDS[name]
            if field in dict(columns):
                values = [row[field] for row in rows if row[field] is not None]
                if values:
                    totals[field] = sum(values)
    return header, columns, rows, totals


class ReportPdf(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, report):
        path = f'/api/plugins/erp/reports/{report}/'
        guard(request, path)
        guard(request, path + 'export/')
        entry = 'report:' + report
        settings = output_settings(entry)
        form = ReportInput(data=request.query_params)
        form.is_valid(raise_exception=True)
        reader = Reader(request)
        params = {**form.validated_data, 'page': 1, 'page_size': ROW_LIMIT}
        count, rows = FUNCTIONS[report](reader, params)
        if count > ROW_LIMIT:
            raise ValidationError(f'结果超过 {ROW_LIMIT} 行，请缩小筛选范围。')
        rows = display_rows(reader, report, rows)
        spec = REPORTS[report]
        columns = [(key, title) for key, title in selected_fields(entry, 'columns', settings)
                   if key not in ('SumProdQty', 'SumProdRolls', 'SumDlvQty', 'SumDlvRolls', 'DispatchAmount')
                   or key in reader.order_movement_columns]
        return pdf_response(spec['title'], columns, rows, **options(request, settings))


class SettingsInput(serializers.Serializer):
    enabled = serializers.BooleanField()
    printing = serializers.BooleanField(required=False)
    paper = serializers.ChoiceField(choices=['a4', 'a5'])
    orientation = serializers.ChoiceField(choices=['auto', 'portrait', 'landscape'])
    regions = serializers.DictField(child=serializers.ListField(child=serializers.CharField(), allow_empty=False))

    def validate(self, data):
        available = regions(self.context['entry'])
        if set(data['regions']) != set(available):
            raise ValidationError('请为各区域选择输出字段。')
        for region, selected in data['regions'].items():
            if len(set(selected)) != len(selected) or set(selected) - set(dict(available[region])):
                raise ValidationError('请选择此区域提供的输出字段。')
        columns = data['regions'].get('columns', [])
        page_layout('a4', 'landscape', columns)
        if data.get('printing', True):
            page_layout(data['paper'], data['orientation'], columns)
        return data


def entries():
    return {**{key: spec['title'] for key, spec in DOCUMENTS.items()},
            **{'report:' + report: REPORTS[report]['title'] for report in REPORT_OUTPUTS}}


class PdfConfiguration(APIView):
    permission_classes = [ApiPermission]

    def get(self, request):
        return success([{'entry': key, 'title': title, 'fields': regions(key), **settings_for(key)}
                        for key, title in entries().items()])

    def parse(self, request):
        entry = request.data.get('entry')
        if entry not in entries():
            raise ValidationError('此表单尚未接入 PDF 输出。')
        form = SettingsInput(data=request.data, context={'entry': entry})
        form.is_valid(raise_exception=True)
        return entry, form.validated_data

    def put(self, request):
        entry, data = self.parse(request)
        request._request.audit_data = {'entry': entry, **data}
        PdfPrintSettings.objects.update_or_create(entry=entry, defaults={'settings': data})
        return success(data, '打印列配置已保存')

    def delete(self, request):
        entry = request.query_params.get('entry')
        if entry not in entries():
            raise ValidationError('此表单尚未接入 PDF 输出。')
        request._request.audit_data = {'entry': entry}
        PdfPrintSettings.objects.filter(entry=entry).delete()
        return success(settings_for(entry), '已恢复默认')

    def post(self, request):
        entry, data = self.parse(request)
        columns = selected_fields(entry, 'columns', data) if 'columns' in data['regions'] else []
        header = [(label, '示例') for _, label in selected_fields(entry, 'head', data)] if 'head' in data['regions'] else []
        return pdf_response(entries()[entry] + '样张', columns, [{key: '示例' for key, _ in columns}],
                            paper=data['paper'] if data.get('printing', True) else 'a4',
                            orientation=data['orientation'] if data.get('printing', True) else 'auto', header=header)
