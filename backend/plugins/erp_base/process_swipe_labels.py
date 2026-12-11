"""Browser label preview and print requests from the old 601036 function."""
from base64 import b64encode

from django.apps import apps
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied

from .pdf_job_cards import LABEL_COLUMNS, STYLES, style_key
from .pdf_output import configured_styles, fixed_pdf, output_settings
from .pdf_production_labels import label_number, swipe_values
from .pdf_references import reference_lookup
from .process_swipe import location, one, recover, rows, work_rows
from .process_swipe_operations import document_job
from .reports import Reader
from .source_business_updates import matching
from .source_execution_state import require_available
from .source_material_display import normalize
from .source_phase6_qr_print import svg
from .source_services import lock_cards, write


LABELS = tuple(style for style, spec in STYLES.items() if spec[0] == 'SwipeLabelPrint')
LABEL_FIELDS = ('old_job_sheet_no', 'old_grade_id', 'old_cust_job_no', 'old_cust_color_num', 'old_color_num',
                'old_prod_idname', 'old_lot_no', 'old_pre_field1', 'old_cust_self_product', 'old_color_id',
                'old_customer_remarks', 'old_machine_id', 'old_emp_id', 'old_rpt_id')


def machine_display(reader, machine):
    code = normalize(machine)
    return reference_lookup(reader.materials, 'erp_base_sourcedyepmachine', None, [code],
                            'old_machine_id', 'old_name').get(code, machine)


def label_fields(reader, data, job, now):
    station, employee, _ = location(reader, data, now)
    work = work_rows(reader, job).filter(old_station_id=station.old_code).order_by('-old_start_time', '-pk').first()
    values = {name: getattr(job, name) for name in (
        'old_check_no', 'old_cust_color_num', 'old_cust_self_no', 'old_lot_no', 'old_pre_field1',
        'old_cust_self_product', 'old_color_id', 'old_color_num', 'old_cust_job_no',
    )}
    if data['template'] == 'H122':
        customer = one(matching(rows(reader, 'PCustomer', ('old_customer_id', 'old_remarks')),
                                CustomerID=job.old_customer_id), 'job', '找不到该工卡的唯一客户档案。')
        limit = apps.get_model('erp_warehouse', 'SourceDyeSwipeLabelPrint')._meta.get_field(
            'old_customer_remarks').max_length
        if customer.old_remarks and len(customer.old_remarks) > limit:
            raise ValidationError({'job': f'客户档案备注超过外厂标签的 {limit} 字限制，请核对客户档案。'})
        values['old_customer_remarks'] = customer.old_remarks
    product = reference_lookup(reader.materials, 'erp_base_sourcedyepgray', None, [normalize(job.old_prod_id)],
                               'old_gray_id', 'old_name_c').get(normalize(job.old_prod_id), job.old_prod_id)
    return {**values, 'old_prod_idname': product, 'old_job_sheet_no': job.old_sheet_no,
            'old_machine_id': work.old_machine_id if work else None, 'old_emp_id': employee.old_emp_id,
            'old_grade_id': data.get('grade') or None, 'old_rpt_id': data['template']}


def render(fields, now, settings, machine=None):
    from .pdf_job_cards import layouts

    template = fields['old_rpt_id']
    page = layouts()[template]['page']
    width, height = (int(page[key]) / 10 for key in ('PageWidth', 'PageHeight'))
    slots = settings['regions']['slots']
    job, grade = fields['old_job_sheet_no'], fields['old_grade_id'] or ''
    color = fields['old_cust_color_num'] or fields['old_color_num']
    day = timezone.localdate(now).isoformat()
    product = fields['old_cust_self_product']
    qr = None
    if template == 'R66-1':
        values = [('缸号', job), ('机台', machine), ('等级', grade)]
        if 'date' in slots:
            values.append(('日期', day))
    elif template == 'H120':
        values = [('批号', fields['old_lot_no']), ('规格', fields['old_prod_idname']),
                  ('捻度', fields['old_pre_field1']), ('等级/捻向', grade), ('日期', day)]
    elif template == 'H122':
        values = [('缸号', job), ('规格', product), ('色号', color),
                  ('颜色', fields['old_color_id']),
                  ('员工', fields['old_emp_id']), ('日期', day)]
        if 'remarks' in slots:
            values.insert(-2, ('备注', fields['old_customer_remarks']))
    else:
        values = [('缸号', job), ('规格', product), ('色号', color), ('颜色', fields['old_color_id']),
                  ('日期', day)]
        if 'employee' in slots:
            values.insert(-1, ('员工', (fields['old_emp_id'] or '')[2:6]))
        markup = svg(label_number(fields['old_cust_job_no'], job, grade),
                     {'Version': 'Version1', 'ErrorCorrectionLevel': 'M'})
        qr = 'data:image/svg+xml;base64,' + b64encode(markup.encode()).decode()
    return {'template': template, 'title': STYLES[template][1], 'width': width, 'height': height,
            'columns': LABEL_COLUMNS[template],
            'fields': [{'name': name, 'value': value} for name, value in values], 'qr': qr}


def preview(request, data):
    choices = configured_styles(LABELS)
    templates = [{**choice, 'copies': LABEL_COLUMNS[choice['id']]} for choice in choices]
    if not templates:
        return {'label': None, 'templates': []}
    if data['template'] not in {choice['id'] for choice in choices}:
        data = {**data, 'template': templates[0]['id']}
    reader, now = Reader(request), timezone.now()
    job = document_job(reader, data['job'])
    require_available(job)
    fields = label_fields(reader, data, job, now)
    return {'label': render(fields, now, output_settings(style_key(data['template'])),
                            machine_display(reader, fields['old_machine_id']) if data['template'] == 'R66-1' else None),
            'templates': templates}


def pdf(request, data):
    if 'request_id' in data:
        receipt = recover(request, {**data, 'operation': 'label'})
        if receipt['state'] != 'committed':
            raise NotFound('未找到本次标签打印请求。')
        result = receipt['result']
        model = apps.get_model('erp_warehouse', 'SourceDyeSwipeLabelPrint')
        item = get_object_or_404(model, pk=result['id'])
        fields = {name: getattr(item, name) for name in LABEL_FIELDS}
        machine = next((field['value'] for field in result['label']['fields'] if field['name'] == '机台'), None)
        now, copies = item.old_create_date or item.old_sheet_date, result['copies']
    else:
        reader, now = Reader(request), timezone.now()
        job = document_job(reader, data['job'])
        require_available(job)
        fields = label_fields(reader, data, job, now)
        copies = data.get('copies')
        machine = machine_display(reader, fields['old_machine_id']) if data['template'] == 'R66-1' else None
    style = fields['old_rpt_id']
    return fixed_pdf(style, swipe_values(fields, now, style, machine), download=data['download'], copies=copies)


def issue(request, data):
    settings = output_settings(style_key(data['template']))
    if not settings['printing']:
        raise PermissionDenied('此样式已关闭打印，可直接导出 PDF。')
    reader = Reader(request)
    job, = lock_cards([document_job(reader, data['job'])])
    document_job(reader, job.pk)
    require_available(job)
    now = timezone.now()
    fields = label_fields(reader, data, job, now)
    label = render(fields, now, settings,
                   machine_display(reader, fields['old_machine_id']) if data['template'] == 'R66-1' else None)
    model = apps.get_model('erp_warehouse', 'SourceDyeSwipeLabelPrint')
    item = write(model, {'_entry': 'SwipeLabelPrint', **fields, 'old_sheet_date': now,
                        'old_print_number': data['copies'], 'old_print_count': 1}, actor=request.user)
    return {'id': item.pk, 'number': item.old_sheet_no or item.old_sheet_series, 'copies': data['copies'],
            'label': label, 'state': 'requested'}
