from decimal import Decimal

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from plugins.erp_base.source_context import document_context
from plugins.erp_base.source_execution_state import active

from . import configuration, generation, phase4, posting
from .automatic_facts import delivery_movement, cost_weight
from .models import Account, AccountingPeriod, AuxItem, FinanceInvoiceAllocation, VoucherGenerationLog, VoucherWord


def original_log(book, code, model, ids):
    rows = list(VoucherGenerationLog.objects.filter(
        voucher__book=book, voucher__voided_at__isnull=True, rule__code=code,
        source_model=model, source_line_pk__in=ids, is_active=True,
    ).select_related('rule', 'voucher')[:2])
    return rows[0] if len(rows) == 1 else None


def movement_payload(row):
    if row.SOURCE_TABLE == 'ProdOutDetail':
        head = row.source_parent_1
        move = delivery_movement(head, row) if head and head.old_sheet_date else None
        if move is None or row.old_yarn_category != '本厂采购':
            raise ValidationError('自产出库缺本厂货权或可核实的实际出库重量。')
        context = document_context(head)
        origin = context.effects.get('product_dispatch_origin', {}) if context else {}
        source = origin.get('source', {}) if origin.get('line_id') == row.pk else {}
        return {'date': head.old_sheet_date.isoformat(), 'move': move.pk, 'amount': str(move.old_out_money),
                'weight': str(cost_weight(row.old_net_kg, move.old_out_weight_qty, move.old_out_net_kg)), 'completion_id': source.get('id'),
                'weight_basis': 'net' if row.old_net_kg is not None or move.old_out_net_kg is not None else 'gross',
                'length': str(move.old_out_length_qty), 'rolls': str(move.old_out_rolls),
                'in_number': row.old_in_sheet_no, 'material': row.old_prod_id, 'project': row.old_job_sheet_no}
    context = document_context(row)
    key = 'product_dispatch_origin' if row.SOURCE_TABLE == 'ProdIn' else 'purchase_return_origin'
    effect = context.effects.get(key, {}) if context else {}
    if row.SOURCE_TABLE == 'ProdIn':
        if effect.get('purpose') != 'delivery_return':
            raise ValidationError('未找到原交付明细。')
        return {'date': row.old_sheet_date.isoformat(), 'line': effect['source']['id'],
                'weight': str(row.old_net_kg if row.old_net_kg is not None else row.old_weight_qty),
                'weight_basis': 'net' if row.old_net_kg is not None else 'gross',
                'stock_weight': str(row.old_weight_qty),
                'length': str(row.old_length_qty), 'rolls': str(row.old_rolls)}
    if row.old_sheet_kind != 16 or not effect:
        raise ValidationError('未找到原采购入库明细。')
    label = row._meta.label + 'Detail'
    detail = active(apps.get_model(label).objects.all()).get(pk=effect['line_id'], source_parent_1=row)
    from .source_adapters import SOURCES
    from .stock_measure import FABRIC_UNITS, stock_unit, unit

    rule = PURCHASE_RETURN_RULES[row.SOURCE_TABLE]
    spec = SOURCES[rule]
    if rule == 'fabric-in':
        detail_no, qty_field = detail.old_rece_sheet_no, 'old_in_weight_qty'
        quantity, raw_unit = detail.old_weight_qty, FABRIC_UNITS.get(row.old_stock_unit, '')
        length = detail.old_length_qty
    else:
        detail_no, qty_field = detail.old_detail_no, 'old_in_qty'
        quantity = getattr(detail, spec.quantity)
        raw_unit = (unit(detail.old_unit) if rule == 'stuff-in' else '') or stock_unit(
            rule, detail.old_stuff_id if rule == 'stuff-in' else detail.old_article_id,
        )
        length = None
    moves = list(active(apps.get_model(spec.stock).objects.all()).filter(
        old_sheet_series=row.old_sheet_series, old_detail_no=detail_no, old_book_kind=16,
    ).values_list('pk', qty_field, *(['old_in_length_qty'] if rule == 'fabric-in' else []))[:2])
    if len(moves) != 1:
        raise ValidationError('采购退货缺少唯一的实际退货库存流水。')
    if rule == 'fabric-in' and raw_unit == '米':
        agrees = length is not None and moves[0][2] == -abs(length)
        agrees = agrees and (quantity is None or moves[0][1] == -abs(quantity))
    else:
        agrees = quantity is not None and moves[0][1] == -abs(quantity)
        if rule == 'fabric-in' and length is not None:
            agrees = agrees and moves[0][2] == -abs(length)
    if not agrees:
        raise ValidationError('采购退货明细和实际退货库存流水不一致。')
    amounts = {key: str(value) if value is not None else None
               for key, value in {'weight': quantity, 'length': length, 'amount': detail.old_amount}.items()}
    return {'date': row.old_sheet_date.isoformat(), 'line': effect['source']['id'], 'return_line': detail.pk,
            **amounts, 'unit': raw_unit, 'stock_move': moves[0][0],
            **({'package': effect['package']} if rule == 'article-in' and effect.get('package') else {})}


PURCHASE_RETURN_RULES = {'GrayIn': 'fabric-in', 'ArticleIn': 'article-in', 'StuffIn': 'stuff-in'}


def completion_source(book, values, day):
    label = 'erp_warehouse.SourceDyeProdIn'
    heads = active(apps.get_model(label).objects.all()).filter(old_sheet_kind=11)
    if values['completion_id']:
        heads = heads.filter(pk=values['completion_id'])
    elif values['in_number']:
        heads = heads.filter(old_sheet_no=values['in_number'])
    else:
        raise ValidationError('自产出库待计价，请从明确的完工入库批次发货。合卡请按有依据的批次分行。')
    original = list(heads.values_list('pk', flat=True)[:2])
    if len(original) != 1:
        raise ValidationError('原完工入库批次不存在或重复，请核实出库来源。')
    logs = list(VoucherGenerationLog.objects.filter(
        voucher__book=book, voucher__voucher_date__lte=day, voucher__voided_at__isnull=True,
        voucher__is_history_reference=False, rule__code='production-transfer', source_model=label,
        source_pk=original[0], is_active=True,
    )[:2])
    if len(logs) != 1:
        raise ValidationError('该批次缺少唯一有效的原完工入库凭证。')
    log = logs[0]
    if (log.allocated_quantity <= 0 or not log.source_values.get('finance_accounts')
            or any((line['material'], line['project']) != (values['material'], values['project'])
                   or line.get('weight_basis', 'gross') != values.get('weight_basis', 'gross')
                   for line in log.source_values['completion'])):
        raise ValidationError('原完工凭证与出库的物料、工卡或批次数量不符，请核实成本归属。')
    return log


def cost_lines(book, row, values, entry, day, returning):
    from .source_adapters import decimal_source

    qty = decimal_source(values['weight'])
    if qty is None or qty <= 0:
        raise ValidationError('实际出退库重量须为正数。')
    if returning:
        label = 'erp_warehouse.SourceDyeProdStockBook'
        match = active(apps.get_model(label).objects.all()).filter(
            old_sheet_series=row.old_sheet_series, old_detail_no=row.old_sheet_series,
            old_book_kind=row.old_sheet_kind, old_ware_house_id=row.old_ware_house_id,
        )
        move = match.first()
        if match.count() != 1 or cost_weight(move.old_in_net_kg, move.old_in_weight_qty) != qty:
            raise ValidationError('销售退回缺少唯一对应的实退库存流水。')
        target = VoucherGenerationLog.objects.filter(
            voucher__book=book, voucher__voided_at__isnull=True, is_active=True, rule__code='delivery-cost',
            source_model='erp_warehouse.SourceDyeProdOutDetail', source_pk=values['line'],
            voucher__voucher_date__lte=day, matched__isnull=False,
        ).first()
        if target is None:
            raise ValidationError('退货缺少可核实的原交付成本凭证。')
        if target.source_values.get('weight_basis', 'gross') != values['weight_basis']:
            raise ValidationError('退货与原发出计价重量口径不同。')
        used = target.allocations.filter(rule__code='delivery-cost-return')
        taken = generation.active_amount(used, 'allocated_quantity')
        spent = generation.active_amount(used, 'allocated_amount')
    else:
        target = completion_source(book, values, day)
        issues = target.allocations.filter(rule__code__in=['delivery-cost', 'delivery-dispatch'])
        returns = VoucherGenerationLog.objects.filter(matched__in=issues.filter(is_active=True),
                                                       rule__code__in=['delivery-cost-return', 'delivery-dispatch-return'])
        signed_returns = VoucherGenerationLog.objects.filter(
            matched__matched__in=issues.filter(is_active=True, rule__code='delivery-dispatch'),
            matched__is_active=True, rule__code='delivery-cost-return')
        returns = returns | signed_returns
        taken = (generation.active_amount(issues, 'allocated_quantity')
                 - generation.active_amount(returns, 'allocated_quantity'))
        spent = (generation.active_amount(issues, 'allocated_amount')
                 - generation.active_amount(returns, 'allocated_amount'))
    if taken + qty > target.allocated_quantity:
        raise ValidationError('累计出库或退货重量超过原批次可结转数量。')
    amount = generation.cents(target.allocated_amount * (taken + qty) / target.allocated_quantity) - spent
    if amount < 0:
        raise ValidationError('取数后成本金额为负数，请核实原批次和已结转金额。')
    if not amount:
        raise ValidationError('本次按原批次成本分配后为 0.00，请核对可结转重量及尾差。')
    entry.update(matched=target, allocated_quantity=qty)
    if returning:
        inventory = configuration.original_line(target, 'credit', amount)
        cost = configuration.original_line(target, 'debit', amount)
        inventory['debit'] = inventory.pop('credit')
        cost['credit'] = cost.pop('debit')
    else:
        inventory = configuration.original_line(target, 'debit', amount)
        inventory['credit'] = inventory.pop('debit')
        target_code = '1406' if entry.get('dispatch') else '640102'
        expense = Account.objects.filter(book=book, code=target_code, enabled=True, children__isnull=True).first()
        if expense is None:
            raise ValidationError('请先核实发出商品和自产销售成本末级科目。')
        settings = configuration.effective(book, day)
        items = {item.category.code: item for item in AuxItem.objects.filter(
            pk__in=inventory['aux_items'],
        ).select_related('category') if item.category.code == 'project'}
        cost = {'account': expense.pk, 'debit': amount,
                'aux_items': configuration.applicable_items(settings, expense, items)}
    values['finance_accounts'] = {'debit': (inventory if returning else cost)['account'],
                                  'credit': (cost if returning else inventory)['account']}
    values['finance_aux'] = {'debit': (inventory if returning else cost)['aux_items'],
                             'credit': (cost if returning else inventory)['aux_items']}
    return [inventory, cost], amount


@transaction.atomic
def generate_for_movement(book_id, row, actor, *, cost_return=False, unsold=False):
    book = posting.lock_book(book_id)
    if not book.auto_voucher and not unsold:
        return
    row = active(type(row).objects.all()).get(pk=row.pk)
    from .inventory_mode import resolve_mode
    head = row.source_parent_1 if row.SOURCE_TABLE == 'ProdOutDetail' else row
    if resolve_mode(book, getattr(head, 'old_sheet_date', None)):
        if unsold:
            raise ValidationError('本期请在月末工作台按原发货办理实退。')
        return
    if row.SOURCE_TABLE in PURCHASE_RETURN_RULES:
        context = document_context(row)
        terms = context.effects.get('purchase_return_origin', {}).get('terms') if context else None
        if terms is not None and (not row.old_supplier_id or Decimal(terms['amount']) == 0):
            return
    code = 'delivery-cost-return' if cost_return else (
        {'ProdOutDetail': 'delivery-cost', 'ProdIn': 'delivery-return'}.get(row.SOURCE_TABLE, 'purchase-return')
    )
    from . import dispatch
    dispatch_source = None
    if code == 'delivery-cost':
        day = timezone.localdate(row.source_parent_1.old_sheet_date)
        if dispatch.policy(book, day):
            code = 'delivery-dispatch'
        elif configuration.effective(book, day).get('sales', {}).get('confirm_on') == 'signed':
            revenue = original_log(book, 'delivery', 'erp_warehouse.SourceDyeProdOut', [row.pk])
            if not revenue:
                raise ValidationError('等待签收及收入确认后结转销售成本。')
            day = revenue.voucher.voucher_date
    else:
        day = timezone.localdate(row.old_sheet_date)
    if row.SOURCE_TABLE == 'ProdIn':
        detail_pk = movement_payload(row)['line']
        dispatch_source = VoucherGenerationLog.objects.filter(
            voucher__book=book, rule__code='delivery-dispatch', source_pk=detail_pk, is_active=True).first()
        if dispatch_source:
            if VoucherGenerationLog.objects.filter(
                    voucher__book=book, is_active=True, source_model=row._meta.label, source_pk=row.pk,
                    rule__code__in=['delivery-return', 'delivery-cost-return']).exists():
                if unsold:
                    raise ValidationError('该入库单已按已售退回处理。')
                return
            if not cost_return:
                return
            if not unsold and dispatch_source.allocations.filter(rule__code='delivery-cost', is_active=True).exists():
                raise ValidationError('原发出已有签收，请明确本次退库对应已售或未售部分。')
            code = 'delivery-dispatch-return'
    key = f'{book.pk}:{code}:{row._meta.label}:{row.pk}'
    if VoucherGenerationLog.objects.filter(idempotency_key=key, is_active=True).exists():
        return
    values = movement_payload(row)
    entry = {'idempotency_key': key, 'business_reference': getattr(row, 'old_sheet_no', '') or str(row.pk),
             'source_model': row._meta.label, 'source_pk': row.pk, 'source_values': values}
    if code == 'delivery-dispatch-return':
        lines, amount = dispatch.return_unsold(book, dispatch_source, row, entry, values)
    elif code in {'delivery-cost', 'delivery-cost-return', 'delivery-dispatch'}:
        entry['dispatch'] = code == 'delivery-dispatch'
        lines, amount = cost_lines(book, row, values, entry, day, cost_return)
        entry.pop('dispatch')
    else:
        lines, amount = return_lines(book, code, row, values, entry)
    period, _ = AccountingPeriod.objects.get_or_create(book=book, year=day.year, month=day.month)
    word = VoucherWord.objects.get(book=book, name='记')
    entry['allocated_amount'] = amount
    voucher = phase4.mechanism(book, period, word.pk, actor, code, entry['business_reference'], lines, [entry], day)
    if code == 'purchase-return':
        from .valuation import active_lots, policy_for, take
        source = entry['matched']
        policy = policy_for(source.material, day) if source.material_id else None
        if policy and policy.method == 'lot':
            lot = active_lots(book, day).filter(receipt=source).first()
            warehouse = (row.old_ware_house_id or '').strip()
            if not lot or not warehouse or take(lot, day, warehouse, entry['allocated_quantity']) != amount:
                raise ValidationError('退货原批次、仓位或退货成本无法核实。')
            log = voucher.generation_rows.get()
            lot.moves.create(generation=log, day=day, operation=f'purchase-return:{log.pk}', origin=warehouse,
                             quantity=entry['allocated_quantity'], amount=amount, creator=actor,
                             evidence=entry['business_reference'])
    return voucher


def pending_returns(book, request=None, period=None):
    """实退由原始收货单定位，成本凭证与收入冲减分别占用。"""
    from plugins.erp_base.source_context import SourceDocumentContext
    from .source_adapters import source_queryset
    from .inventory_mode import resolve_mode
    model=apps.get_model('erp_warehouse.SourceDyeProdIn')
    from .models import DispatchEvent,StockSource
    unsold = DispatchEvent.objects.filter(period__book=book,active=True,kind='return',
        evidence__has_key='return_source').values_list('evidence__return_source',flat=True)
    unsold_ids = StockSource.objects.filter(pk__in=list(unsold),active=True).values_list('facts__document_id',flat=True)
    origins=SourceDocumentContext.objects.filter(entity=model._meta.label,
        effects__product_dispatch_origin__purpose='delivery_return')
    done=VoucherGenerationLog.objects.filter(voucher__book=book,is_active=True,source_model=model._meta.label,
        rule__code__in=['delivery-return','delivery-dispatch-return'])
    query=source_queryset(model,request).filter(pk__in=origins.values('object_id')).exclude(
        pk__in=done.values('source_pk')).exclude(pk__in=list(unsold_ids))
    if period:
        if not resolve_mode(book,period.starts):
            return query.none()
        query=query.filter(old_sheet_date__date__range=(period.starts,period.ends))
    return query.order_by('-old_sheet_date','-pk')


def return_event(book, row):
    from .models import StockSource,DispatchEvent
    sources = StockSource.objects.filter(period__book=book,active=True,facts__kind='sale_return',
        facts__document_id=row.pk,facts__stage='product').values_list('pk',flat=True)
    events = list(DispatchEvent.objects.filter(period__book=book,active=True,kind__in=['return','sold'],
        evidence__return_source__in=[str(pk) for pk in sources]).select_related('original','source')[:2])
    if len(events)>1:
        raise ValidationError('实退对应多笔签收事件，请核对原分配。')
    return events[0] if events else None


def prepare_sales_return(book, rule, pk, request, day, reserved):
    from .inventory_mode import resolve_mode
    row=pending_returns(book,request).filter(pk=pk).first()
    if not row or not row.old_sheet_date or not resolve_mode(book,row.old_sheet_date):
        raise ValidationError('请选择本账套月核算下尚未冲减的客户实退。')
    values=movement_payload(row)
    event=return_event(book,row)
    if event:
        if event.kind=='return':
            raise ValidationError('未售退回无需冲收入。')
        if not event.original or not event.original.active or event.original.kind!='sign':
            raise ValidationError('请核实原签收事件。')
        sale = VoucherGenerationLog.objects.filter(voucher__book=book,rule__code='delivery',is_active=True,
            voucher_id=event.original.evidence.get('revenue'),source_values__sign_event=event.original_id).first()
        values['return_event']=event.pk
    else:
        sale=original_log(book,'delivery','erp_warehouse.SourceDyeProdOut',[values['line']])
    if not sale:
        raise ValidationError('原交付尚无有效收入，未售退回无需冲收入。')
    if sale.voucher.status!='posted':
        raise ValidationError('请先审核过账原收入凭证，再冲减应收。')
    sale=generation.match_log(book,sale.pk,{'delivery'})
    if event:
        from .inventory_vouchers import validate_monthly
        validate_monthly(sale.voucher)
        if not sale.source_values.get('finance_accounts'):
            raise ValidationError('原签收缺少科目绑定，请核对原签收凭证。')
    if sale.partner!=(row.old_customer_id or '').strip() or sale.source_values.get('material_code')!=row.old_prod_id:
        raise ValidationError('实退客户或品种与原收入不一致。')
    earliest = max(timezone.localdate(row.old_sheet_date), sale.voucher.voucher_date)
    if day is None:
        day = earliest
    if day < earliest:
        raise ValidationError('冲减凭证日期不能早于实退日和原收入凭证日。')
    reference=row.old_sheet_series
    entry=dict(source_pk=pk,source_model=row._meta.label,rule=rule,source_number=reference,
        business_reference=reference,source_values=values,idempotency_key=f'{book.pk}:{rule.code}:{row._meta.label}:{pk}')
    qty,used=reserved.get(sale.pk,(posting.ZERO,posting.ZERO))
    lines,amount=return_lines(book,rule.code,row,values,entry,sale,reserved_qty=qty)
    if generation.open_amount(sale)<amount+used:
        raise ValidationError('原单可冲应收不足，请先核实收款、折让和核销。')
    reserved[sale.pk]=(qty+entry['allocated_quantity'],used+amount)
    entry['allocated_amount']=amount
    return dict(lines=lines,logs=[entry],partner=sale.partner,source_number=reference,source_date=row.old_sheet_date,posting_day=day)


def return_lines(book, code, row, values, entry, target=None, *, reserved_qty=posting.ZERO):
    from .source_adapters import decimal_source

    sales = code == 'delivery-return'
    target = target or original_log(book, 'delivery' if sales else PURCHASE_RETURN_RULES[row.SOURCE_TABLE],
                          'erp_warehouse.SourceDyeProdOut' if sales else row._meta.label, [values['line']])
    if target is None:
        raise ValidationError('原单未生成可关联的收入或采购暂估。')
    prior = target.allocations.filter(rule__code=code)
    taken = generation.active_amount(prior, 'allocated_quantity')+reserved_qty
    if sales:
        from .trade_invoices import tax_and_net

        if target.allocated_quantity <= 0:
            raise ValidationError('原交付凭证缺可核销的计费数量。')
        unit = target.source_values.get('invoice_unit', 'kg')
        field = {'kg': 'weight', '吨': 'weight', '米': 'length', '条': 'rolls'}.get(unit)
        qty = decimal_source(values.get(field)) if field else None
        basis=target.source_values.get('billing_basis')
        if unit in ('kg','吨'):
            if basis=='gross':
                qty=decimal_source(values.get('stock_weight'))
            elif basis=='net' and values.get('weight_basis')!='net':
                raise ValidationError('原交付按净重结算，请补实退净重。')
        if qty and unit == '吨':
            qty /= 1000
        from .trade_invoices import measures

        allocations = FinanceInvoiceAllocation.objects.filter(source=target, invoice__status='confirmed')
        if allocations.filter(original__isnull=False).exists():
            raise ValidationError('已有销售红票，请按对应的原分配核实本次退货，防止重复冲收入。')
        invoiced = measures(allocations)['quantity']
        if not qty or qty <= 0 or taken + invoiced + qty > target.allocated_quantity:
            raise ValidationError('退货数量缺依据或涉及已开票部分，须关联红票办理。')
        net, tax = tax_and_net(target)
        income, tax_change = (
            generation.cents(value * (taken + qty) / target.allocated_quantity)
            - generation.cents(value * taken / target.allocated_quantity) for value in (net, tax)
        )
        amount = income + tax_change
        accounts = target.source_values['finance_accounts']
        aux = target.source_values['finance_aux']
        lines = [
            {'account': accounts['debit'], 'credit': amount, 'aux_items': aux['debit'], 'original_binding': True},
            {'account': accounts['income'], 'debit': income, 'aux_items': aux['income'], 'original_binding': True},
        ]
        if tax_change:
            lines.append({'account': accounts['tax'], 'debit': tax_change, 'original_binding': True})
        values['finance_accounts'] = {'debit': accounts['debit']}
    else:
        from .stock_measure import movement_quantity, quantity_in, unit, unit_price

        measure = target.source_values.get('finance_measure')
        target_unit = measure['account_unit'] if measure else target.source_values['invoice_unit']
        original_unit = values['unit']
        weight, length = decimal_source(values['weight']), decimal_source(values['length'])
        width_based = target.rule.code == 'fabric-in' and original_unit == '米'
        original_qty = abs((length if width_based else weight) or posting.ZERO)
        dual = weight if width_based else length
        dual = abs(dual) if dual else None
        if target.rule.code != 'fabric-in' or {original_unit, unit(target_unit)} != {'kg', '米'}:
            dual = None
        if target.rule.code == 'article-in':
            package = values.get('package', {})
            if package and unit(package['unit']) != unit(target_unit):
                raise ValidationError('本次实退包装单位须与原入库确认的基本单位一致。')
            qty = movement_quantity(original_qty, original_unit, target_unit, basis=measure,
                                    measured=decimal_source(package.get('quantity')), reference=package.get('reference'))
        else:
            qty = quantity_in(original_qty, original_unit, target_unit, dual)
        amount = abs(decimal_source(values['amount']) or posting.ZERO)
        allocations = generation.estimate_allocations(target)
        invoiced = generation.active_amount(allocations.exclude(rule__code=code), 'allocated_quantity')
        cleared = generation.active_amount(allocations, 'estimate_cleared')
        from .partners import resolve_partner
        partner = resolve_partner(book, 'supplier', row.old_supplier_id, original=target.partner_item_id)
        if (target.partner_item_id != partner.pk or qty <= 0 or amount <= 0
                or taken + invoiced + qty > target.allocated_quantity or cleared + amount > target.allocated_amount):
            raise ValidationError('采购退货须有原暂估、实退数量、原成本及未开票余额。')
        accounts = target.source_values['finance_accounts']
        aux = target.source_values['finance_aux']
        lines = [
            {'account': accounts['debit'], 'credit': amount, 'quantity': qty, 'unit_price': unit_price(amount, qty),
             'aux_items': aux['debit'], 'original_binding': True},
            {'account': accounts['credit'], 'debit': amount, 'aux_items': aux['credit'], 'original_binding': True},
        ]
        entry['estimate_cleared'] = amount
        values['finance_accounts'] = {'debit': accounts['debit'], 'credit': accounts['credit']}
    entry.update(matched=target, partner=target.partner, partner_item=target.partner_item, allocated_quantity=qty)
    return lines, amount
