"""Reconcile physical cost origins against posted material balances at a period cutoff."""
from collections import defaultdict
from decimal import Decimal

from django.apps import apps
from django.db.models import Case, Exists, F, OuterRef, Q, Sum, When

from .models import (LotMovement, MaterialPolicy, ReceiptDecision, ValuationRun,
                     VoucherGenerationLog, VoucherLine)
from .posting import ZERO
from .source_adapters import SOURCES, source_queryset


def material_balances(book, period):
    from .valuation import active_lots
    policies = {p.material_id: p for p in MaterialPolicy.objects.filter(
        material__category__book=book, start__lte=period.starts).select_related('material').order_by('start', 'pk')}
    if not policies:
        return []
    amounts = {}
    entries = VoucherLine.objects.filter(
        voucher__book=book, voucher__voucher_date__lte=period.ends, voucher__status='posted',
        voucher__voided_at=None, voucher__is_history_reference=False, account__code__startswith='1403',
        aux_links__item_id__in=policies)
    for row in entries.order_by().values('aux_links__item_id').annotate(
            qty=Sum(Case(When(debit=ZERO, then=-F('quantity')), default=F('quantity'))),
            value=Sum(F('debit') - F('credit'))):
        amounts[row['aux_links__item_id']] = row['qty'], row['value']
    batch_items = [pk for pk, policy in policies.items() if policy.method == 'lot']
    sources = active_lots(book, period.ends).filter(material_id__in=batch_items).filter(
        Q(receipt=None) | Q(receipt__is_active=True, receipt__voucher__status='posted', receipt__voucher__voided_at=None))
    positions = defaultdict(lambda: [ZERO, ZERO])
    for lot, item, origin, qty, cost in sources.values_list('pk', 'material_id', 'location', 'quantity', 'amount'):
        positions[lot, item, origin] = [qty, cost]
    moves = LotMovement.objects.filter(lot__in=sources, day__lte=period.ends).filter(
        Q(generation=None) | Q(generation__is_active=True))
    for lot, item, origin, dest, qty, cost in moves.values_list(
            'lot_id', 'lot__material_id', 'origin', 'destination', 'quantity', 'amount').iterator():
        for location, sign in [(origin, -1), (dest, 1)]:
            if location:
                position = positions[lot, item, location]
                position[0] += sign * qty
                position[1] += sign * cost
    totals = defaultdict(lambda: [ZERO, ZERO])
    problems = {}
    for (lot, item, location), (qty, cost) in positions.items():
        if qty < 0 or cost < 0 or bool(qty) != bool(cost):
            problems[item] = f'批次 {lot} 仓位 {location} 量额异常'
        totals[item][0] += qty
        totals[item][1] += cost
    for run in ValuationRun.objects.filter(period=period, confirmed=True).select_related('policy'):
        totals[run.policy.material_id] = Decimal(run.snapshot['remaining']), Decimal(run.snapshot['balance'])
    report = []
    for item, policy in policies.items():
        qty, cost = amounts.get(item, (ZERO, ZERO))
        if qty < 0 or cost < 0 or bool(qty) != bool(cost):
            problems[item] = '总账材料量额异常'
        checked = policy.method == 'lot' or item in totals
        expected, value = totals[item]
        if checked and (qty, cost) != (expected, value):
            problems.setdefault(item, '计价结存与已过账存货不符')
        report.append({'material': policy.material.code, 'method': policy.get_method_display(),
                       'quantity': str(expected) if checked else None, 'amount': str(value) if checked else None,
                       'ledger_quantity': str(qty), 'ledger_amount': str(cost),
                       'problem': problems.get(item, ''), 'checked': checked})
    return report


def exceptions(book, period):
    from .reconciliation import finished_goods
    for row in material_balances(book, period):
        if row['problem']:
            yield f"{row['material']} {row['problem']}。"
    logs = VoucherGenerationLog.objects.filter(voucher__book=book, voucher__voided_at=None, is_active=True)
    sales = logs.filter(voucher__period=period, rule__code='delivery')
    costs = logs.filter(rule__code='delivery-cost', voucher__voucher_date__lte=period.ends)
    if sales.filter(source_values__finance_trade='own-sale').exclude(
            Exists(costs.filter(source_model=SOURCES['delivery'].detail, source_pk=OuterRef('source_line_pk'))) |
            Exists(costs.filter(voucher_id=OuterRef('voucher_id'), source_values__has_key='dispatch_event'))).exists():
        yield '自产销售已确认收入，缺销售成本。'
    if sales.filter(source_values__finance_trade='processing').exclude(Exists(
            logs.filter(rule__code='production-transfer', matched_id=OuterRef('pk'), voucher__period=period))).exists():
        yield '加工收入尚未关联工卡履约成本。'
    if logs.filter(rule__code='delivery-dispatch', voucher__voucher_date__lte=period.ends).exists():
        for row in finished_goods(book, book.opening_date, period.ends):
            if Decimal(row['difference']):
                yield f"{row['account_code']} 业务成本与总账不符，请核对发出和退回。"
    spec = SOURCES['stuff-in']
    pending = source_queryset(apps.get_model(spec.head), None).filter(
        Q(old_sheet_kind=13) | Q(old_sheet_kind=11, source_batch__isnull=False),
        old_sheet_date__date__range=(period.starts, period.ends))
    pending = pending.filter(Exists(source_queryset(apps.get_model(spec.stock), None).filter(
        old_sheet_series=OuterRef('old_sheet_series'), old_book_kind=OuterRef('old_sheet_kind'))))
    if pending.exclude(Exists(ReceiptDecision.objects.filter(
            book=book, head_id=OuterRef('pk'), kind=OuterRef('old_sheet_kind')))).exclude(Exists(
            logs.filter(source_model=spec.head, source_pk=OuterRef('pk'), rule__code='stuff-in'))).exists():
        yield '存在未核实性质的染化料入库单，请确认自购、期初或调拨。'
