"""The 601001 workstation uses the existing production records and save effects."""
import hashlib
import json
from datetime import datetime, time

from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q, Sum
from django.db.models.functions import RTrim, Upper
from django.utils import timezone
from rest_framework.exceptions import APIException

from .models import ProcessSwipeReceipt
from .reports import Reader
from .source_business_updates import matching
from .source_execution_state import active, require_available
from .source_machine_choice import choices
from .source_phase4_triggers import ZERO_QUANTITY_STATIONS, clears_work_quantity, quantity_definitions
from .source_provenance import is_historical
from .source_services import lock_cards, write
from .source_site_work import create_record
from .source_station_schedule import require_loading_slot
from .source_work_progress import SWIPE_OPEN_PLAN_PROCESSES, actual_time


STATION_PROCESSES = {
    '01': ('GX00', 'GX14', 'GX15'),
    '02': ('GX01', 'GX13', 'GX11'),
    '03': ('GX03', 'GX04'),
    '06': ('GX07',),
    '08': ('GX08', 'GX09', 'GX12', 'GX16'),
}
UNLOADING_PREDECESSORS = {'GX14': 'GX00', 'GX13': 'GX01'}
WEIGHTED_PROCESSES = {('02', 'GX13'): '加捻下机', ('03', 'GX03'): '装缸'}
DYE_ACTIONS = {'partial':'3','start':'1','handover':'2','finish':'3','scrap':'4','pause':'5','resume':'6','recolor':'7'}
SWIPE_ACTIONS = ('once', 'repeat', *DYE_ACTIONS)
MASTER_MODELS = {'PFieldValid', 'HEmployee', 'PShift', 'PShiftEmp', 'PProcess', 'PMachine', 'PCustomer'}


def zero_time():
    return timezone.make_aware(datetime(1900, 1, 1))


class SubmissionConflict(APIException):
    status_code = 409
    default_detail = '该提交编号已用于其他操作，请刷新工作台。'


def rows(reader, name, fields=()):
    app = 'erp_base' if name in MASTER_MODELS else 'erp_production'
    return active(reader.source(apps.get_model(app, 'SourceDye' + name), fields))


def one(query, field, message):
    items = list(query[:2])
    if len(items) != 1:
        raise ValidationError({field: message})
    return items[0]


def enabled_at(query, field, now):
    return query.exclude(**{field + '__gt': zero_time(), field + '__lte': now})


def stations(reader, now):
    return enabled_at(rows(reader, 'PFieldValid', ('old_code', 'old_name')).filter(
        old_field_type='Station', old_code__in=STATION_PROCESSES).exclude(old_is_stop=True), 'old_stop_date', now)


def employee_rows(reader, now):
    query = rows(reader, 'HEmployee', ('old_emp_id', 'old_name', 'old_rfid'))
    return enabled_at(enabled_at(query, 'old_out_date', now), 'old_stop_date', now)


def shift_options(reader, station, employee, now):
    memberships = rows(reader, 'PShiftEmp', ('old_emp_id', 'old_shift_id'))
    codes = memberships.filter(old_emp_id=employee.old_emp_id).values('old_shift_id')
    return enabled_at(rows(reader, 'PShift', ('old_shift_id', 'old_name', 'old_class_id')).filter(
        old_shift_id__in=codes, old_station_id=station).exclude(old_sheet_status__in=(9, 10)), 'old_end_date', now)


def members_for(reader, shift, now):
    members = list(rows(reader, 'PShiftEmp', ('old_emp_id', 'old_shift_id', 'old_post', 'old_effi_rate')).filter(
        old_shift_id=shift.old_shift_id).order_by('pk'))
    people = {employee.old_emp_id: employee.old_name for employee in
              employee_rows(reader, now).filter(old_emp_id__in=[member.old_emp_id for member in members])}
    return [(member, people[member.old_emp_id]) for member in members if member.old_emp_id in people]


def jobs(reader, *extra_fields):
    return rows(reader, 'JobSheet', ('old_sheet_no', 'old_bar_code', 'old_customer_id', 'old_color_num',
                                     'old_color_id', 'old_spec', 'old_pre_rolls', 'old_pre_vat_qty', *extra_fields))


def job_options(reader):
    return jobs(reader).filter(source_batch__isnull=True).exclude(old_sheet_status__in=(9, 10)).exclude(
        old_sheet_no__isnull=True).exclude(old_sheet_no='')


def card_summary(job):
    return {'id': job.pk, 'number': job.old_sheet_no, 'customer': job.old_customer_id,
            'color_number': job.old_color_num, 'color': job.old_color_id, 'spec': job.old_spec,
            'rolls': job.old_pre_rolls, 'weight': job.old_pre_vat_qty}


def station_employee(reader, data, now):
    station = one(stations(reader, now).filter(old_code=data['station']), 'station', '请选择启用的站别。')
    employee = one(employee_rows(reader, now).filter(pk=data['employee']), 'employee', '员工已停用或不可办理。')
    return station, employee


def selected_shift(reader, station, employee, shift_id, now):
    return one(shift_options(reader, station.old_code, employee, now).filter(pk=shift_id),
               'shift', '请确认该员工在本站的有效班组。')


def location(reader, data, now):
    station, employee = station_employee(reader, data, now)
    shift = selected_shift(reader, station, employee, data['shift'], now)
    return station, employee, shift


def job_lines(reader, job, *extra_fields):
    return rows(reader, 'JobProcess', ('old_process_id', 'old_process_no', 'old_station_id',
                                      'old_status', 'old_start_time', 'old_end_time', *extra_fields)).filter(
        Q(source_parent_1=job) | Q(source_parent_1__isnull=True, old_sheet_series=job.old_sheet_series))


def work_rows(reader, job=None):
    query = rows(reader, 'WProcess', ('old_wprocess_no', 'old_job_sheet_no', 'old_process_id', 'old_process_no',
                                     'old_station_id', 'old_machine_id', 'old_shift_id', 'old_emp_id',
                                     'old_start_time', 'old_end_time', 'old_curr_rolls', 'old_curr_kg', 'old_dye_state'))
    return query if job is None else matching(query, JobSheetNo=job.old_sheet_no)


def work_summary(work):
    return {'id': work.pk, 'dye_state':work.old_dye_state, 'number': work.old_wprocess_no, 'job': work.old_job_sheet_no,
            'process': work.old_process_id, 'sequence': work.old_process_no, 'station': work.old_station_id,
            'machine': work.old_machine_id, 'shift': work.old_shift_id, 'employee': work.old_emp_id,
            'start': work.old_start_time.isoformat() if actual_time(work.old_start_time) else None,
            'end': work.old_end_time.isoformat() if actual_time(work.old_end_time) else None,
            'revision': work.update_datetime.isoformat() if work.update_datetime else None,
            'adjustable': not is_historical(work) and actual_time(work.old_end_time),
            'field_work': not is_historical(work) and actual_time(work.old_start_time),
            'rolls': str(work.old_curr_rolls) if work.old_curr_rolls is not None else None,
            'weight': str(work.old_curr_kg) if work.old_curr_kg is not None else None}


def planned_action(line, records, station):
    if line.old_process_id == 'GX15':
        return None
    if station == '08' and line.old_process_id == 'GX08' and line.old_status == '1' and records and all(
            record['end'] and record['station'] == station for record in records):
        return 'repeat'
    if station=='06' and records:
        latest=max(records, key=lambda r:(r['start'] or '',r['id']))
        if latest.get('dye_state')=='3' and line.old_status=='5':
            return 'start'
        if latest.get('dye_state')=='5':
            return 'resume'
        if latest.get('dye_state') in ('1','2','6'):
            return 'finish'
    if len(records) > 1 or any(record['end'] for record in records) or actual_time(line.old_end_time) or line.old_status == '1':
        return None
    if (station, line.old_process_id) in SWIPE_OPEN_PLAN_PROCESSES and line.old_status == '5':
        return None if records else 'once'
    if station != '06':
        return None if records or actual_time(line.old_start_time) else 'once'
    if records and records[0]['start']:
        return 'finish'
    return None if records or actual_time(line.old_start_time) else 'start'


def cards_with_material(reader, jobs):
    cards = [card_summary(job) for job in jobs]
    codes = dict(reader.materials.source('erp_production.SourceDyeJobSheet', ['old_prod_id']).filter(
        pk__in=[card['id'] for card in cards]).values_list('pk', 'old_prod_id'))
    from collections import defaultdict
    names=defaultdict(set)
    customers=reader.materials.source('erp_base.SourceDyePCustomer',['old_customer_id','old_short_name','old_cust_kind_id'])
    for code,name in customers.filter(old_cust_kind_id='0',old_customer_id__in={c['customer'] for c in cards}).values_list(
            'old_customer_id','old_short_name'):
        if name:
            names[code].add(name)
    for card in cards:
        matches=names[card['customer']]
        card['customer_name']=next(iter(matches)) if len(matches)==1 else None
        card['material_code'] = codes.get(card['id'])
    reader.materials.decorate('gray', cards, 'material_code')
    return cards


def card_context(reader, job, station):
    history = [work_summary(work) for work in work_rows(reader, job).order_by('old_process_no', 'pk')]
    lines = list(job_lines(reader, job).order_by('old_process_no', 'pk'))
    names = dict(rows(reader, 'PProcess', ('old_process_id', 'old_name')).filter(
        old_process_id__in={line.old_process_id for line in lines}).values_list('old_process_id', 'old_name'))
    options = []
    for line in lines:
        matching = [work for work in history if work['sequence'] == line.old_process_no and
                    work['process'] == line.old_process_id]
        in_station = line.old_station_id == station.old_code and line.old_process_id in STATION_PROCESSES[station.old_code]
        action = planned_action(line, matching, station.old_code) if in_station and job.old_sheet_status != 10 else None
        options.append({'id': line.pk, 'sequence': line.old_process_no, 'code': line.old_process_id,
                        'name': names.get(line.old_process_id), 'station': line.old_station_id,
                        'status': line.old_status, 'action': action,
                        'pending_confirmation': in_station and line.old_process_id == 'GX15',
                        'weight_required': in_station and (station.old_code, line.old_process_id) in WEIGHTED_PROCESSES,
                        'machine': max(matching,key=lambda r:(r['start'] or '',r['id']))['machine'] if action == 'finish' else None})
    return {'card': cards_with_material(reader, [job])[0], 'processes': options, 'history': history}


def eligible_process(reader, job, station, process_id, now):
    line = one(job_lines(reader, job).filter(pk=process_id, old_station_id=station.old_code,
               old_process_id__in=STATION_PROCESSES[station.old_code]), 'process', '该工序不在本站的工卡路线中。')
    definition = one(enabled_at(rows(reader, 'PProcess', ('old_process_id', 'old_to_input_machine',
                     'old_to_input_qty')).filter(old_process_id=line.old_process_id, old_station_id=station.old_code),
                     'old_stop_date', now), 'process', '工序资料停用、缺失或重复。')
    return line, definition


def machines_for(reader, station, employee, shift, job, line, now):
    def scoped(table, module):
        fields = ('old_machine_id', 'old_name') if table == 'PMachine' else ()
        return rows(reader, table, fields)

    report = choices(job.old_sheet_no, shift.old_shift_id, employee.old_emp_id, line.old_process_id, now,
                     query=scoped, diagnostics=False)
    if report['blocked']:
        raise ValidationError({'machine': '工卡或员工的机台配置存在异常。'})
    enabled = enabled_at(rows(reader, 'PMachine', ('old_machine_id', 'old_name')).filter(
        old_station_id=station.old_code).exclude(old_is_stop=True), 'old_stop_date', now)
    codes = report['rows']
    return [{'code': row.old_machine_id, 'name': row.old_name} for row in
            enabled.filter(old_machine_id__in=codes).order_by('old_machine_id', 'pk')]


def configure(request, data):
    reader, now, lookup = Reader(request), timezone.now(), data['lookup']
    if lookup == 'stations':
        return {'stations': list(stations(reader, now).order_by('old_code').values('old_code', 'old_name'))}
    if lookup == 'employee':
        station = one(stations(reader, now).filter(old_code=data['station']), 'station', '请选择启用的站别。')
        if not data['value'].strip():
            raise ValidationError({'value': '请刷员工卡或输入工号。'})
        field = 'old_rfid' if data['mode'] == 'card' else 'old_emp_id'
        employee = one(employee_rows(reader, now).filter(**{field: data['value']}), 'employee',
                       '员工未找到、已停用，或标识对应多名员工。')
        shifts = list(shift_options(reader, station.old_code, employee, now).order_by('old_shift_id').values(
            'id', 'old_shift_id', 'old_name', 'old_class_id'))
        return {'employee': {'id': employee.pk, 'code': employee.old_emp_id, 'name': employee.old_name}, 'shifts': shifts}
    if lookup == 'card':
        station, _, _ = location(reader, data, now)
        cards = jobs(reader).filter(source_batch__isnull=True).exclude(old_sheet_status=9).exclude(old_sheet_no='')
        if 'job' in data:
            job = one(cards.filter(pk=data['job']), 'job', '工卡已作废、已归档、未找到或无权查看。')
            return card_context(reader, job, station)
        candidates = list(cards.filter(
            Q(old_sheet_no=data['value']) | Q(old_bar_code=data['value'])).order_by('pk'))
        if len(candidates) == 1:
            return card_context(reader, candidates[0], station)
        return {'cards': cards_with_material(reader, candidates)}
    station, employee, shift = location(reader, data, now)
    if lookup == 'team':
        return {'members': [{'id': member.pk, 'code': member.old_emp_id, 'name': name,
                             'post': member.old_post, 'rate': member.old_effi_rate}
                            for member, name in members_for(reader, shift, now)]}
    job = one(job_options(reader).filter(pk=data['job']), 'job', '工卡已终止、未找到或无权查看。')
    line, definition = eligible_process(reader, job, station, data['process'], now)
    machine_required = station.old_code == '06' or bool(definition.old_to_input_machine)
    return {'machines': machines_for(reader, station, employee, shift, job, line, now) if machine_required else [],
            'machine_required': machine_required}


def history(request, filters):
    reader = Reader(request)
    station = one(stations(reader, timezone.now()).filter(old_code=filters['station']), 'station', '请选择启用的站别。')
    query = work_rows(reader).filter(old_station_id=station.old_code,
        old_job_sheet_no__in=jobs(reader).values('old_sheet_no'))
    if 'job' in filters:
        job = one(jobs(reader).filter(pk=filters['job']), 'job', '找不到工卡。')
        query = matching(query, JobSheetNo=job.old_sheet_no)
    if 'shift' in filters:
        shift = one(rows(reader, 'PShift', ('old_shift_id',)).filter(pk=filters['shift'], old_station_id=station.old_code),
                    'shift', '找不到本站班组。')
        query = query.filter(old_shift_id=shift.old_shift_id)
    if 'start' in filters:
        start, end = filters['start'], filters['end']
        open_time = Q(old_end_time__isnull=True) | Q(old_end_time=zero_time())
        query = query.filter(Q(old_end_time__gte=start, old_end_time__lt=end) |
                             (open_time & Q(old_start_time__gte=start, old_start_time__lt=end)))
    elif 'job' not in filters:
        today = timezone.make_aware(datetime.combine(timezone.localdate(), time.min))
        query = query.filter(Q(old_end_time__gte=today) | Q(old_start_time__gte=today))
    finished = query.filter(old_end_time__gt=zero_time())
    if station.old_code=='06':
        finished = finished.exclude(old_dye_state__in=('1','2','4','5','6','7'))
    totals = finished.aggregate(rolls=Sum('old_curr_rolls'), weight=Sum('old_curr_kg'))
    history = [work_summary(work) for work in query.order_by('-old_start_time', '-pk')[:200]]
    definitions = {}
    if station.old_code in ZERO_QUANTITY_STATIONS:
        codes = {work['process'].rstrip(' ').upper() for work in history if work['adjustable'] and work['process']}
        for definition in quantity_definitions().alias(code=Upper(RTrim('old_process_id'))).filter(code__in=codes):
            definitions.setdefault(definition.old_process_id.rstrip(' ').upper(), definition)
    for work in history:
        code = (work['process'] or '').rstrip(' ').upper()
        work['quantity_locked'] = bool(work['adjustable'] and
                                       clears_work_quantity(station.old_code, definitions.get(code)))
    return {'rows': history,
            'finished': finished.count(), 'totals': totals, 'total': query.count()}


def quantity(data, definition):
    rolls, weight = data.get('rolls'), data.get('weight')
    if definition.old_to_input_qty and not (rolls or weight):
        raise ValidationError({'quantity': '请填写本次实际粒数或重量。'})
    return rolls, weight


def weighted_work_quantity(station, process, weight):
    name = WEIGHTED_PROCESSES.get((station, process))
    if name is None:
        return {}
    if not weight:
        raise ValidationError({'weight': f'{name}请填写本次实际重量。'})
    return {'WorkQty': weight}


def unloading_fields(reader, job, line, station):
    expected = UNLOADING_PREDECESSORS[line.old_process_id]
    sequence = line.old_process_no - 1
    upstream = job_lines(reader, job, 'old_wprocess_no').filter(
        old_process_no=sequence, old_process_id=expected, old_station_id=station)
    previous_number = work_rows(reader, job).filter(
        old_station_id=station, old_process_no=sequence, old_process_id=expected,
        old_wprocess_no__in=upstream.values('old_wprocess_no'),
    ).values_list('old_wprocess_no', flat=True).first()
    return {'PrevProcessID': expected, 'PrevWProcessNo': previous_number}


@transaction.atomic
def once(request, data, perform, operation=None):
    data = dict(data)
    key = data.pop('request_id')
    payload = data if operation is None else {'operation': operation, 'data': data}
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, cls=DjangoJSONEncoder).encode()).hexdigest()
    receipt, created = ProcessSwipeReceipt.objects.get_or_create(request_id=key,
        defaults={'operator_id': request.user.pk, 'fingerprint': fingerprint})
    if not created:
        if receipt.operator_id != request.user.pk or receipt.fingerprint != fingerprint:
            raise SubmissionConflict()
        return {**receipt_result(receipt), 'replayed': True}
    result = perform(request, data)
    receipt.result = {**result, '_operation': operation or 'submit'}
    receipt.save(update_fields=['result'])
    return {**result, 'replayed': False}


def receipt_result(receipt):
    return {field: value for field, value in receipt.result.items() if field != '_operation'}


def recover(request, data):
    receipt = ProcessSwipeReceipt.objects.filter(request_id=data['request_id'], operator_id=request.user.pk).first()
    if receipt is None or receipt.result.get('_operation') != data['operation']:
        return {'state': 'unknown'}
    return {'state': 'committed', 'result': receipt_result(receipt)}


def submit(request, data):
    selection = data.get('members')
    if selection is not None:
        data = {**data, 'members': sorted(selection)}
    return once(request, data, save_vat if data.get('companions') else save_report)


def save_vat(request, data):
    """同缸按成员写原报工，一条回执保存本次成员和未分数量。"""
    reader = Reader(request)
    companions = data.pop('companions')
    batch = [data] + [{**data, **other, 'rolls':None} for other in companions]
    ids = {part['job'] for part in batch}
    action = data['action']
    if data['station']!='06' or len(ids)!=len(batch) or action not in ('start','finish'):
        raise ValidationError({'companions':'请选择不同工卡共同进缸或完工。'})
    jobs = list(job_options(reader).filter(pk__in=ids).order_by('pk'))
    if len(jobs)!=len(ids):
        raise ValidationError({'companions':'同缸工卡不可用，请重新扫码。'})
    lock_cards(jobs)
    now = timezone.now()
    station, employee, shift = location(reader, data, now)
    machine = data['machine']
    one(rows(reader,'PMachine',()).select_for_update().filter(old_machine_id=machine),'machine','请选择有效机台。')
    if action=='start':
        by_id = {job.pk:job for job in jobs}
        for part in batch:
            card = by_id[part['job']]
            step,_ = eligible_process(reader,card,station,part['process'],now)
            options = machines_for(reader,station,employee,shift,card,step,now)
            if machine not in {option['code'] for option in options}:
                raise ValidationError({'machine':'成员卡机台不匹配或机台已占用。'})
    total = data.get('total_weight')
    actual = sum(part['weight'] or 0 for part in batch)
    if action=='finish' and (not total or actual>total):
        raise ValidationError({'total_weight':'填写本次合缸实重，分卡合计不能超过实重。'})
    saved = [save_report(request,part,shared=True)['work'] for part in batch]
    return {'work':saved[0],'action':action,'vat':saved,'total_weight':str(total) if total else None,
            'remaining':str(total-actual) if total else None}


def save_report(request, data, shared=False):
    reader = Reader(request)
    job = one(job_options(reader).filter(pk=data['job']), 'job', '工卡已终止、未找到或无权办理。')
    job, = lock_cards([job])
    now = timezone.now()
    station, employee, shift = location(reader, data, now)
    require_available(job)
    if job.old_sheet_status in (9, 10) or not job.old_sheet_no or is_historical(job):
        raise ValidationError({'job': '工卡已终止、已归档或没有业务缸号。'})
    # The existing write chain links reports by factory card number and the exact process identity.
    if matching(type(job).objects.all(), SheetNo=job.old_sheet_no).exclude(pk=job.pk).exists():
        raise ValidationError({'job': '工卡号重复，需先核对资料，以免报工回写到多张工卡。'})
    line, definition = eligible_process(reader, job, station, data['process'], now)
    if is_historical(line):
        raise ValidationError({'process': '历史工卡工序保留原记录，请使用在办工序。'})
    if matching(type(line).objects.filter(old_process_no=line.old_process_no),
                SheetSeries=job.old_sheet_series, ProcessID=line.old_process_id).exclude(pk=line.pk).exists():
        raise ValidationError({'process': '工卡存在重复工序身份，无法安全回写报工。'})
    query = matching(work_rows(reader, job).filter(old_process_no=line.old_process_no), ProcessID=line.old_process_id)
    # Scoped reads alone cannot tell whether a previous report is hidden from this operator.
    previous = active(matching(query.model.objects.filter(old_process_no=line.old_process_no),
                               JobSheetNo=job.old_sheet_no, ProcessID=line.old_process_id))
    if previous.exclude(pk__in=query.values('pk')).exists():
        raise ValidationError({'process': '该工序存在无权访问的报工，需由主管核对。'})
    reports = list(query.select_for_update().order_by('pk'))
    action = data['action']
    expected = planned_action(line, [work_summary(work) for work in reports], station.old_code)
    if expected != action and not (expected=='finish' and action in ('partial','handover','pause','scrap','recolor')):
        message = ('翻松的工卡状态选择规则待现场确认。' if line.old_process_id == 'GX15'
                   else '工序进度已变化，请重新查询后再办理。')
        raise ValidationError({'process': message})
    machine = data.get('machine')
    if expected=='finish':
        latest=max(reports,key=lambda r:(r.old_start_time or r.create_datetime,r.pk))
        if machine!=latest.old_machine_id or station.old_code!=latest.old_station_id:
            raise ValidationError({'machine':'请使用当前染色机台。'})
        if action!='handover' and latest.old_shift_id!=shift.old_shift_id:
            raise ValidationError({'shift':'请先由接班人员登记交接。'})
    if action == 'finish' and len(reports)==1 and reports[0].old_end_time is None:
        if data.get('members') is not None:
            raise ValidationError({'members': '完工沿用开工时的班组人员。'})
        work, = reports
        if work.old_station_id != station.old_code or work.old_shift_id != shift.old_shift_id:
            raise ValidationError({'shift': '请用本次开工的站别与班组完工。'})
        if machine != work.old_machine_id:
            raise ValidationError({'machine': '请使用本次开工机台完工。'})
        if is_historical(work):
            raise ValidationError({'process': '历史报工保留原记录，请由主管核对。'})
        rolls, weight = (data.get('rolls'), data.get('weight')) if shared else quantity(data, definition)
        work = write(type(work), {'old_end_time': now, 'old_status': '1', 'old_dye_state': '3',
                                   'old_curr_rolls': rolls, 'old_curr_kg': weight}, instance=work, actor=request.user)
    else:
        if expected == 'finish':
            if action=='handover':
                from .source_machine_choice import member_machine_allowed
                if not any(member_machine_allowed('06',m.old_machine_id,machine)
                           for m,_ in members_for(reader,shift,now) if m.old_emp_id==employee.old_emp_id):
                    raise ValidationError({'machine':'接班人员无权操作此机台。'})
        elif not shared and (station.old_code == '06' or definition.old_to_input_machine):
            if station.old_code=='06':
                one(rows(reader,'PMachine',()).select_for_update().filter(old_machine_id=machine),'machine','请选择有效机台。')
            options = machines_for(reader, station, employee, shift, job, line, now)
            if sum(option['code'] == machine for option in options) != 1:
                raise ValidationError({'machine': '请选择当前可用且有权限的机台。'})
        elif not shared and machine:
            raise ValidationError({'machine': '此工序无需机台。'})
        members = [member for member, _ in members_for(reader, shift, now)]
        selection = data.get('members')
        if selection is not None:
            selected = set(selection)
            members = [member for member in members if member.pk in selected]
            if len(members) != len(selection):
                raise ValidationError({'members': '班组成员已变更，请重新确认。'})
        if not members or employee.old_emp_id not in {member.old_emp_id for member in members}:
            raise ValidationError({'shift': '未找到有效班组成员。'})
        if len({member.old_emp_id for member in members}) != len(members):
            raise ValidationError({'shift': '班组员工配置重复，请核对后办理。'})
        state_only = action in DYE_ACTIONS and action not in ('finish','partial')
        if state_only and (data.get('rolls') is not None or data.get('weight') is not None):
            raise ValidationError({'quantity': '实际产量在完工时登记。'})
        fields = weighted_work_quantity(station.old_code, line.old_process_id, data['weight'])
        if station.old_code == '06' and line.old_process_id == 'GX07':
            # 选机和看板均按原报工创建时间确定最新复板审核状态。
            fields['CreateDate'] = now
        rolls, weight = (None, None) if state_only else ((data.get('rolls'), data.get('weight')) if shared else quantity(data, definition))
        if line.old_process_id == 'GX03':
            require_loading_slot(job.old_sheet_no, now)
        if line.old_process_id in UNLOADING_PREDECESSORS:
            fields.update(unloading_fields(reader, job, line, station.old_code))
        work = create_record(job, 'DPWProcess', {
            'process': line.old_process_id, 'process_no': line.old_process_no, 'employee': employee.old_emp_id,
            'machine': machine, 'shift': shift.old_shift_id, 'class_id': shift.old_class_id,
            'station': station.old_code, 'rolls': rolls, 'weight': weight, 'length': None, 'remarks': None,
            'start': now, 'end': None if action == 'start' else now, 'status': '4' if action == 'start' else '1',
            'dye_state': DYE_ACTIONS.get(action),
        }, request.user, work_members=members, report_fields=fields,
            keep_plan_open=action=='partial' or (station.old_code, line.old_process_id) in SWIPE_OPEN_PLAN_PROCESSES)
    work.refresh_from_db()
    return {'work': work_summary(work), 'action': action}
