"""Attendance, dye registration and supervisor actions for the swipe workstation."""
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from .business import record, snapshot
from .numbering import lock_model
from .process_swipe import (SubmissionConflict, jobs, location, one, rows, selected_shift, station_employee,
                             weighted_work_quantity, work_rows, work_summary, zero_time)
from .reports import Reader
from .source_business_updates import matching
from .source_execution_state import active, require_available
from .source_phase4_triggers import clears_work_quantity, work_quantity_definition
from .source_provenance import is_historical
from .source_services import lock_cards, write
from .source_work_delete import delete_shift_record
from .source_work_progress import actual_time


def attendance_rows(reader, employee):
    return matching(rows(reader, 'WWorkRecord', ('old_work_record_no', 'old_emp_id', 'old_shift_id',
        'old_start_time', 'old_end_time', 'old_work_time', 'old_remarks')), EmpID=employee.old_emp_id)


def open_attendance(visible, employee, *, lock=False):
    query = matching(active(visible.model.objects), EmpID=employee.old_emp_id).filter(
        old_start_time__gt=zero_time()).filter(Q(old_end_time__isnull=True) | Q(old_end_time=zero_time()))
    records = list((query.select_for_update() if lock else query).order_by('pk')[:2])
    if records and (len(records) != 1 or is_historical(records[0]) or not visible.filter(pk=records[0].pk).exists()):
        raise ValidationError({'direction': '未签退记录需要由有权限的人员核对。'})
    return records[0] if records else None


def attendance_summary(item):
    return {'id': item.pk, 'number': item.old_work_record_no, 'shift': item.old_shift_id,
            'start': item.old_start_time.isoformat() if actual_time(item.old_start_time) else None,
            'end': item.old_end_time.isoformat() if actual_time(item.old_end_time) else None,
            'hours': str(item.old_work_time) if item.old_work_time is not None else None,
            'remarks': item.old_remarks}


def attendance_status(request, data):
    reader, now = Reader(request), timezone.now()
    station, employee = station_employee(reader, data, now)
    shift = selected_shift(reader, station, employee, data['shift'], now) if 'shift' in data else None
    query = attendance_rows(reader, employee)
    item = open_attendance(query, employee)
    if item is None and shift:
        item = matching(query, ShiftID=shift.old_shift_id).order_by('-old_curr_time', '-pk').first()
    return {'employee': employee.old_name, 'shift': shift.old_name if shift else None,
            'record': attendance_summary(item) if item else None}


def clock(request, data):
    reader = Reader(request)
    model = apps.get_model('erp_production', 'SourceDyeWWorkRecord')
    lock_model(model)
    now = timezone.now()
    station, employee = station_employee(reader, data, now)
    opened = open_attendance(attendance_rows(reader, employee), employee, lock=True)
    if data['direction'] == 'in':
        shift = selected_shift(reader, station, employee, data['shift'], now)
        if opened:
            raise ValidationError({'direction': '该员工已有未签退的考勤，请先核对。'})
        item = write(model, {'_entry': 'DPWWorkRecord', 'old_emp_id': employee.old_emp_id,
            'old_shift_id': shift.old_shift_id,
            'old_curr_date': timezone.make_aware(datetime.combine(timezone.localdate(now), time.min)),
            'old_start_time': now, 'old_curr_time': now, 'old_work_time': Decimal('0.00'),
            'old_remarks': '已签到'}, actor=request.user)
    else:
        if opened is None:
            raise ValidationError({'direction': '找不到该员工可签退的签到记录。'})
        start = opened.old_start_time
        if start > now:
            raise ValidationError({'direction': '签到时间晚于当前时间，请核对考勤。'})
        hours = (Decimal(str((now - start).total_seconds())) / Decimal(3600)).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP)
        item = write(model, {'old_end_time': now, 'old_curr_time': now, 'old_work_time': hours,
                             'old_remarks': '已签退'}, instance=opened, actor=request.user)
    return {'record': attendance_summary(item)}


def document_job(reader, job_id):
    query = jobs(reader).filter(source_batch__isnull=True, pk=job_id).exclude(
        old_sheet_status=9).exclude(old_sheet_no__isnull=True).exclude(old_sheet_no='')
    return one(query, 'job', '找不到可办理的本地工卡或工卡已作废。')


def dye_registration(request, data):
    reader = Reader(request)
    job, = lock_cards([document_job(reader, data['job'])])
    document_job(reader, job.pk)
    require_available(job)
    now = timezone.now()
    station, _, shift = location(reader, data, now)
    if not (data['rolls'] or data['weight']):
        raise ValidationError({'quantity': '请填写实际登记粒数或重量。'})
    work = work_rows(reader, job).filter(old_station_id=station.old_code).order_by('-old_start_time', '-pk').first()
    model = rows(reader, 'JobSheetRegister', ('old_job_sheet_no', 'old_rolls', 'old_weight_qty')).model
    fields = {name: getattr(job, name) for name in (
        'old_customer_id', 'old_prod_id', 'old_color_e', 'old_color_id', 'old_color_num',
        'old_cust_color_num', 'old_cust_self_no', 'old_cust_self_product', 'old_business_unit_id',
    )}
    item = write(model, {'_entry': 'JobSheetRegister', **fields, 'old_job_sheet_no': job.old_sheet_no,
        'old_sheet_date': now, 'old_shift_id': shift.old_shift_id, 'old_dept_id': shift.old_dept_id,
        'old_machine_no': work.old_machine_id if work else None, 'old_rolls': data['rolls'],
        'old_weight_qty': data['weight'], 'old_remarks': data['remarks']}, actor=request.user)
    return {'id': item.pk, 'number': item.old_sheet_series, 'job': job.old_sheet_no}


def supervisor_work(request, data, *, allow_open=False):
    reader = Reader(request)
    query = work_rows(reader).filter(pk=data['work'], old_station_id=data['station'])
    first = one(query, 'work', '找不到本站可办理的报工记录。')
    job = one(matching(jobs(reader).exclude(old_sheet_status=9), SheetNo=first.old_job_sheet_no),
              'job', '找不到唯一可办理的工卡。')
    job, = lock_cards([job])
    require_available(job)
    work = one(query.select_for_update(), 'work', '报工已撤回或没有权限。')
    eligible = actual_time(work.old_end_time) or (allow_open and actual_time(work.old_start_time))
    if is_historical(work) or is_historical(job) or not eligible:
        message = '请选本站已开工的新 ERP 报工。' if allow_open else '请选本站已完工的新 ERP 报工。'
        raise ValidationError({'work': message})
    if work.update_datetime != data['revision']:
        raise SubmissionConflict('报工已发生变更，请刷新查询后再办理。')
    return job, work


def correct(request, data):
    _, work = supervisor_work(request, data)
    if work.old_station_id=='06' and work.old_dye_state in ('1','2','4','5','6','7'):
        raise ValidationError({'work':'染色过程动作不登记合格产量。'})
    definition = work_quantity_definition(work.old_station_id, work.old_process_id)
    if clears_work_quantity(work.old_station_id, definition):
        raise ValidationError({'quantity': '该工序按计产规则保留零产量。'})
    before = snapshot(work)
    quantities = weighted_work_quantity(work.old_station_id, work.old_process_id, data['weight'])
    work = write(type(work), {'old_curr_rolls': data['rolls'], 'old_curr_kg': data['weight'],
                             **{work.SOURCE_FIELDS[field]: value for field, value in quantities.items()}},
                 instance=work, actor=request.user)
    record(work, 'swipe_quantity_correction', before, request.user, data['reason'])
    work.refresh_from_db()
    return {'work': work_summary(work)}


def withdraw(request, data):
    job, work = supervisor_work(request, data)
    later = matching(active(type(work).objects), JobSheetNo=job.old_sheet_no).filter(
        old_process_no__gt=work.old_process_no)
    if later.exists():
        raise ValidationError({'work': '已有后续工序报工，请先处理后续记录。'})
    inspections = apps.get_model('erp_quality', 'SourceDyeWDefect').objects.filter(old_kind__in=('自检', '互检'))
    if matching(active(inspections), WProcessNo=work.old_wprocess_no, JobSheetNo=job.old_sheet_no).exists():
        raise ValidationError({'work': '该报工已有现场异常记录，请先处理关联质量记录。'})
    number = work.old_wprocess_no
    if work.old_station_id=='06':
        for module,name in [('erp_warehouse','ProdIn'),('erp_warehouse','SemiInDetail')]:
            model=apps.get_model(module,'SourceDye'+name)
            if 'JobSheetNo' in model.SOURCE_FIELDS and matching(active(model.objects.all()),JobSheetNo=job.old_sheet_no).exists():
                raise ValidationError({'work':'已有完工入库，请先核对原入库单。'})
    delete_shift_record(work, request.user, 'trigger', data['reason'])
    return {'number': number, 'withdrawn': True}
