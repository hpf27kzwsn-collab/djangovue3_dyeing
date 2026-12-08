"""Browser label preview and print requests from the old 601036 function."""
from base64 import b64encode

from django.apps import apps
from django.core.exceptions import ValidationError
from django.utils import timezone

from .process_swipe import location, one, rows, work_rows
from .process_swipe_operations import document_job
from .reports import Reader
from .source_business_updates import matching
from .source_execution_state import require_available
from .source_phase6_qr_print import svg
from .source_services import lock_cards, write


# Physical dimensions and column count come from the old label XML.
LABELS = {
    'H121': ('小标签（本厂）', 102, 19, 3),
    'H122': ('小标签（外厂）', 102, 19, 3),
    'H120': ('小标签（批号）', 102, 26, 3),
    'R66-1': ('刷卡打印标签', 83.8, 32, 1),
}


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
    return {**values, 'old_prod_idname': job.old_prod_id, 'old_job_sheet_no': job.old_sheet_no,
            'old_machine_id': work.old_machine_id if work else None, 'old_emp_id': employee.old_emp_id,
            'old_grade_id': data.get('grade') or None, 'old_rpt_id': data['template']}


def render(fields, now):
    template = fields['old_rpt_id']
    title, width, height, columns = LABELS[template]
    job, grade = fields['old_job_sheet_no'], fields['old_grade_id'] or ''
    display_job = fields['old_cust_job_no'] or job + grade
    color = fields['old_cust_color_num'] or fields['old_color_num']
    day = timezone.localdate(now).isoformat()
    product = fields['old_cust_self_product'] or fields['old_prod_idname']
    qr = None
    if template == 'R66-1':
        values = [('缸号', job), ('机台', fields['old_machine_id']), ('等级', grade), ('日期', day)]
    elif template == 'H120':
        values = [('批号', fields['old_lot_no']), ('规格', fields['old_prod_idname']),
                  ('捻度', fields['old_pre_field1']), ('等级/捻向', grade), ('日期', day)]
    elif template == 'H122':
        values = [('缸号', display_job), ('规格', product), ('色号', color),
                  ('颜色', fields['old_color_id']), ('备注', fields['old_customer_remarks']),
                  ('员工', fields['old_emp_id']), ('日期', day)]
    else:
        values = [('缸号', job), ('规格', product), ('色号', color), ('颜色', fields['old_color_id']),
                  ('员工', (fields['old_emp_id'] or '')[2:6]), ('日期', day)]
        markup = svg(display_job, {'Version': 'AutoVersion', 'ErrorCorrectionLevel': 'M'})
        qr = 'data:image/svg+xml;base64,' + b64encode(markup.encode()).decode()
    return {'template': template, 'title': title, 'width': width, 'height': height, 'columns': columns,
            'fields': [{'name': name, 'value': value} for name, value in values], 'qr': qr}


def preview(request, data):
    reader, now = Reader(request), timezone.now()
    job = document_job(reader, data['job'])
    require_available(job)
    return {'label': render(label_fields(reader, data, job, now), now),
            'templates': [{'id': key, 'title': layout[0], 'copies': layout[3]} for key, layout in LABELS.items()]}


def issue(request, data):
    reader = Reader(request)
    job, = lock_cards([document_job(reader, data['job'])])
    document_job(reader, job.pk)
    require_available(job)
    now = timezone.now()
    fields = label_fields(reader, data, job, now)
    label = render(fields, now)
    model = apps.get_model('erp_warehouse', 'SourceDyeSwipeLabelPrint')
    item = write(model, {'_entry': 'SwipeLabelPrint', **fields, 'old_sheet_date': now,
                        'old_print_number': data['copies'], 'old_print_count': 1}, actor=request.user)
    return {'id': item.pk, 'number': item.old_sheet_no or item.old_sheet_series, 'copies': data['copies'],
            'label': label, 'state': 'requested'}
