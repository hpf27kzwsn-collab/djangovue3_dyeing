"""首次开工队列。工序状态、开工和重新开放各自取证，改排程不重置开工。"""
from collections import Counter, defaultdict

from django.utils import timezone

from plugins.erp_base.models import BusinessAction
from plugins.erp_base.source_execution_state import active
from plugins.erp_production.source_models import SourceDyeJobProcess

from .access import source_fields
from .rounds import code


def steps_for(user, series, end):
    model = SourceDyeJobProcess
    fields = source_fields(user, model, (
        'id', 'old_sheet_series', 'old_process_no', 'old_process_id', 'old_station_id',
        'old_status', 'old_wprocess_no',
    ), allow_missing=True)
    steps = defaultdict(list)
    if not fields:
        return None, {}
    query = active(model.objects.filter(old_sheet_series__in=series, old_process_id='GX07', old_station_id='06'))
    candidates = []
    for step in query.values(*fields):
        steps[step['old_sheet_series'], step['old_process_no']].append(step)
        if step['old_status'] == '0' and not code(step['old_wprocess_no']):
            candidates.append(step['id'])
    # Only an audited completed -> open transition can reset an existing task.
    resets = BusinessAction.objects.filter(
        entity=model._meta.label, object_id__in=candidates, create_datetime__lt=end,
        before__old_status='1', after__old_status='0',
    ).exclude(action='work_plan_progress').order_by('id')
    return steps, dict(resets.values_list('object_id', 'create_datetime'))


def plan_weight(row, card, unique):
    if 'old_plan_weight_qty' not in row:
        return {}
    weight = row['old_plan_weight_qty']
    if weight is not None:
        return {'weight': weight}
    lengths = ('old_sum_assigned_length_qty', 'old_sum_process_length_qty')
    if (unique and card.get('old_assign_unit') == 1 and card.get('old_pre_vat_qty') is not None
            and all(name in card and not card[name] for name in lengths)):
        return {'weight': card['old_pre_vat_qty'], 'from_card': True}
    return {'weight': None}


def priority(doc):
    delivery = doc.get('delivery')
    seq = doc['sequence']
    return (not doc.get('inserted'), not doc['past'], not doc.get('urgent'), delivery is None,
            delivery, timezone.localdate(doc['at']), seq is None, seq, doc['id'])


def waiting_list(user, plans, events, day, end):
    series = {card['old_sheet_series'] for _, found, _ in plans for card in found if card['old_sheet_series']}
    steps, resets = steps_for(user, series, end)
    if steps is None:
        return [], [], True
    step_counts = Counter(key[0] for key, matches in steps.items() for step in matches)
    latest_start, latest_work = {}, {}
    for event in events:
        if event.state == '1' and not event.issue and event.number:
            latest_start[event.key] = max(event.at, latest_start.get(event.key, event.at))
        latest_work[event.key] = max(event.at, latest_work.get(event.key, event.at))
    waiting, uncertain = [], []
    for row, found, doc in plans:
        if not found:
            continue
        key = doc['card'], row['old_process_no']
        if len(found) != 1 or code(found[0]['old_sheet_no']) != key[0] or not key[0] or key[1] is None:
            uncertain.append({**doc, 'reason': '工卡或工序关联不唯一'})
            continue
        card = found[0]
        if card['old_sheet_status'] in (9, 10) or card['old_is_over']:
            continue
        matches = steps[card['old_sheet_series'], key[1]]
        if len(matches) != 1:
            uncertain.append({**doc, 'reason': '工序缺失或关联不唯一'})
            continue
        step = matches[0]
        if step['old_status'] == '1':
            continue
        reset = resets.get(step['id'])
        if key in latest_start and (not reset or latest_start[key] >= reset):
            continue
        if code(step['old_wprocess_no']) or (key in latest_work and (not reset or latest_work[key] >= reset)):
            uncertain.append({**doc, 'reason': '报工引用或开工状态待核对'})
            continue
        unique = row['unique_task'] and step_counts[card['old_sheet_series']] == 1
        task = {**doc, 'past': timezone.localdate(doc['at']) < day, 'sequence': row['old_sequence_no'],
                **plan_weight(row, card, unique)}
        if 'old_is_not' in row:
            task['inserted'] = bool(row['old_is_not'])
        if 'old_is_pause' in card:
            task['paused'] = bool(card['old_is_pause'])
        if 'old_stereotypes_name' in row:
            task['slot'] = (row['old_stereotypes_name'] or '').strip() or '未登记'
        waiting.append(task)
    return sorted(waiting, key=priority), uncertain, False
