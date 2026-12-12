"""Split only this invoice's difference. Keep original allocation for credit notes."""
from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q

from . import configuration, generation
from .models import LotMovement
from .posting import ZERO
from .valuation import active_lots, policy_for, position


def remaining_variance(lot, active, blue, original, fraction):
    """Trace the blue invoice's stock component through subsequent lot movements."""
    if original['lot'] != lot.pk or not blue.is_active or blue.voucher.status != 'posted':
        raise ValidationError('原蓝票或调价批次无效。')
    if not Decimal(original['stock']):
        return {}
    amounts = defaultdict(Decimal)
    quantities = defaultdict(Decimal, {lot.location: lot.quantity})
    recorded = {}
    for move in active.order_by('pk'):
        if move.generation_id == blue.pk:
            if move.quantity or move.destination in recorded:
                raise ValidationError('原蓝票批次分配重复或数量异常。')
            recorded[move.destination] = move.amount
            amounts[move.destination] += move.amount
            continue
        if not move.quantity:
            continue
        if move.origin:
            available = quantities[move.origin]
            if not 0 < move.quantity <= available:
                raise ValidationError('原蓝票批次后续流转数量异常。')
            part = generation.cents(amounts[move.origin] * move.quantity / available)
            amounts[move.origin] -= part
            quantities[move.origin] -= move.quantity
            if move.destination:
                amounts[move.destination] += part
        elif recorded:
            raise ValidationError('原批次调价后有退回，请核实退回成本中的价差份额。')
        if move.destination:
            quantities[move.destination] += move.quantity
    if (recorded != {k: Decimal(v) for k, v in original['locations'].items()}
            or sum(recorded.values(), ZERO) != Decimal(original['stock'])):
        raise ValidationError('原蓝票调价快照和批次记录不一致。')
    before, after = fraction
    return {key: generation.cents(value * before) - generation.cents(value * after)
            for key, value in amounts.items() if value}


def split(book, settings, receipt, supplier, account_id, amount, day, *, blue=None, fraction=None):
    policy = policy_for(receipt.material, day) if receipt.material_id else None
    original = blue.source_values.get('split') if blue else None
    if original and original.get('lot') and policy and policy.method != 'lot':
        raise ValidationError('批次政策已经切换，请先核实红票对应的期初承接及发出去向。')
    if (original and original.get('monthly')) or (not blue and policy and policy.method == 'monthly'):
        return monthly(book, settings, receipt, supplier, account_id, amount, day, policy, original)
    if not original and (blue or not policy or policy.method != 'lot'):
        return None
    lot = active_lots(book, day).filter(receipt=receipt).first()
    if not lot or lot.day > day:
        raise ValidationError('请先核实入库对应的财务批次。')
    active = lot.moves.filter(Q(generation=None) | Q(generation__is_active=True))
    if active.filter(day__gt=day).exists() or active.exclude(generation=None).exclude(generation__voucher__status='posted').exists():
        raise ValidationError('请先处理批次未过账业务或晚于本次调整的流转。')
    remaining, _ = position(lot)
    returned = generation.active_amount(receipt.allocations.filter(rule__code='purchase-return'), 'allocated_quantity')
    base = Decimal(receipt.source_values.get('opening_received', receipt.allocated_quantity)) - returned
    if base <= 0 or remaining > base:
        raise ValidationError('采购实退、净发出和结存数量不平。')
    if original:
        traced = remaining_variance(lot, active, blue, original, fraction)
        stock = sum(traced.values(), ZERO)
    else:
        stock = generation.cents(amount * remaining / base)
    issued = amount - stock
    expense_id = original['expense'] if original else policy.variance_account_id
    if issued and not expense_id:
        raise ValidationError('请先核定已发出部分的成本差异科目。')
    inventory = configuration.original_line(receipt, 'debit', stock)
    if account_id and account_id not in (inventory['account'], expense_id):
        raise ValidationError('价差科目与已批准的批次政策不一致。')
    lines = [inventory] if stock else []
    if issued:
        lines.append(generation.variance_line(book, settings, receipt, supplier, expense_id, issued))
    shares = {}
    assigned = cumulative = ZERO
    if stock:
        locations = set(active.values_list('destination', flat=True)) | {lot.location}
        for location in sorted(locations - {''}):
            qty, value = position(lot, location)
            if not qty:
                continue
            cumulative += qty
            delta = traced.get(location, ZERO) if original else generation.cents(stock * cumulative / remaining) - assigned
            if value + delta <= 0:
                raise ValidationError('调价将产生非正批次余额，请核实。')
            if delta:
                shares[location] = str(delta)
            assigned += delta
    if assigned != stock:
        raise ValidationError('批次调价未分配完毕。')
    return lines, {'lot': lot.pk, 'remaining': str(remaining), 'base': str(base), 'stock': str(stock),
                   'issued': str(issued), 'expense': expense_id, 'locations': shares,
                   'blue': blue.pk if blue else None}


def monthly(book, settings, receipt, supplier, account_id, amount, day, policy, original):
    from django.db.models import Case, F, Sum, When
    from .models import VoucherLine, ValuationRun

    if not policy or policy.method != 'monthly':
        raise ValidationError('原加权计价政策已变化，请先复核承接依据。')
    if ValuationRun.objects.filter(policy=policy, period__year=day.year, period__month=day.month,
                                   confirmed=True).exists():
        raise ValidationError('该物料本月计价已确认，请先按依赖顺序撤销再调整。')
    inventory = configuration.original_line(receipt, 'debit', amount)
    lines = VoucherLine.objects.filter(account_id=inventory['account'], aux_links__item=receipt.material,
        voucher__book=book, voucher__status='posted', voucher__voided_at=None,
        voucher__is_history_reference=False, voucher__voucher_date__lte=day)
    balance = lines.aggregate(qty=Sum(Case(When(debit=ZERO, then=-F('quantity')), default=F('quantity'))),
                              cost=Sum(F('debit') - F('credit')))
    qty, cost = balance['qty'] or ZERO, balance['cost'] or ZERO
    if qty < 0 or cost < 0 or bool(qty) != bool(cost):
        raise ValidationError('加权物料调整前量额异常，请核实库存。')
    expense = original['expense'] if original else policy.variance_account_id
    adjust_stock = bool(qty) and (not original or Decimal(original['stock']) != 0)
    if adjust_stock and cost + amount <= 0:
        raise ValidationError('调整将造成非正库存成本，请核对价差。')
    if not adjust_stock and not expense:
        raise ValidationError('零结存的价差需指定批准的成本差异科目。')
    if account_id and account_id != (inventory['account'] if adjust_stock else expense):
        raise ValidationError('价差科目与加权材料的结存及批准政策不符。')
    line = inventory if adjust_stock else generation.variance_line(book, settings, receipt, supplier, expense, amount)
    return [line], {'monthly': policy.pk, 'remaining': str(qty), 'stock': str(amount if adjust_stock else ZERO),
                    'issued': str(ZERO if adjust_stock else amount), 'expense': expense, 'locations': {}}


def record(logs):
    for entry in logs:
        split_data = entry.source_values.get('split')
        if not split_data:
            continue
        for location, value in split_data['locations'].items():
            LotMovement.objects.create(lot_id=split_data['lot'], generation=entry, day=entry.voucher.voucher_date,
                                       operation=f'variance:{entry.pk}', destination=location, quantity=ZERO,
                                       amount=Decimal(value), evidence=entry.business_reference, creator=entry.creator)
