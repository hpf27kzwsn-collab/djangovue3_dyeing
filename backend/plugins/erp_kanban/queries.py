from collections import Counter, defaultdict
from datetime import datetime, timedelta

from django.db.models import Q
from django.db.models.functions import RTrim, Upper
from django.http import Http404
from django.utils import timezone

from plugins.erp_base.source_execution_state import active
from plugins.erp_base.source_machine_choice import latest_machine_reports
from plugins.erp_base.source_models import SourceDyePCustomer, SourceDyePMachine
from plugins.erp_production.source_models import SourceDyeJobSheet, SourceDyeProcessSchedule, SourceDyeWProcess

from .access import WORKSHOP, dye_machines, source_fields
from .waiting import waiting_list
from .pages import exit_page, subtotal, waiting_page
from .receipts import finish_evidence, pair_starts, vat_weight
from .rounds import build_rounds, code, work_events

HISTORY_DAYS = 60
WORK_FIELDS = (
    'id', 'old_wprocess_no', 'old_job_sheet_no', 'old_process_no', 'old_station_id',
    'old_process_id', 'old_machine_id', 'old_dye_state', 'old_start_time', 'old_curr_kg',
)
PLAN_FIELDS = (
    'id', 'old_job_sheet_series', 'old_job_sheet_no', 'old_process_no', 'old_process_id',
    'old_station_id', 'old_machine_id', 'old_plan_date', 'old_sequence_no',
)
MACHINE_FIELDS = ('id', 'old_machine_id', 'old_name', 'old_station_id', 'old_dept_id', 'old_is_stop')
CARD_FIELDS = ('id', 'old_sheet_no', 'old_sheet_series')
CARD_DETAILS = ('old_color_num', 'old_color_id', 'old_color_rgb', 'old_is_hurry', 'old_dlv_date', 'old_customer_id')


WORK_OPTIONS = ('old_end_time', 'old_create_date', 'old_right_status', 'old_shift_id', 'old_class_id', 'old_curr_rolls')
PLAN_OPTIONS = ('old_stereotypes_name', 'old_plan_weight_qty', 'old_is_not')
CARD_OPTIONS = (*CARD_DETAILS, 'old_is_pause', 'old_pre_vat_qty', 'old_assign_unit',
                'old_sum_assigned_length_qty', 'old_sum_process_length_qty')


def valid(query):
    return active(query.exclude(old_sheet_status=9))


def normalized(query, field):
    return query.alias(code_key=Upper(RTrim(field)))


def pick_cards(user, codes, series, fields):
    query = valid(SourceDyeJobSheet.objects.all())
    rows = normalized(query, 'old_sheet_no').filter(
        Q(code_key__in=codes) | Q(old_sheet_series__in=series),
    ).values(*fields)
    by_card = defaultdict(list)
    by_series = defaultdict(list)
    for row in rows:
        by_card[code(row['old_sheet_no'])].append(row)
        if row['old_sheet_series']:
            by_series[row['old_sheet_series']].append(row)
    customers = {}
    if 'old_customer_id' in fields:
        customer_fields = source_fields(
            user, SourceDyePCustomer, ('old_customer_id', 'old_short_name'), allow_missing=True,
        )
        ids = {code(row.get('old_customer_id')) for matches in by_card.values() for row in matches} - {''}
        if customer_fields and ids:
            for key, name in normalized(SourceDyePCustomer.objects.all(), 'old_customer_id').filter(
                code_key__in=ids,
            ).values_list(*customer_fields):
                customer = code(key)
                customers[customer] = None if customer in customers else name
    return by_card, by_series, customers


def card_info(card, found, customers):
    row = found[0] if len(found) == 1 else {}
    rgb = row.get('old_color_rgb')
    return {
        'card': card, 'card_id': row.get('id'),
        'customer': customers.get(code(row.get('old_customer_id'))),
        'color_number': row.get('old_color_num'), 'color': row.get('old_color_id'),
        'color_rgb': f'#{rgb:06x}' if isinstance(rgb, int) and 0 <= rgb <= 0xFFFFFF else None,
        'urgent': row.get('old_is_hurry') is True, 'delivery': row.get('old_dlv_date'),
    }


def pick_plans(fields, machines, day):
    query = valid(SourceDyeProcessSchedule.objects.filter(old_process_id='GX07')).filter(
        Q(old_station_id='06') | Q(old_station_id='') | Q(old_station_id__isnull=True),
    )
    grouped = {}
    for row in query.values(*fields).order_by('id'):
        identity = code(row['old_job_sheet_series']) or code(row['old_job_sheet_no'])
        grouped[(identity or row['id'], row['old_process_no'])] = row
    counts = Counter(code(row['old_job_sheet_no']) for row in grouped.values())
    return [
        {**row, 'unique_task': counts[code(row['old_job_sheet_no'])] == 1}
        for row in grouped.values() if row['old_plan_date'] and timezone.localdate(row['old_plan_date']) <= day
        and (not code(row['old_machine_id']) or code(row['old_machine_id']) in machines)
    ]


def read_work(user, end, machines, planned_cards, *, start=None, fields=None):
    fields = fields or source_fields(user, SourceDyeWProcess, WORK_FIELDS, WORK_OPTIONS)
    base = valid(SourceDyeWProcess.objects.filter(old_station_id='06', old_process_id='GX07'))
    base = normalized(base, 'old_machine_id').filter(
        Q(code_key__in=machines) | Q(code_key='') | Q(code_key__isnull=True),
        old_start_time__lt=end, old_dye_state__in=tuple('1234567'),
    ).order_by()
    lower = end - timedelta(days=HISTORY_DAYS)
    window = Q(old_start_time__gte=lower)
    if 'old_end_time' in fields:
        day_start = start or (end - timedelta(microseconds=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        window |= Q(old_dye_state='3', old_end_time__gte=day_start, old_end_time__lt=end)
    fields = tuple(name for name in fields if name not in ('old_create_date', 'old_right_status'))
    records = {row['id']: row for row in base.filter(window).values(*fields)}
    # A later start cannot explain a finish at the beginning of the window.
    first = {}
    for row in records.values():
        key = code(row['old_job_sheet_no']), row['old_process_no']
        first[key] = min(first.get(key, (end,)), (row['old_start_time'], row['id'], row['old_dye_state']))
    old_cards = planned_cards | {key[0] for key, value in first.items() if value[2] != '1' and key[0]}
    if old_cards:
        history = normalized(base, 'old_job_sheet_no').filter(code_key__in=old_cards, old_start_time__lt=lower)
        records.update((row['id'], row) for row in history.values(*fields))
    paired = pair_starts(records)
    missing = {pk for row in records.values() for pk in row.get('members', ())} - records.keys()
    if missing:
        # A sibling may have finished before the lookback window. Apply the same visibility rules.
        peers = {row['id']: row for row in base.filter(pk__in=missing).values(*fields)}
        if peers:
            history = normalized(base, 'old_job_sheet_no').filter(
                code_key__in={code(row['old_job_sheet_no']) for row in peers.values()} - {''},
                old_start_time__lt=lower)
            peers.update((r['id'], r) for r in history.values(*fields) if r['id'] not in records)
            paired.update(pair_starts(peers))
            records.update(peers)
    current, history = [], []
    for event in work_events(records.values(), paired, end):
        (current if event.at >= lower else history).append(event)
    return current, history, lower


def approval_pending(fields, machines, end):
    if not {'old_create_date', 'old_right_status'}.issubset(fields):
        return set()
    annual = valid(SourceDyeWProcess.objects.filter(
        old_station_id='06', old_create_date__gt=timezone.make_aware(datetime(2026, 1, 1)), old_create_date__lt=end,
    ))
    latest = latest_machine_reports(annual, 'old_create_date', ('old_dye_state', 'old_right_status'), machines)
    return {code(machine) for machine, state, right in latest if code(state) == '5' and not right}

def tally(rows):
    counts = Counter(row['kind'] for row in rows if row.get('counted', True))
    restricted = any(row.get('restricted') for row in rows)
    return {
        'planned': counts['plan'], 'entered': counts['in'], 'completed': counts['out'] or (None if restricted else 0),
        'wip': counts['wip'], **subtotal(rows, restricted=restricted),
        'abnormal': counts['abnormal'], 'pause': counts['pause'],
        'review_count': sum(row['kind'] == 'review' or row.get('needs_review', False) for row in rows),
        'restricted': restricted,
    }


def project(rounds, pending, start, end, lower, line, details):
    occupied = defaultdict(list)
    reviews = defaultdict(list)
    groups = defaultdict(list)
    matched = set()
    for item in rounds:
        groups[item.entered.vat or item.entered.id].append(item)
        if item.abnormal:
            matched.add(item.abnormal.id)
    relevant = [group for group in groups.values() if any(
        (r.completed and r.completed.at >= start) or (r.abnormal and r.abnormal.at >= start)
        or r.entered.at >= start or any(e.at >= start for e in r.activities)
        or (r.occupied is not None and (r.entered.at >= lower or any(e.at >= lower for e in r.activities)))
        for r in group)]
    partial, shared = finish_evidence({r.completed.id: r.completed for group in relevant for r in group if r.completed})
    for group in relevant:
        first = min((r.entered for r in group), key=lambda e: (e.at, e.id))
        exits = [r.completed for r in group if r.completed]
        last = max(exits, key=lambda e: (e.at, e.id), default=None)
        complete = len(exits) == len(group)
        combined = bool(first.vat)
        known = not combined or first.members == {r.entered.id for r in group}
        places = {r.occupied for r in group if r.occupied is not None} | {e.machine for e in exits}
        issue = ''
        if not known or len({r.entered.machine for r in group}) > 1:
            issue = '开工关联待核对'
        elif combined and (len(places) > 1 or any(r.abnormal for r in group)):
            issue = '同缸成员分机或异常离缸，待核对'
        counted = complete and not issue
        vat, warning = vat_weight(exits, shared) if counted and combined else ({}, '')
        if any(e.id in shared for e in exits) and not (combined and counted):
            issue = issue or '合缸完工关联待核对'
            counted = False
        seen_places = set()
        for item in group:
            entered = item.entered
            meta = {'group': first.number if combined and known else None, 'reason': issue or warning}
            if entered.at >= start:
                details[entered.machine or 'unregistered'].append({
                    **line(entered, 'in'), **meta, 'counted': entered is first and known,
                })
            actions = [e for e in item.activities if e.state == '5']
            terminal = item.completed or item.abnormal
            if terminal:
                actions.append(terminal)
            for event in actions:
                if event.at < start:
                    continue
                kind = {'3': 'out', '5': 'pause'}.get(event.state, 'abnormal')
                label = {'4': '报废', '7': '改色出缸', '5': '复板暂离'}.get(
                    event.state, '分批' if event.id in partial else '最终完工')
                doc = {
                    **line(event, kind), **meta, 'result': label, 'entered_at': entered.at,
                    'minutes': int((event.at - entered.at).total_seconds() // 60),
                    'counted': kind != 'out' or (counted and event is last),
                    'needs_review': bool(issue or warning),
                }
                if kind == 'out' and combined and known:
                    doc['vat'] = vat
                    if not complete and not issue:
                        doc['reason'] = '同缸尚有成员在制'
                details[event.machine or 'unregistered'].append(doc)
            if item.occupied is None or (entered.at < lower and not any(e.at >= lower for e in item.activities)):
                continue
            key = item.occupied or 'unregistered'
            last_entry = next((e for e in reversed(item.activities) if e.state == '6'), entered)
            current = {
                **line(last_entry, 'wip'), **meta, 'machine': item.occupied, 'round_start': entered.at,
                'minutes': int((end - last_entry.at).total_seconds() // 60), 'counted': key not in seen_places,
            }
            seen_places.add(key)
            occupied[key].append(current)
            details[key].append(current)

    latest = {}
    for item in rounds:
        for action in (item.entered, *item.activities, item.completed, item.abnormal):
            if action and action.state != '2' and action.at >= lower:
                latest[action.machine] = max(latest.get(action.machine, lower), action.at)
    for machine, events in pending.items():
        for event in events:
            if event.id in matched or event.at < lower:
                continue
            reason = event.issue or '无匹配开工、机台冲突或动作顺序异常'
            doc = {**line(event, 'review'), 'reason': reason, 'restricted': reason.startswith('统计受限'),
                   'result': {'3': '完工', '4': '报废', '7': '改色出缸', '5': '复板暂离',
                              '6': '复板返回'}.get(event.state, '进缸')}
            if event.at >= start or doc['restricted']:
                details[machine or 'unregistered'].append(doc)
            if event.at >= latest.get(machine, lower):
                reviews[machine].append(doc)
    for key, current in occupied.items():
        conflict = sum(row['counted'] for row in current) > 1
        for row in current:
            if conflict or row['reason']:
                reviews[key].append({**row, 'kind': 'review', 'reason': row['reason'] or '同机多组在缸，缺少共同开工依据'})
    return occupied, reviews

def dashboard(user, start, end, daily, requested_machine, filters=None):
    filters = filters or {}
    view = filters.get('view')
    authorized = source_fields(user, SourceDyePMachine, MACHINE_FIELDS)
    machine_rows = dye_machines(SourceDyePMachine).values(*authorized).order_by('old_machine_id', 'id')
    machines = {code(row['old_machine_id']): row for row in machine_rows if code(row['old_machine_id'])}
    if requested_machine and requested_machine not in machines and not (
        daily and requested_machine in ('unplanned', 'unregistered')
    ):
        raise Http404('找不到此缸位。')
    work_fields = source_fields(user, SourceDyeWProcess, WORK_FIELDS, WORK_OPTIONS)
    plan_fields = source_fields(user, SourceDyeProcessSchedule, PLAN_FIELDS, PLAN_OPTIONS)
    card_fields = source_fields(user, SourceDyeJobSheet, CARD_FIELDS, (*CARD_OPTIONS, 'old_sheet_status', 'old_is_over'))
    plans = pick_plans(plan_fields, machines, start.date())
    planned = {code(row['old_job_sheet_no']) for row in plans} - {''}
    work, old_work, lower = read_work(user, end, machines, planned, start=start, fields=work_fields)
    events = old_work + work
    cards, series, customers = pick_cards(
        user, {event.card for event in work} | planned,
        {row['old_job_sheet_series'] for row in plans} - {None, ''}, card_fields,
    )
    details = defaultdict(list)
    queues = defaultdict(list)

    def line(event, kind):
        doc = {
            **card_info(event.card, cards[event.card], customers),
            'kind': kind, 'id': event.id, 'report': event.number, 'at': event.at,
            'weight': event.weight if kind == 'out' else None, 'machine': event.machine,
        }
        for field, label in (('old_class_id', 'class_id'), ('old_shift_id', 'shift'), ('old_curr_rolls', 'rolls')):
            if field in work_fields:
                doc[label] = getattr(event, label)
        return doc

    tasks = []
    for row in plans:
        key = code(row['old_job_sheet_no'])
        machine = code(row['old_machine_id'])
        found = series[row['old_job_sheet_series']] if row['old_job_sheet_series'] else cards[key]
        if not key and len(found) == 1:
            key = code(found[0]['old_sheet_no'])
        doc = {
            **card_info(key, found, customers), 'kind': 'plan', 'id': row['id'],
            'at': row['old_plan_date'], 'machine': machine,
        }
        if start.date() == timezone.localdate(row['old_plan_date']):
            details[machine or 'unplanned'].append(doc)
        tasks.append((row, found, doc))

    waiting_stats = {}
    if not daily:
        limited = not {'old_sheet_status', 'old_is_over'}.issubset(card_fields)
        waiting, uncertain, limited = ([], [], True) if limited else waiting_list(
            user, tasks, events, start.date(), end)
        for task in waiting:
            if task['machine']:
                queues[task['machine']].append(task)
        waiting_stats = {
            'waiting': None if limited else len(waiting), 'past': sum(t['past'] for t in waiting),
            'unassigned': sum(not t['machine'] for t in waiting), 'uncertain': len(uncertain),
        }
        if view == 'waiting':
            return waiting_page(waiting, uncertain, waiting_stats, filters, plan_fields, card_fields)

    rounds, pending = build_rounds(events)
    occupied, reviews = project(rounds, pending, start, end, lower, line, details)
    all_rows = [row for group in details.values() for row in group]
    summary = {**tally(all_rows), **waiting_stats}
    if view == 'exits':
        return exit_page(all_rows, summary, filters, work_fields, card_fields)

    approval = set() if daily else approval_pending(work_fields, machines, end)
    rows = []
    if daily:
        for key, name in (('unplanned', '待分机'), ('unregistered', '机台未登记')):
            if details[key]:
                machines[key] = {'old_name': name, 'old_is_stop': False}
    for key, machine in machines.items():
        queue = queues[key]
        current = occupied[key]
        halted = machine['old_is_stop']
        if reviews[key] or (halted and current):
            state = 'review'
        elif halted:
            state = 'stopped'
        elif current:
            state = 'running'
        elif queue:
            state = 'scheduled'
        else:
            state = 'idle'
        item = {'machine': key, 'name': machine['old_name'] or key, **tally(details[key])}
        if not daily:
            item.update(state=state, stopped=bool(halted), waiting=None if limited else len(queue), current=current)
            if {'old_create_date', 'old_right_status'}.issubset(work_fields):
                item['approval_pending'] = key in approval
        if key == requested_machine:
            item['details'] = sorted(details[key], key=lambda row: (row['at'], row['id']))
            if not daily:
                item.update(queue=queue, review=reviews[key])
        rows.append(item)
    return {
        'workshop': WORKSHOP, 'rows': rows if not requested_machine else [], 'summary': summary,
        'detail': next((row for row in rows if row['machine'] == requested_machine), None),
    }
