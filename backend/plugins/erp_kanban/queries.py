from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Q
from django.db.models.functions import RTrim, Upper
from django.http import Http404
from django.utils import timezone

from plugins.erp_base.source_execution_state import active
from plugins.erp_base.source_models import SourceDyePCustomer, SourceDyePMachine
from plugins.erp_production.source_models import SourceDyeJobSheet, SourceDyeProcessSchedule, SourceDyeWProcess

from .access import WORKSHOP, dye_machines, source_fields
from .rounds import build_rounds, card_process, code, work_events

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


def normalized(query, field):
    return query.alias(code_key=Upper(RTrim(field)))


def pick_cards(user, codes, series):
    fields = source_fields(user, SourceDyeJobSheet, CARD_FIELDS, CARD_DETAILS)
    query = active(SourceDyeJobSheet.objects.all())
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


def pick_plans(user, machines, end):
    fields = source_fields(user, SourceDyeProcessSchedule, PLAN_FIELDS)
    query = active(SourceDyeProcessSchedule.objects.filter(old_process_id='GX07')).filter(
        Q(old_station_id='06') | Q(old_station_id='') | Q(old_station_id__isnull=True),
    )
    candidates = normalized(query, 'old_machine_id').filter(
        Q(code_key__in=machines) | Q(code_key='') | Q(code_key__isnull=True),
        old_plan_date__isnull=False,
    ).values(*fields).order_by('id')
    grouped = {}
    for row in candidates:
        # The current effective assignment for a card and dyeing operation supersedes its earlier revision.
        identity = row['old_job_sheet_series'] or code(row['old_job_sheet_no'])
        grouped[(identity or row['id'], row['old_process_no'])] = row
    return [row for row in grouped.values() if timezone.localdate(row['old_plan_date']) <= end.date()]


def read_work(user, end, machines, planned_cards):
    from plugins.erp_base.models import ProcessSwipeReceipt
    fields = source_fields(user, SourceDyeWProcess, WORK_FIELDS, ('old_end_time',))
    def events(query):
        records=list(active(query).values(*fields))
        completed=[row['id'] for row in records if row['old_dye_state']=='3' and row.get('old_end_time')]
        paired=set()
        if completed:
            starts = ProcessSwipeReceipt.objects.filter(result__action='start').filter(
                Q(result__work__id__in=completed) | Q(result__has_key='vat', result__work__machine__in=machines))
            for first, members in starts.values_list('result__work__id', 'result__vat'):
                paired.add(first)
                if members:
                    paired.update(member['id'] for member in members)
        return list(work_events(records, paired, end))
    base = SourceDyeWProcess.objects.filter(old_station_id='06', old_process_id='GX07')
    base = normalized(base, 'old_machine_id').filter(
        Q(code_key__in=machines) | Q(code_key='') | Q(code_key__isnull=True),
    )
    lower = end - timedelta(days=HISTORY_DAYS)
    work = events(base.filter(old_start_time__gte=lower, old_start_time__lt=end))
    started_in_window = {event.key for event in work if event.state == '1'}
    old_cards = {
        event.card for event in work
        if event.state in {'2','3','4','5','6','7'} and event.key not in started_in_window
    } | planned_cards
    if old_cards:
        history = normalized(base, 'old_job_sheet_no').filter(
            code_key__in=old_cards, old_start_time__lt=lower,
            old_dye_state__in=('1','2','3','4','5','6','7'),
        )
        old_work = events(history)
    else:
        old_work = []
    return work, old_work, lower


def tally(rows):
    counts = Counter(row['kind'] for row in rows)
    weights = [row['weight'] for row in rows if row['kind'] == 'out' and row['weight'] is not None]
    return {
        'planned': counts['plan'], 'entered': counts['in'], 'completed': counts['out'],
        'wip': counts['wip'], 'weight': sum(weights, Decimal(0)) if weights or not counts['out'] else None,
        'missing_weight': counts['out'] - len(weights),
    }


def dashboard(user, start, end, daily, requested_machine):
    authorized = source_fields(user, SourceDyePMachine, MACHINE_FIELDS)
    machine_rows = dye_machines(SourceDyePMachine).values(*authorized).order_by('old_machine_id', 'id')
    machines = {code(row['old_machine_id']): row for row in machine_rows if code(row['old_machine_id'])}
    if requested_machine and requested_machine not in machines and not (
        daily and requested_machine in ('unplanned', 'unregistered')
    ):
        raise Http404('找不到此缸位。')
    plans = pick_plans(user, machines, end)
    work, old_work, lower = read_work(
        user, end, machines, {code(row['old_job_sheet_no']) for row in plans} - {''},
    )
    rounds, pending = build_rounds([*old_work, *work])
    cards, series, customers = pick_cards(
        user, {event.card for event in work} | {code(row['old_job_sheet_no']) for row in plans},
        {row['old_job_sheet_series'] for row in plans} - {None, ''},
    )
    started = {round_.entered.key for round_ in rounds}
    details = defaultdict(list)
    queues = defaultdict(list)
    occupied = defaultdict(list)

    def line(event, kind):
        return {
            **card_info(event.card, cards[event.card], customers),
            'kind': kind, 'id': event.id, 'report': event.number, 'at': event.at,
            'weight': event.weight if kind == 'out' else None, 'machine': event.machine,
        }

    for row in plans:
        key = code(row['old_job_sheet_no'])
        machine = code(row['old_machine_id'])
        found = series[row['old_job_sheet_series']] if row['old_job_sheet_series'] else cards[key]
        doc = {
            **card_info(key, found, customers), 'kind': 'plan', 'id': row['id'],
            'at': row['old_plan_date'], 'machine': machine, 'weight': None,
        }
        if start.date() == timezone.localdate(row['old_plan_date']):
            details[machine or 'unplanned'].append(doc)
        if machine and card_process(key, row['old_process_no']) not in started:
            queues[machine].append((row['old_sequence_no'], doc))

    for round_ in rounds:
        entered, completed = round_.entered, round_.completed
        if start <= entered.at < end:
            details[entered.machine or 'unregistered'].append(line(entered, 'in'))
        if completed and start <= completed.at < end:
            details[completed.machine or 'unregistered'].append(line(completed, 'out'))
        elif not completed and round_.occupied is not None and (entered.at >= lower or round_.activities):
            occupied[round_.occupied].append(round_)
            details[round_.occupied or 'unregistered'].append({
                **line(entered, 'wip'), 'machine': round_.occupied,
            })

    latest_by_machine = {}
    for event in work:
        if event.state in ('1', '3', '5', '6'):
            latest_by_machine[event.machine] = max(event.at, latest_by_machine.get(event.machine, lower))

    rows = []
    for key, machine in machines.items():
        queue = [item for _, item in sorted(
            queues[key], key=lambda value: (value[0] is None, value[0] or 0, value[1]['at'], value[1]['id']),
        )]
        current = occupied[key]
        latest_known = latest_by_machine.get(key, lower)
        unresolved = [entry for entry in pending[key] if entry.at >= latest_known]
        halted = machine['old_is_stop']
        if unresolved or len(current) > 1 or (halted and current):
            state = 'review'
        elif halted:
            state = 'stopped'
        elif current:
            state = 'running'
        elif queue:
            state = 'scheduled'
        else:
            state = 'idle'
        running = []
        for round_ in current:
            last_entry = next((item for item in reversed(round_.activities) if item.state == '6'), round_.entered)
            running.append({
                **line(last_entry, 'wip'), 'round_start': round_.entered.at,
                'minutes': max(0, int((end - last_entry.at).total_seconds() // 60)),
            })
        item = {'machine': key, 'name': machine['old_name'] or key, **tally(details[key])}
        if not daily:
            item.update(state=state, stopped=bool(halted), waiting=len(queue), current=running)
        if key == requested_machine:
            item['details'] = sorted(details[key], key=lambda row: (row['at'], row['id']))
            if not daily:
                item.update(queue=queue, review=[line(event, 'review') for event in unresolved])
        rows.append(item)
    if daily:
        for key, name in (('unplanned', '待分机'), ('unregistered', '机台未登记')):
            if details[key]:
                item = {'machine': key, 'name': name, **tally(details[key])}
                if key == requested_machine:
                    item['details'] = sorted(details[key], key=lambda row: (row['at'], row['id']))
                rows.append(item)
    return {
        'workshop': WORKSHOP, 'rows': rows if not requested_machine else [],
        'summary': tally([row for group in details.values() for row in group]),
        'detail': next((row for row in rows if row['machine'] == requested_machine), None),
    }
