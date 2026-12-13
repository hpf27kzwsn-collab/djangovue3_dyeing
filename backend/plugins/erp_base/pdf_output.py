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
from .pdf_forms import (COMPACT_DOCUMENTS, COMPANY_DOCUMENTS, DISPATCH, DOCUMENTS, LOT_WIDTH_DOCUMENTS,
                        PUBLIC_FIELDS, PURCHASE_ORDER_NUMBER, RECEIPT_DOCUMENTS, RECEIPT_HEADER_REFERENCES,
                        RECEIPT_UNIT, REPORT_OUTPUTS, SUPPLIER_LOT)
from .pdf_job_cards import (EXTERNAL_LABELS, JOB_DOCUMENT, JOB_ENTRIES, JOB_ENTRY_TITLES, MACHINE_DOCUMENT, QA_ONLY,
                            STYLES, STYLE_KEYS, TUBE_DOCUMENT, WEIGH_DOCUMENT, WEIGH_STYLES, WEIGHT_DOCUMENT,
                            card_options, card_pdf, card_values, sample_values, style_key)
from .pdf_layout import numbered_columns, page_layout, pdf_response
from .pdf_production_labels import weigh_values
from .pdf_remaining_labels import front_yarn_style, machine_values, package_values, tube_values
from .pdf_material_cards import weight_styles, weight_values
from .pdf_references import (apply_receipt_units, document_company, document_unit_value, populate_references, receipt_header_reference,
                             receipt_unit_inputs, receipt_unit_label, reference_inputs)
from .reports import FUNCTIONS, REPORTS, Reader, ReportInput, display_rows
from .source_lot_references import LOT_RECEIPT_TABLES, can_read_supplier_lot


ROW_LIMIT = 1000
LABEL_ENTRIES = {WEIGH_DOCUMENT: WEIGH_STYLES, TUBE_DOCUMENT: ('H020',), MACHINE_DOCUMENT: ('R153',)}


def guard(request, path):
    scope = SimpleNamespace(user=request.user, method='GET', path=path)
    if not ApiPermission().has_permission(scope, None):
        raise PermissionDenied('没有此单据或报表的输出权限。')
    return scope


def columns_for(user, model, columns):
    access = field_access(user, model)
    physical = ((model.SOURCE_FIELDS.get(key, key), title) for key, title in columns)
    return [(field, title) for field, title in physical if user.is_superuser or access.get(field, {}).get('is_query')]


def regions(entry):
    if entry in STYLE_KEYS:
        return {'slots': list(STYLES[STYLE_KEYS[entry]][3].items())}
    if entry.startswith('report:'):
        return {'columns': REPORTS[entry.removeprefix('report:')]['columns']}
    spec = DOCUMENTS[entry]
    return {key: spec[key] for key in ('head', 'columns') if spec.get(key)}


def settings_for(entry):
    stored = PdfPrintSettings.objects.filter(entry=entry).values_list('settings', flat=True).first() or {}
    if entry in STYLE_KEYS:
        style = STYLE_KEYS[entry]
        slots = dict(regions(entry)['slots'])
        selected = stored.get('regions', {}).get('slots', () if style in EXTERNAL_LABELS else slots)
        return {'enabled': True, 'printing': True, **stored,
                **({'enabled': False, 'printing': False} if style in QA_ONLY else {}),
                'regions': {'slots': [key for key in selected if key in slots]}}
    printing = REPORT_OUTPUTS[entry.removeprefix('report:')] if entry.startswith('report:') else DOCUMENTS[entry].get('printing', True)
    previous = stored.get('regions', {})
    selected = {}
    for region, fields in regions(entry).items():
        available = dict(fields)
        selected[region] = [key for key in previous.get(region, ()) if key in available] or list(available)
    return {'enabled': True, 'printing': printing, 'paper': 'a4', 'orientation': 'auto',
            **stored, 'regions': selected}


def selected_fields(entry, region, settings):
    fields = dict(regions(entry)[region])
    return [(key, fields[key]) for key in settings['regions'][region] if key in fields]


def metadata(entry):
    if entry in LABEL_ENTRIES:
        styles = LABEL_ENTRIES[entry]
        return {'enabled': any(settings_for(style_key(style))['enabled'] for style in styles),
                'title': JOB_ENTRY_TITLES[STYLES[styles[0]][0]], 'card_styles': True, 'batch_labels': True}
    settings = settings_for(entry)
    if entry.startswith('report:'):
        report = entry.removeprefix('report:')
        return {'enabled': settings['enabled'], 'printing': settings['printing'],
                'title': REPORTS[report]['title']}
    spec = DOCUMENTS[entry]
    from .pdf_sharing import public_base
    has_styles = entry in (JOB_DOCUMENT, WEIGHT_DOCUMENT)
    return {'enabled': has_styles or settings['enabled'], 'printing': settings['printing'], 'title': spec['title'],
            'sharing': entry in PUBLIC_FIELDS and bool(public_base()),
            **({'card_styles': True} if has_styles else {})}


def output_settings(entry):
    settings = settings_for(entry)
    if not settings['enabled']:
        raise PermissionDenied('此表单的 PDF 输出已关闭。')
    return settings


class PdfInput(serializers.Serializer):
    paper = serializers.ChoiceField(choices=['a4', 'a5'], required=False)
    orientation = serializers.ChoiceField(choices=['auto', 'portrait', 'landscape'], required=False)
    download = serializers.BooleanField(default=False)


class JobCardInput(serializers.Serializer):
    style = serializers.ChoiceField(choices=STYLES, required=False)
    business_entry = serializers.ChoiceField(choices=JOB_ENTRIES, required=False)


def job_card_input(request):
    form = JobCardInput(data=request.query_params)
    form.is_valid(raise_exception=True)
    return form.validated_data


class JobCardStyles(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        data = job_card_input(request)
        item = document_item(request, JOB_DOCUMENT, pk, export=True)
        styles, notice = card_options(item, data.get('business_entry'), request)
        ordinary = settings_for(JOB_DOCUMENT)
        choices = [{'id': '', 'title': '普通版', 'printing': ordinary['printing']}] if ordinary['enabled'] else []
        choices.extend(configured_styles(styles))
        return success({'styles': choices, 'notice': notice})


def configured_styles(styles):
    choices = []
    for style in styles:
        settings = settings_for(style_key(style))
        if settings['enabled']:
            choices.append({'id': style, 'title': STYLES[style][1], 'printing': settings['printing']})
    return choices


class RecordLabelStyles(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, entry, pk=None):
        if entry == WEIGHT_DOCUMENT:
            item = document_item(request, entry, pk, export=True)
            current = settings_for(entry)
            options = [{'id': '', 'title': '普通版', 'printing': current['printing']}] if current['enabled'] else []
            variants = weight_styles(item, request)
            notice = '此历史料单缺少可确认的入口类型，使用普通版。' if item.source_batch_id and not variants and options else ''
            return success({'styles': options + configured_styles(variants), 'notice': notice})
        records = label_records(request, entry, pk)
        first, *remaining = [label_styles(request, entry, item) for item in records]
        styles = configured_styles(style for style in first if all(style in options for options in remaining))
        return success({'styles': styles, 'notice': '' if styles or pk is not None else '已选记录没有共同启用的标签样式。'})


class RecordLabelPdf(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, entry, pk=None):
        records = label_records(request, entry, pk)
        form = PdfInput(data=request.query_params)
        form.is_valid(raise_exception=True)
        style = request.query_params.get('style')
        if any(style not in label_styles(request, entry, item) for item in records):
            raise ValidationError({'style': '请选择所有已选记录都适用的标签样式。'})
        download = form.validated_data['download']
        reader = {TUBE_DOCUMENT: tube_values, MACHINE_DOCUMENT: machine_values}.get(entry)
        if entry == WEIGH_DOCUMENT:
            reader = weigh_values if style in ('H009', 'H010') else package_values
        values = [reader(request, item, style) for item in records]
        return fixed_pdf(style, values[0], download=download, batch=values if pk is None else None)


def label_styles(request, entry, item):
    base = LABEL_ENTRIES[entry]
    variant = front_yarn_style(request, item) if entry == WEIGH_DOCUMENT else None
    return (*base, variant) if variant else base


def label_records(request, entry, pk):
    if pk is not None:
        return [document_item(request, entry, pk, export=True)]
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False, max_length=ROW_LIMIT)
    selected = ids.run_validation(request.query_params.get('ids', '').split(','))
    if len(set(selected)) != len(selected):
        raise ValidationError({'ids': '每条已选记录只输出一次。'})
    base = f'/api/system/{entry}/'
    authorized = scoped_queryset(ENTITIES[entry].objects.all(), guard(request, base + 'export/'))
    records = authorized.in_bulk(selected)
    if len(records) != len(selected):
        raise PermissionDenied('有选中的记录已移除或无权导出。')
    for identity in selected:
        if not scoped_queryset(authorized, guard(request, base + f'{identity}/')).filter(pk=identity).exists():
            raise PermissionDenied('有选中的记录无权查看。')
    return [records[identity] for identity in selected]


def fixed_pdf(style, values, *, download, copies=None, batch=None):
    settings = output_settings(style_key(style))
    if not download and not settings['printing']:
        raise PermissionDenied('此样式的打印预览已关闭，可直接导出 PDF。')
    return card_pdf(style, settings, values, download=download, copies=copies, batch=batch)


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

        item = document_item(request, entry, pk, export=True)
        if entry == WEIGHT_DOCUMENT and (style := request.query_params.get('style')):
            if style not in weight_styles(item, request):
                raise ValidationError({'style': '此领料单不适用所选的打印样式。'})
            form = PdfInput(data=request.query_params)
            form.is_valid(raise_exception=True)
            download = form.validated_data['download']
            if not download:
                from .source_phase6_printing import before_print
                try:
                    before_print(item, item.entry_name, request.user)
                except SourceValidationError as exc:
                    raise ValidationError(exc.message_dict) from exc
            return fixed_pdf(style, weight_values(request, item, style), download=download)
        if entry == JOB_DOCUMENT:
            data = job_card_input(request)
            if style := data.get('style'):
                styles, _ = card_options(item, data.get('business_entry'), request)
                if style not in styles:
                    raise ValidationError({'style': '此工卡不适用所选的打印样式。'})
                form = PdfInput(data=request.query_params)
                form.is_valid(raise_exception=True)
                return fixed_pdf(style, card_values(request, item, style), download=form.validated_data['download'])
        settings = output_settings(entry)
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
            header = [(title, document_unit_value(entry, key, value)) for key, title, value in header]
            rows = [{key: document_unit_value(entry, key, value) for key, value in row.items()} for row in rows]
        codes, header = document_codes(request, entry, item, header, share=share)
        footer = ['发货人 ____________________　　收货人 ____________________'] if entry == DISPATCH else ()
        compact_head = entry in COMPACT_DOCUMENTS
        company = document_company(Reader(request).materials, item) if entry in COMPANY_DOCUMENTS and not share else ''
        return pdf_response(title, columns, rows, header=header, totals=totals, footer=footer,
                            codes=codes, row_code=spec.get('row_qr'), compact_head=compact_head,
                            company=company, business_detail=share is None, measure_lot_columns=entry in LOT_WIDTH_DOCUMENTS,
                            **options(request, settings))


def document_item(request, entry, pk, *, export=False):
    model = ENTITIES[entry]
    base = f'/api/system/{entry}/'
    query = scoped_queryset(model.objects.all(), guard(request, base + f'{pk}/'))
    if export:
        query = scoped_queryset(query, guard(request, base + 'export/'))
    return get_object_or_404(query, pk=pk)


def document_data(request, entry, item, settings):
    spec = DOCUMENTS[entry]
    references = Reader(request).materials
    selected_head = selected_fields(entry, 'head', settings)
    virtual = RECEIPT_HEADER_REFERENCES if entry in RECEIPT_DOCUMENTS else {}
    allowed_head = dict(columns_for(request.user, type(item), [(key, title) for key, title in selected_head if key not in virtual]))
    header = []
    for key, title in selected_head:
        if key in virtual:
            if (value := receipt_header_reference(references, item, key)) is not None:
                header.append((key, title, value))
        elif (field := item.SOURCE_FIELDS.get(key, key)) in allowed_head:
            header.append((field, title, getattr(item, field)))
    columns, rows, totals = [], [], {}
    if spec.get('detail'):
        detail = ENTITIES[spec['detail']]
        scope = guard(request, '/api/system/' + spec['detail'] + '/')
        selected = selected_fields(entry, 'columns', settings)
        derived = {PURCHASE_ORDER_NUMBER, RECEIPT_UNIT}
        lot_sources = LOT_RECEIPT_TABLES.get(detail.SOURCE_TABLE)
        include_supplier_lot = SUPPLIER_LOT in dict(selected) and can_read_supplier_lot(references, detail)
        if include_supplier_lot:
            derived.add(SUPPLIER_LOT)
        elif lot_sources:
            selected = [(key, title) for key, title in selected if key != SUPPLIER_LOT]
        physical = dict(columns_for(request.user, detail, [(key, title) for key, title in selected if key not in derived]))
        columns = [(detail.SOURCE_FIELDS.get(key, key), title) for key, title in selected
                   if key in derived or detail.SOURCE_FIELDS.get(key, key) in physical]
        inputs = reference_inputs(references, entry, detail, columns)
        unit_inputs = receipt_unit_inputs(references, entry, detail, dict(columns))
        if not inputs:
            columns = [(key, title) for key, title in columns if key != PURCHASE_ORDER_NUMBER]
        from .source_execution_state import active
        from .source_provenance import is_historical
        query = scoped_queryset(detail.objects.all(), scope)
        if not is_historical(item):
            query = active(query)
        if spec['parent'] == 'series':
            from .source_business_updates import matching
            field = 'SheetSeries' if 'SheetSeries' in detail.SOURCE_FIELDS else 'Sheetseries'
            query = matching(query.filter(source_batch_id=item.source_batch_id), **{field: item.old_sheet_series}) if item.old_sheet_series else query.none()
        else:
            query = query.filter(**{spec['parent']: item})
        if columns:
            origin_inputs = ['source_batch_id', 'old_rece_sheet_no'] if include_supplier_lot else []
            fields = dict.fromkeys([*physical, *inputs, *unit_inputs, *origin_inputs])
            rows = list(query.order_by('pk').values(*fields)[:ROW_LIMIT + 1])
        if len(rows) > ROW_LIMIT:
            raise ValidationError(f'明细超过 {ROW_LIMIT} 行。')
        if inputs:
            populate_references(references, entry, item.source_batch_id, rows, inputs)
        if include_supplier_lot:
            from .source_lot_references import receipt_for_reference, supplier_lot

            lots = {}
            for row in rows:
                key = (row['source_batch_id'], row['old_rece_sheet_no'])
                if key not in lots:
                    receipt = receipt_for_reference(references, *key, tables=lot_sources)
                    lots[key] = supplier_lot(references, receipt)
                row[SUPPLIER_LOT] = lots[key]
        total_units = apply_receipt_units(references, entry, item.source_batch_id, rows, unit_inputs)
        for name in spec.get('total', ()):
            field = detail.SOURCE_FIELDS[name]
            if field in dict(columns):
                counted = [row for row in rows if row[field] is not None]
                if field in total_units:
                    units = {receipt_unit_label(row.get(total_units[field])) for row in counted}
                    if len(units) != 1 or not next(iter(units)):
                        continue
                if counted:
                    totals[field] = sum(row[field] for row in counted)
        rows = [{key: row.get(key) for key, _ in columns} for row in rows]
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
        entry = self.context['entry']
        available = regions(entry)
        if set(data['regions']) != set(available):
            raise ValidationError('请为各区域选择输出字段。')
        for region, selected in data['regions'].items():
            if len(set(selected)) != len(selected) or set(selected) - set(dict(available[region])):
                raise ValidationError('请选择此区域提供的输出字段。')
        selected = selected_fields(entry, 'columns', data) if 'columns' in available else []
        if entry in DOCUMENTS and selected:
            detail = ENTITIES[DOCUMENTS[entry]['detail']]
            selected = numbered_columns([(detail.SOURCE_FIELDS.get(key, key), title) for key, title in selected])
        columns = selected
        page_layout('a4', 'landscape', columns)
        if data.get('printing', True):
            page_layout(data['paper'], data['orientation'], columns)
        return data


class CardSettingsInput(serializers.Serializer):
    enabled = serializers.BooleanField()
    printing = serializers.BooleanField()
    regions = serializers.DictField(child=serializers.ListField(child=serializers.CharField()))

    def validate_enabled(self, value):
        style = STYLE_KEYS[self.context['entry']]
        if value and style in QA_ONLY:
            raise ValidationError(QA_ONLY[style])
        return value

    def validate_regions(self, value):
        slots = value.get('slots', ())
        if set(value) != {'slots'} or len(slots) != len(set(slots)) or set(slots) - set(dict(regions(self.context['entry'])['slots'])):
            raise ValidationError('请选择此样式提供的字段槽位。')
        return value


def entries():
    return {**{key: spec['title'] for key, spec in DOCUMENTS.items()},
            **{key: STYLES[style][1] for key, style in STYLE_KEYS.items()},
            **{'report:' + report: REPORTS[report]['title'] for report in REPORT_OUTPUTS}}


class PdfConfiguration(APIView):
    permission_classes = [ApiPermission]

    def get(self, request):
        return success([{'entry': key, 'title': title, 'fields': regions(key), **settings_for(key),
                         **self.card_metadata(key)}
                        for key, title in entries().items()])

    @staticmethod
    def card_metadata(key):
        if key not in STYLE_KEYS:
            return {}
        style = STYLE_KEYS[key]
        business, _, size, _, _ = STYLES[style]
        base = JOB_DOCUMENT if business in JOB_ENTRIES else WEIGHT_DOCUMENT if business.endswith('StuffWeight') else None
        return {'business': business, 'business_title': JOB_ENTRY_TITLES[business], 'size': size, 'style': style,
                **({'base_entry': base} if base else {}), **({'pending': QA_ONLY[style]} if style in QA_ONLY else {})}

    def parse(self, request):
        entry = request.data.get('entry')
        if entry not in entries():
            raise ValidationError('此表单尚未接入 PDF 输出。')
        serializer = CardSettingsInput if entry in STYLE_KEYS else SettingsInput
        form = serializer(data=request.data, context={'entry': entry})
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
        if entry in STYLE_KEYS:
            style = STYLE_KEYS[entry]
            return card_pdf(style, data, sample_values(style))
        columns = selected_fields(entry, 'columns', data) if 'columns' in data['regions'] else []
        header = [(label, '示例') for _, label in selected_fields(entry, 'head', data)] if 'head' in data['regions'] else []
        spec = DOCUMENTS.get(entry, {})
        if spec.get('detail'):
            detail = ENTITIES[spec['detail']]
            columns = [(detail.SOURCE_FIELDS.get(key, key), title) for key, title in columns]
            total_fields = {detail.SOURCE_FIELDS[key] for key in spec.get('total', ())}
        else:
            total_fields = set()
        row = {key: 12 if key in total_fields else '示例' for key, _ in columns}
        totals = {key: value for key, value in row.items() if key in total_fields}
        return pdf_response(entries()[entry] + '样张', columns, [row] if columns else [], totals=totals,
                            paper=data['paper'] if data.get('printing', True) else 'a4',
                            orientation=data['orientation'] if data.get('printing', True) else 'auto', header=header,
                            compact_head=entry in COMPACT_DOCUMENTS,
                            measure_lot_columns=entry in LOT_WIDTH_DOCUMENTS,
                            company='示例单位' if entry in COMPANY_DOCUMENTS else '', business_detail=entry in DOCUMENTS)
