"""新染化料自动领用的同仓移动加权成本。"""
from decimal import Decimal, localcontext

from django.apps import apps
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Abs, RTrim, Upper
from django.db.models.lookups import GreaterThanOrEqual

from .source_calculations import decimal, store_value
from .source_execution_state import active


def material_code(value):
    return value.rstrip(' ').upper()


def unpriced_movement(direction):
    quantity = f'old_{direction}_qty'
    amount = f'old_{direction}_money'
    unexplained_history_zero = Q(source_batch_id__isnull=False) & Q(
        GreaterThanOrEqual(Abs(F(quantity) * F('old_price')), Decimal('0.005')),
    )
    return (Q(**{quantity + '__gt': 0}) | Q(**{quantity + '__lt': 0})) & (
        Q(**{amount + '__isnull': True})
        | (Q(**{amount: 0}) & (Q(old_price__isnull=True) | Q(old_price__lte=0) | unexplained_history_zero))
    )


def balances(warehouse, at, codes):
    from plugins.erp_warehouse.counting import enabled_opening, lock_scopes, measured

    lock_scopes([('stuff', warehouse)])
    opening = enabled_opening('stuff', warehouse, at)
    ledger = apps.get_model('erp_warehouse.SourceDyeStuffStockBook')
    movements = active(ledger.objects.filter(old_ware_house_id=warehouse))
    movements = movements.filter(Q(old_book_date__lte=at) | Q(old_book_date__isnull=True))
    opening_cost_missing = set()
    if opening is not None:
        movements = movements.filter(source_batch_id__isnull=True, old_book_date__gte=opening.baseline_at)
        for line in opening.lines.all():
            code = line.dimensions.get('StuffID')
            if code and decimal(measured(line).get('Qty')):
                opening_cost_missing.add(material_code(code))

    movements = (movements.annotate(code=Upper(RTrim('old_stuff_id'))).filter(code__in=codes)
                 .order_by().values('code').annotate(
                     incoming=Sum('old_in_qty'), outgoing=Sum('old_out_qty'),
                     in_value=Sum('old_in_money'), out_value=Sum('old_out_money'),
                     unpriced=Count('pk', filter=unpriced_movement('in') | unpriced_movement('out')),
                     undated=Count('pk', filter=Q(old_book_date__isnull=True))))
    available = {}
    for row in movements:
        if row['unpriced'] or row['undated']:
            available[row['code']] = (None, None, '库存流水缺实物金额或业务日期')
        else:
            available[row['code']] = ((row['incoming'] or 0) - (row['outgoing'] or 0),
                                      (row['in_value'] or 0) - (row['out_value'] or 0), '')
    for code in codes & opening_cost_missing:
        available[code] = (None, None, '实物期初有数量，缺同仓期初金额')
    return available


def value_lines(warehouse, at, rows):
    """按出库明细顺序计价，并在扣完同仓结存时结清分位尾差。"""
    if not rows:
        return []
    prototype = apps.get_model('erp_warehouse.SourceDyeStuffOutDetail')()
    from plugins.erp_finance.inventory_mode import resolve_mode
    if resolve_mode(None, at):
        return [(None, None, {'method': 'month_end', 'warehouse': warehouse}) for _ in rows]
    opening = balances(warehouse, at, {material_code(code) for code, _ in rows})
    available = opening.copy()
    valuations = []
    with localcontext() as arithmetic:
        arithmetic.prec = 60
        for material, quantity in rows:
            code = material_code(material)
            remaining, value, reason = available.get(code, (0, 0, ''))
            price = amount = None
            if not reason:
                initial_quantity, initial_value, _ = opening.get(code, (0, 0, ''))
                if remaining <= 0 or quantity > remaining:
                    reason = '出库前同仓可计价结存数量不足'
                elif initial_value <= 0:
                    reason = '出库前同仓结存金额无可靠正值'
                else:
                    price = initial_value / initial_quantity
                    issued = initial_quantity - remaining + quantity
                    cumulative = store_value(prototype, 'Amount', issued * price)[1]
                    amount = cumulative - (initial_value - value)
            valuations.append((price, amount, {
                'method': 'pending' if reason else 'moving_average',
                'warehouse': warehouse,
                'available_quantity': str(remaining) if remaining is not None else None,
                'available_amount': str(value) if value is not None else None,
                'reason': reason,
            }))
            available[code] = ((remaining - quantity, value - amount, '') if not reason
                               else (None, None, reason))
    return valuations
