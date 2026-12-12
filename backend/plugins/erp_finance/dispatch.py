"""Allocate a posted goods-in-transit line to confirmed or physically returned quantities."""
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.utils import timezone

from . import configuration, generation, phase4
from .models import Account, VoucherGenerationLog, VoucherRule
from .partners import resolve_partner
from .source_adapters import SOURCES, get_fact


def policy(book, day):
    sales = configuration.effective(book, day).get('sales', {})
    return sales.get('confirm_on') == 'signed' and sales.get('use_dispatch') is True


def price(source, quantity):
    uses = source.allocations.filter(rule__code__in=['delivery-cost', 'delivery-dispatch-return'])
    taken = generation.active_amount(uses, 'allocated_quantity')
    spent = generation.active_amount(uses, 'allocated_amount')
    if quantity <= 0 or taken + quantity > source.allocated_quantity:
        raise ValidationError('签收及未售退回合计超过原发出数量。')
    amount = generation.cents(source.allocated_amount * (taken + quantity) / source.allocated_quantity) - spent
    if amount <= 0:
        raise ValidationError('本次发出商品成本为零，请核实分配精度。')
    return amount


def billing(source, quantity, data):
    from .source_adapters import decimal_source

    unit = data.get('billing_unit', 'kg')
    measured = data.get('billing_quantity')
    if unit in ('kg', '吨'):
        expected = quantity if unit == 'kg' else quantity / 1000
        if (measured is not None and measured != expected) or expected != expected.quantize(Decimal('0.000001')):
            raise ValidationError('计费量与签收重量不一致或精度不足。')
        return expected
    limit = decimal_source(source.source_values.get('length' if unit == '米' else 'rolls'))
    if not measured or not limit or measured > limit or (unit == '条' and measured != int(measured)):
        raise ValidationError('未提供有效的原发出计费量和本次签收计费量。')
    return measured


def sign(book, period, actor, request, data):
    source = generation.match_log(book, data['dispatch'], {'delivery-dispatch'}, linked=True)
    if source.voucher.voucher_date > data['day']:
        raise ValidationError('签收不得早于发货。')
    fact = get_fact('delivery', source.source_pk, request, book=book)
    customer = resolve_partner(book, 'customer', fact['partner'], day=data['day'])
    qty, net, tax = data['quantity'], data['net'], data['tax']
    unit = data.get('billing_unit', 'kg')
    charged = billing(source, qty, data)
    event = f"{book.pk}:sign:{source.pk}:{data['reference']}"
    prior = VoucherGenerationLog.objects.filter(idempotency_key=event, is_active=True).first()
    if prior:
        if (prior.allocated_quantity != charged or prior.source_values.get('invoice_unit') != unit
                or Decimal(prior.source_values.get('cost_weight', prior.allocated_quantity)) != qty
                or prior.voucher.voucher_date != data['day']
                or prior.source_values['finance_price'] != {'net': str(net), 'tax': str(tax)}):
            raise ValidationError('签收事件编号已经使用，原始数量、价税或日期不一致。')
        return prior.voucher
    sales = VoucherGenerationLog.objects.filter(voucher__book=book, rule__code='delivery', is_active=True,
                                                source_values__dispatch_event=source.pk)
    if sales.exclude(source_values__invoice_unit=unit).exists():
        raise ValidationError('同一发出行的签收计费单位不一致。')
    if unit in ('米', '条'):
        limit = Decimal(source.source_values['length' if unit == '米' else 'rolls'])
        if generation.active_amount(sales, 'allocated_quantity') + charged > limit:
            raise ValidationError('累计签收计费量超过原发出计费量。')
    amount = price(source, qty)
    settings = configuration.effective(book, data['day'])
    rule = VoucherRule.objects.get(book=book, code='delivery', enabled=True)
    fact['source_values']['settlement'] = {'tax_at_delivery': settings.get('sales', {}).get('tax_at_delivery')}
    lines = generation.posting_lines(rule, {'net': net, 'gross': net + tax, 'tax': tax}, customer, charged,
                                     book=book, settings=settings, fact=fact, trade='own-sale')
    income = next(line for line in lines if line['component'] == 'net')
    receivable = next(line for line in lines if 'debit' in line)
    accounts = {'debit': receivable['account'], 'income': income['account']}
    if tax:
        accounts['tax'] = next(line['account'] for line in lines if line['component'] == 'tax')
    values = fact['source_values']
    values.pop('settlement', None)
    values.update(finance_accounts=accounts, finance_price={'net': str(net), 'tax': str(tax)},
                  finance_aux={'income': income['aux_items'], 'debit': receivable['aux_items']},
                  finance_trade='own-sale', invoice_unit=unit, cost_weight=str(qty), dispatch_event=source.pk)
    item = {**generation.fields_for_log(fact), 'partner': customer.code, 'partner_item': customer,
            'business_reference': data['reference'], 'idempotency_key': event, 'allocated_quantity': charged,
            'allocated_amount': net + tax}
    expense = Account.objects.get(book=book, code='640102', enabled=True, children__isnull=True)
    cost = configuration.original_line(source, 'debit', amount)
    cost['credit'] = cost.pop('debit')
    lines.extend([cost, {'account': expense.pk, 'debit': amount}])
    allocation = {'rule': VoucherRule.objects.get(book=book, code='delivery-cost', enabled=True),
                  'matched': source, 'business_reference': data['reference'], 'idempotency_key': event + ':cost',
                  'source_values': {'dispatch_event': source.pk, 'finance_accounts': {
                      'credit': cost['account'], 'debit': expense.pk},
                      'finance_aux': {'credit': cost['aux_items'], 'debit': []}},
                  'allocated_amount': amount, 'allocated_quantity': qty}
    return phase4.mechanism(book, period, data['voucher_word'], actor, 'delivery', data['reference'],
                            lines, [item, allocation], data['day'])


def returned_quantity(source, row, values):
    from .source_adapters import decimal_source
    from django.apps import apps
    from plugins.erp_base.source_execution_state import active

    if source.voucher.status != 'posted' or timezone.localdate(row.old_sheet_date) < source.voucher.voucher_date:
        raise ValidationError('请先过账原发出商品凭证并核对退库日期。')
    qty = decimal_source(values['weight'])
    moves = active(apps.get_model('erp_warehouse.SourceDyeProdStockBook').objects.all()).filter(
        old_sheet_series=row.old_sheet_series, old_detail_no=row.old_sheet_series, old_book_kind=row.old_sheet_kind,
        old_ware_house_id=row.old_ware_house_id, old_prod_id=source.source_values['material'])
    if not qty or qty <= 0 or moves.count() != 1:
        raise ValidationError('未售退回需要唯一的原实退流水。')
    move = moves.get()
    from .automatic_facts import cost_weight
    if qty != cost_weight(move.old_in_net_kg, move.old_in_weight_qty):
        raise ValidationError('实际退回的计价重量不符。')
    if values.get('weight_basis') != source.source_values.get('weight_basis', 'gross'):
        raise ValidationError('退回与发出重量口径不同。')
    return qty


def return_unsold(book, source, row, entry, values):
    qty = returned_quantity(source, row, values)
    amount = price(source, qty)
    inventory = configuration.original_line(source, 'credit', amount)
    inventory['debit'] = inventory.pop('credit')
    transit = configuration.original_line(source, 'debit', amount)
    transit['credit'] = transit.pop('debit')
    values.update(finance_accounts={'debit': inventory['account'], 'credit': transit['account']},
                  finance_aux={'debit': inventory['aux_items'], 'credit': transit['aux_items']})
    entry.update(matched=source, allocated_quantity=qty)
    return [inventory, transit], amount


def return_sold(book, period, actor, row, data):
    from .trade_movements import movement_payload, return_lines

    day = timezone.localdate(row.old_sheet_date)
    sale = generation.match_log(book, data['sale'], {'delivery'})
    if sale.voucher.voucher_date > day or sale.source_values.get('dispatch_event') != data['dispatch']:
        raise ValidationError('退库日期或原签收明细不符。')
    source = generation.match_log(book, data['dispatch'], {'delivery-dispatch'}, linked=True)
    cost = sale.voucher.generation_rows.filter(rule__code='delivery-cost', matched=source, is_active=True).first()
    if not cost or cost.allocated_quantity != Decimal(sale.source_values.get('cost_weight', sale.allocated_quantity)):
        raise ValidationError('找不到对应签收成本。')
    identity = {'source_model': row._meta.label, 'source_pk': row.pk}
    previous = VoucherGenerationLog.objects.filter(
        **identity, voucher__book=book, is_active=True,
        rule__code__in=['delivery-dispatch-return', 'delivery-return', 'delivery-cost-return'])
    if previous.exists():
        repeat = previous.filter(rule__code='delivery-return', matched=sale).first()
        if repeat:
            return repeat.voucher
        raise ValidationError('该实退单已处理，请核对原凭证。')
    values = movement_payload(row)
    qty = returned_quantity(source, row, values)
    reference = row.old_sheet_no or str(row.pk)
    key = f'{book.pk}:delivery-return:{row._meta.label}:{row.pk}'
    entry = {**identity, 'idempotency_key': key, 'business_reference': reference, 'source_values': values.copy()}
    lines, gross = return_lines(book, 'delivery-return', row, entry['source_values'], entry, target=sale)
    entry['allocated_amount'] = gross
    prior = cost.allocations.filter(rule__code='delivery-cost-return')
    used = generation.active_amount(prior, 'allocated_quantity')
    total_billed = generation.active_amount(sale.allocations.filter(rule__code='delivery-return'), 'allocated_quantity')
    if used + qty > cost.allocated_quantity or (
            (used + qty == cost.allocated_quantity) != (total_billed + entry['allocated_quantity'] == sale.allocated_quantity)):
        raise ValidationError('退库数量超过签收数量或与计价数量不符。')
    amount = (generation.cents(cost.allocated_amount * (used + qty) / cost.allocated_quantity)
              - generation.active_amount(prior, 'allocated_amount'))
    if amount <= 0:
        raise ValidationError('退库成本不足一分，请核实尾差。')
    inventory = configuration.original_line(source, 'credit', amount)
    inventory['debit'] = inventory.pop('credit')
    expense = configuration.original_line(cost, 'debit', amount)
    expense['credit'] = expense.pop('debit')
    values.update(finance_accounts={'debit': inventory['account'], 'credit': expense['account']},
                  finance_aux={'debit': inventory['aux_items'], 'credit': expense['aux_items']})
    rule = VoucherRule.objects.filter(book=book, code='delivery-cost-return', enabled=True).first()
    if not rule:
        raise ValidationError('未启用销售成本退回规则。')
    allocation = {**identity, 'rule': rule, 'matched': cost, 'business_reference': reference,
                  'source_values': values, 'idempotency_key': key + ':cost',
                  'allocated_quantity': qty, 'allocated_amount': amount}
    return phase4.mechanism(book, period, data['voucher_word'], actor, 'delivery-return', reference,
                            lines + [inventory, expense], [entry, allocation], day)
