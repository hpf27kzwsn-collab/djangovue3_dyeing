"""Data shared by the original weighing and swipe label layouts."""
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .pdf_references import reference_lookup
from .source_business_updates import matching
from .source_execution_state import active
from .source_material_display import MaterialNames, normalize


def label_number(customer_number, job_number, grade):
    return customer_number or (job_number or '') + (grade or '')


def weigh_values(request, item, style):
    names = MaterialNames(request)
    if not all(names.allowed(type(item), field) for field in ('old_job_sheet_no', 'old_grade_id')):
        raise PermissionDenied('缺少称重工卡号或等级的查询权限。')
    jobs = names.source('erp_production.SourceDyeJobSheet', ('old_sheet_no', 'old_cust_job_no'))
    jobs = jobs.filter(source_batch_id=item.source_batch_id)
    jobs = (jobs.filter(pk=item.source_parent_1_id) if item.source_parent_1_id
            else matching(jobs, SheetNo=item.old_job_sheet_no))
    jobs = list(active(jobs)[:2])
    if len(jobs) != 1:
        raise ValidationError({'JobSheetNo': '找不到本次实称对应的唯一可查询工卡。'})
    job = jobs[0]

    def value(row, field):
        return getattr(row, field) if names.allowed(type(row), field) else None

    check = value(item, 'old_check_no') or value(job, 'old_check_no')
    orders = names.source('erp_production.SourceDyeJobCombineOrder', ('old_sheet_series', 'old_check_no'))
    orders = matching(orders.filter(source_batch_id=job.source_batch_id), SheetSeries=job.old_sheet_series)
    if check:
        orders = matching(orders, CheckNo=check)
    orders = list(active(orders)[:2])
    if len(orders) > 1:
        raise ValidationError({'CheckNo': '此工卡有多条并缸订单，请核对实称记录的订单明细号。'})
    order = orders[0] if orders else job
    fabric = value(order, 'old_cust_fabric_name' if orders else 'old_cust_self_product')
    color = value(order, 'old_color_num') or value(job, 'old_color_num')
    result = {
        'CustFabricName': (fabric or '').replace('  ', ''),
        'ColorID': value(job, 'old_color_id'),
        'calculatedField1': timezone.localdate(),
        'calculatedField2': value(job, 'old_cust_color_num') or color,
        'calculatedField3': label_number(job.old_cust_job_no, job.old_sheet_no, item.old_grade_id),
    }
    if style == 'H010':
        customer = normalize(value(order, 'old_customer_id') or value(job, 'old_customer_id'))
        result['CustomerRemarks'] = reference_lookup(names, 'erp_base_sourcedyepcustomer',
            job.source_batch_id, [customer], 'old_customer_id', 'old_remarks').get(customer)
    return result


def swipe_values(fields, created_at, style, machine_name=None):
    job = fields['old_job_sheet_no']
    emp = fields['old_emp_id'] or ''
    color = fields['old_cust_color_num'] or fields['old_color_num']
    return {
        'JobSheetNo': job, 'MachineID_R': machine_name or fields['old_machine_id'],
        'GradeID': fields['old_grade_id'], 'EmpID': emp, 'CreateDate': created_at,
        'ProdIDName': fields['old_prod_idname'], 'LotNo': fields['old_lot_no'],
        'PreField1': fields['old_pre_field1'], 'CustSelfProduct': fields['old_cust_self_product'],
        'ColorID': fields['old_color_id'], 'CustomerRemarks': fields.get('old_customer_remarks'),
        'calculatedField4': label_number(fields['old_cust_job_no'], job, fields['old_grade_id']) if style == 'H121' else color,
        'calculatedField5': color, 'calculatedField6': emp[2:6],
    }
