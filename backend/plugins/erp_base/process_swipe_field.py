"""Field checks and single-report shift transfers from the swipe workstation."""
from uuid import uuid4

from django.apps import apps
from django.core.exceptions import ValidationError
from django.utils import timezone

from .business import record, snapshot
from .process_swipe import (enabled_at, employee_rows, members_for, one, rows, work_rows,
                             SubmissionConflict, work_summary)
from .process_swipe_operations import supervisor_work
from .reports import Reader
from .source_business_updates import matching
from .source_execution_state import active
from .source_machine_choice import member_machine_allowed
from .source_provenance import is_historical
from .source_services import write
from .source_shift_work import retain


def inspection_rows(reader, work):
    model = apps.get_model('erp_quality', 'SourceDyeWDefect')
    fields = ('old_sheet_no', 'old_job_sheet_no', 'old_wprocess_no', 'old_kind', 'old_defects',
              'old_check_desc', 'old_defect_rolls', 'old_defect_qty', 'old_result', 'old_defect_date')
    query = active(reader.source(model, fields))
    return matching(query, WProcessNo=work.old_wprocess_no, JobSheetNo=work.old_job_sheet_no)


def inspection_summary(item):
    return {'id': item.pk, 'number': item.old_sheet_no or item.old_sheet_series, 'kind': item.old_kind,
            'issue': item.old_defects, 'description': item.old_check_desc, 'result': item.old_result,
            'rolls': str(item.old_defect_rolls) if item.old_defect_rolls is not None else None,
            'weight': str(item.old_defect_qty) if item.old_defect_qty is not None else None,
            'date': item.old_defect_date.isoformat() if item.old_defect_date else None,
            'revision': item.update_datetime.isoformat() if item.update_datetime else None}


def target_shifts(reader, work, now):
    query = rows(reader, 'PShift', ('old_shift_id', 'old_name', 'old_class_id')).filter(
        old_station_id=work.old_station_id).exclude(old_sheet_status__in=(9, 10))
    return enabled_at(query.exclude(old_shift_id=work.old_shift_id), 'old_end_date', now)


def eligible_operators(members, work):
    if not work.old_machine_id:
        return members
    return [(member, name) for member, name in members
            if member_machine_allowed(work.old_station_id, member.old_machine_id, work.old_machine_id)]


def options(request, data):
    reader, now = Reader(request), timezone.now()
    work = one(work_rows(reader).filter(pk=data['work'], old_station_id=data['station']),
               'work', '找不到本站报工。')
    if data['kind'] == 'inspection':
        return {'records': [inspection_summary(item) for item in
                            inspection_rows(reader, work).order_by('-old_defect_date', '-pk')[:100]]}
    shifts = target_shifts(reader, work, now)
    if 'shift' not in data:
        return {'shifts': list(shifts.order_by('old_shift_id', 'pk').values('id', 'old_shift_id', 'old_name'))}
    shift = one(shifts.filter(pk=data['shift']), 'shift', '请选择本站其他有效班组。')
    members = eligible_operators(members_for(reader, shift, now), work)
    people = dict(employee_rows(reader, now).filter(old_emp_id__in=[member.old_emp_id for member, _ in members])
                  .values_list('old_emp_id', 'pk'))
    return {'members': [{'id': people[member.old_emp_id], 'code': member.old_emp_id, 'name': name}
                        for member, name in members if member.old_emp_id in people]}


def inspect_work(request, data):
    job, work = supervisor_work(request, data, allow_open=True)
    query = inspection_rows(Reader(request), work)
    if 'inspection' in data:
        item = one(query.select_for_update().filter(pk=data['inspection']), 'inspection', '异常记录已不存在或无权办理。')
        if is_historical(item) or item.old_kind not in ('自检', '互检'):
            raise ValidationError({'inspection': '请选择工作台新增的自检或互检记录。'})
        if item.update_datetime != data['inspection_revision']:
            raise SubmissionConflict('异常记录已变化，请刷新后再办理。')
        before = snapshot(item)
        item = write(type(item), {'old_result': data['result']}, instance=item, actor=request.user)
        record(item, 'swipe_inspection_result', before, request.user, data['result'])
    else:
        now = timezone.now()
        item = write(query.model, {
            '_entry': 'DPWDefect', 'old_kind': data['mode'], 'old_defects': data['issue'],
            'old_check_desc': data['description'], 'old_result': data['result'] or None,
            'old_defect_rolls': data['rolls'], 'old_defect_qty': data['weight'],
            'old_job_sheet_no': job.old_sheet_no, 'old_wprocess_no': work.old_wprocess_no,
            'old_process_no': work.old_process_no, 'old_process_id': work.old_process_id,
            'old_station_id': work.old_station_id, 'old_shift_id': work.old_shift_id,
            'old_emp_id': work.old_emp_id, 'old_machine_id': work.old_machine_id,
            'old_customer_id': job.old_customer_id, 'old_color_id': job.old_color_id,
            'old_color_num': job.old_color_num, 'old_prod_id': job.old_prod_id,
            'old_sheet_date': now, 'old_defect_date': now,
        }, actor=request.user)
    return inspection_summary(item)


def transfer_shift(request, data):
    _, work = supervisor_work(request, data, allow_open=True)
    reader, now = Reader(request), timezone.now()
    shift = one(target_shifts(reader, work, now).filter(pk=data['shift']), 'shift', '请选择本站其他有效班组。')
    roster = members_for(reader, shift, now)
    members = [member for member, _ in roster]
    employee = one(employee_rows(reader, now).filter(pk=data['employee']), 'employee', '目标员工已停用。')
    codes = [member.old_emp_id for member in members]
    eligible = {member.old_emp_id for member, _ in eligible_operators(roster, work)}
    if employee.old_emp_id not in eligible or len(codes) != len(set(codes)):
        raise ValidationError({'employee': '目标员工需要属于可办理的班组名单，班组成员不得重复。'})

    assignments = rows(reader, 'JobShiftEmp', ('old_emp_id', 'old_shift_id', 'old_wprocess_no'))
    original = matching(active(assignments.model.objects.all()), WProcessNo=work.old_wprocess_no,
                        JobSheetNo=work.old_job_sheet_no, ProcessID=work.old_process_id).filter(
                            old_process_no=work.old_process_no)
    if original.exclude(pk__in=assignments.values('pk')).exists():
        raise ValidationError({'work': '报工包含无权访问的班组人员，请由主管核对。'})
    before, operation = snapshot(work), str(uuid4())
    for member in original.select_for_update().order_by('pk'):
        retain(member, operation, request.user, data['reason'])
    original_facts = (work.old_machine_id, work.old_start_time, work.old_end_time, work.old_curr_rolls, work.old_curr_kg)
    changed = write(type(work), {'old_shift_id': shift.old_shift_id, 'old_class_id': shift.old_class_id,
                                'old_emp_id': employee.old_emp_id}, instance=work, actor=request.user,
                    work_members=members)
    changed.refresh_from_db()
    if original_facts != (changed.old_machine_id, changed.old_start_time, changed.old_end_time,
                          changed.old_curr_rolls, changed.old_curr_kg):
        raise ValidationError({'work': '调班触发了机台、时间或产量变更，已回滚，请核对该报工。'})
    record(changed, 'swipe_shift_transfer', before, request.user, data['reason'])
    return {'work': work_summary(changed), 'members': len(members)}
