"""车间明细只在用户展开时返回；小计在分页前按全部筛选结果计算。"""
from collections import Counter, defaultdict
from decimal import Decimal

from rest_framework.exceptions import PermissionDenied

from .rounds import code


def page(rows, filters):
    size = filters.get('page_size', 30)
    offset = (filters.get('page', 1) - 1) * size
    return {'rows': rows[offset:offset + size], 'total': len(rows)}


def subtotal(rows, *, restricted=False):
    reports = [r for r in rows if r['kind'] == 'out']
    weights = [r['weight'] for r in reports if r['weight'] is not None]
    return {'count': len(rows), 'reports': len(reports), 'missing_weight': len(reports) - len(weights),
            'weight': sum(weights, Decimal(0)) if weights or (not reports and not restricted) else None}


def exit_page(rows, summary, filters, work_fields, card_fields):
    dimensions = [key for key, field in (('class_id', 'old_class_id'), ('shift', 'old_shift_id'))
                  if field in work_fields]
    if (filters.keys() & {'class_id', 'shift'}) - set(dimensions):
        raise PermissionDenied('无权按此班别或班组筛选。')
    kinds = {'normal': 'out', 'abnormal': 'abnormal', 'pause': 'pause', 'review': 'review'}
    kind = kinds.get(filters.get('result'))
    selected = []
    groups = defaultdict(list)
    for row in rows:
        flagged = kind == 'review' and row.get('needs_review')
        if row['kind'] not in kinds.values() or (kind and row['kind'] != kind and not flagged):
            continue
        if code(filters.get('card')) not in row['card']:
            continue
        if filters.get('machine') and (row['machine'] or 'unregistered') != filters['machine']:
            continue
        group = tuple((row[key] or '').strip() or '未登记' for key in dimensions)
        if any(key in filters and code(filters[key]) != code(value) for key, value in zip(dimensions, group)):
            continue
        if dimensions:
            groups[group].append(row)
        selected.append(row)
    selected.sort(key=lambda r: (r['at'], r['id']), reverse=True)
    return {
        **page(selected, filters), 'summary': summary, 'subtotal': subtotal(selected, restricted=summary['restricted']),
        'groups': [{**dict(zip(dimensions, key)), **subtotal(items)} for key, items in sorted(groups.items())],
        'columns': [*dimensions, *[name for name, field in (
            ('rolls', 'old_curr_rolls'), ('color_number', 'old_color_num'), ('color', 'old_color_id'),
        ) if field in (*work_fields, *card_fields)]],
    }


def waiting_page(waiting, uncertain, summary, filters, plan_fields, card_fields):
    columns = [name for name, field in (
        ('slot', 'old_stereotypes_name'), ('weight', 'old_plan_weight_qty'), ('inserted', 'old_is_not'),
        ('paused', 'old_is_pause'), ('urgent', 'old_is_hurry'), ('color_number', 'old_color_num'),
        ('delivery', 'old_dlv_date'),
    ) if field in (*plan_fields, *card_fields)]
    if 'slot' in filters and 'slot' not in columns:
        raise PermissionDenied('无权按计划缸位筛选。')
    subset = filters.get('subset')
    rows = uncertain if subset == 'uncertain' else waiting
    if subset == 'past':
        rows = [r for r in rows if r['past']]
    elif subset == 'unassigned':
        rows = [r for r in rows if not r['machine']]
    slots = Counter(row['slot'] for row in rows if 'slot' in row)
    if 'slot' in filters:
        rows = [r for r in rows if r.get('slot') == filters['slot']]
    return {**page(rows, filters), 'summary': summary, 'columns': columns,
            'groups': [{'slot': slot, 'count': count} for slot, count in slots.items()]}
