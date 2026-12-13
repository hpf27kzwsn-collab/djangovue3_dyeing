from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from . import configuration as config, stock_measure
from .integration_models import VoucherGenerationLog, VoucherRule
from .inventory_mode import day_of, resolve_mode
from .partners import resolve_partner
from .material_items import RULE_ARCHIVES, match_material
from .models import Account, AccountingPeriod, AuxCategory, AuxItem, CashBankJournal, FinanceInvoice, FinanceInvoiceAllocation, Voucher
from .posting import (CENT, ZERO, audit_state, balanced, check_date, lock_book, lock_period, locked_voucher,
                      log, save_draft, validated_lines)
from .source_adapters import SOURCES, get_fact, source_queryset
from .voucher_rules import PAYABLES, PURCHASE_ESTIMATES, QUALITY, QUALITY_AR, RECEIPTS, STOCK_RECEIPTS


def cents(number):
    return number.quantize(CENT, rounding=ROUND_HALF_UP)


def active_amount(rows, field):
    return rows.filter(is_active=True).aggregate(total=Sum(field))['total'] or ZERO


def purchase_allocations(source_ids):
    return VoucherGenerationLog.objects.filter(voucher__voided_at__isnull=True).filter(
        Q(matched_id__in=source_ids, rule__code__in=('invoice', 'purchase-return'))
        | Q(matched__matched_id__in=source_ids, rule__code='purchase-invoice-red'),
    )


def estimate_allocations(source):
    return purchase_allocations([source.pk])


def variance_line(book, settings, source, supplier, account_id, amount):
    origin = config.original_line(source, 'debit', amount)
    if account_id is None or account_id == origin['account']:
        return origin
    account = Account.objects.filter(pk=account_id, book=book, enabled=True, children__isnull=True).first()
    if account is None:
        raise ValidationError('请选择有效的价差明细科目。')
    dimensions = config.dimensions(settings, account)
    categories = AuxCategory.objects.filter(book=book)
    if dimensions is None:
        required = dict(categories.filter(pk__in=account.aux_category_ids).values_list('code', 'name'))
        applicable = required.keys()
    else:
        applicable = dimensions.keys()
        required = dict(categories.filter(code__in=[code for code, mode in dimensions.items() if mode == 'required'])
                        .values_list('code', 'name'))
    candidates = {item.category.code: item.pk for item in AuxItem.objects.filter(
        pk__in=origin['aux_items'], enabled=True,
    ).select_related('category')}
    if source.material_id and source.material.enabled:
        candidates['material'] = source.material_id
    candidates['supplier'] = supplier.pk
    missing = [name for code, name in required.items() if code not in candidates]
    if missing:
        raise ValidationError(f'价差科目缺少原业务已确认的核算项目：{"、".join(missing)}。')
    return {'account': account.pk, 'debit': amount,
            'aux_items': [item for code, item in candidates.items() if code in applicable]}


def match_log(book, pk, kinds, *, draft=False, linked=False):
    states = Voucher.Status.values if draft else [Voucher.Status.POSTED]
    item = VoucherGenerationLog.objects.select_related('voucher', 'rule').filter(
        pk=pk, voucher__book=book, is_active=True, voucher__status__in=states,
        voucher__voided_at__isnull=True, rule__code__in=kinds,
        **({} if linked else {'matched__isnull': True}),
    ).first()
    if item is None or item.voucher.corrections.filter(
        correction=Voucher.Correction.RED, status=Voucher.Status.POSTED, voided_at__isnull=True,
    ).exists():
        raise ValidationError('匹配记录须是本账套的有效来源。' if draft else '匹配记录须是本账套有效的已过账来源。')
    return item


def identity(book, code, request, fact):
    if code in RECEIPTS:
        return f'{book.pk}:receipt:{request["reference"].casefold()}'
    if code in ('invoice', 'advance-apply'):
        return f'{book.pk}:{code}:{request["reference"].casefold()}:{request["match"]}'
    if code in QUALITY:
        return f'{book.pk}:quality:{request["reference"].casefold()}'
    return f'{book.pk}:{code}:{fact["source_pk"]}:{fact["source_line_pk"] or 0}'


def fields_for_log(fact):
    return {k: fact[k] for k in ('source_model', 'source_pk', 'source_line_pk', 'source_number', 'source_values')
            if k in fact}


def auxiliary(book, code, request, partner, day=None):
    family = 'supplier' if code in PURCHASE_ESTIMATES | {'invoice', 'outwork', 'semi-outwork'} else 'customer'
    item = AuxItem.objects.filter(
        pk=request['partner_item'], enabled=True, category__book=book, category__code=family,
    ).first()
    if item is None or (partner and resolve_partner(book, family, partner, day=day).pk != item.pk):
        raise ValidationError('客户或供应商核算项目须与来源或匹配记录的往来编码一致。')
    return item


def check_allocation(target, partner_id, amount, reserved=ZERO):
    if not partner_id or target.partner_item_id != partner_id:
        raise ValidationError('核销对象与往来单位不匹配，请重新选择。')
    available = open_amount(target) - reserved
    if amount > available:
        label = target.source_number or target.business_reference or target.rule.name
        raise ValidationError(f'单据 {label} 当前可用余额 {available:.2f}，请重新核对本次核销金额。')


def matched_receivable(book, pk, partner, amount, reserved):
    target = match_log(book, pk, {'delivery'})
    check_allocation(target, partner.pk, amount, reserved.get(pk, ZERO))
    reserved[pk] += amount
    return target


BALANCE_RULES = {
    'delivery': ({'sales-invoice', 'receipt-refund'}, RECEIPTS | QUALITY_AR | {'advance-apply', 'delivery-return'}),
    'payable': ({'payment-refund'}, {'bank-payment', 'cash-payment', 'prepay-apply', 'purchase-invoice-red'}),
    'advance': (set(), {'receipt-refund', 'payment-refund'}),
}


def open_amounts(sources, *, posted=False):
    """一个候选页共用两次汇总，提交时仍在账套锁内重新核实。"""
    by_id = {row.pk: row for row in sources}
    amounts = {}
    advances = []
    for pk, row in by_id.items():
        if row.rule.code in PAYABLES or row.rule.code == 'delivery':
            amounts[pk] = row.allocated_amount
        else:
            amounts[pk] = row.advance_amount
            advances.append(pk)
    entries = VoucherGenerationLog.objects.filter(is_active=True, voucher__voided_at__isnull=True)
    if posted:
        entries = entries.filter(voucher__status=Voucher.Status.POSTED)
    allocation = entries.filter(matched_id__in=by_id).order_by().values_list(
        'matched_id', 'rule__code').annotate(total=Sum('allocated_amount'))
    for pk, code, value in allocation:
        family = by_id[pk].rule.code
        add, subtract = BALANCE_RULES['payable' if family in PAYABLES else 'delivery' if family == 'delivery' else 'advance']
        if code in add:
            amounts[pk] += value
        elif code in subtract:
            amounts[pk] -= value
    for pk, value in entries.filter(advance_id__in=advances).order_by().values_list('advance_id').annotate(
            total=Sum('allocated_amount')):
        amounts[pk] -= value
    return amounts


def open_amount(source, *, posted=False):
    return open_amounts([source], posted=posted)[source.pk]


def posting_lines(rule, values, aux, quantity, *, book, settings, fact, material=None, match=None, trade=None,
                  beneficiaries=None):
    lines = []
    for definition in rule.lines.select_related('account'):
        amount = values.get(definition.component, ZERO)
        if amount:
            side = 'debit' if definition.side == 'D' else 'credit'
            if rule.code == 'invoice' and definition.component == 'estimate':
                original = config.original_line(match, 'credit', amount)
                lines.append({'account': original['account'], 'debit': amount, 'aux_items': original['aux_items'], 'original_binding': True})
                continue
            if rule.code in QUALITY_AR | {'advance-apply'} and side == 'credit' and definition.with_auxiliary:
                original = config.original_line(match, 'debit', amount)
                lines.append({'account': original['account'], 'credit': amount, 'aux_items': original['aux_items'], 'original_binding': True})
                continue
            if rule.code in {'allowance', 'deduction'} and side == 'debit' and definition.component == 'net':
                original = match.source_values.get('finance_accounts', {}).get('income')
                if original:
                    lines.append({'account': original, 'debit': amount, 'original_binding': True, 'aux_items':
                                  match.source_values.get('finance_aux', {}).get('income', [])})
                    continue
            configured = settings.get('rules', {})
            selected = configured.get(f'{definition.pk}.{trade}', configured.get(str(definition.pk), {}))
            account = selected.get('account', definition.account_id)
            settlement = fact.get('source_values', {}).get('settlement', {})
            if rule.code == 'delivery' and trade == 'own-sale' and definition.component == 'net' and not selected.get('account'):
                income = Account.objects.filter(book=book, code='600102', enabled=True, children__isnull=True).first()
                if not income:
                    raise ValidationError('请先核实自产销售收入明细科目。')
                account = income.pk
            if rule.code == 'delivery' and definition.component == 'tax' and settlement.get('tax_at_delivery') is False:
                account = Account.objects.get(book=book, code='222106').pk
            if rule.code == 'invoice' and definition.component == 'tax':
                if values.get('tax_treatment') == 'cost':
                    continue
                if values.get('tax_treatment') == 'pending':
                    account = Account.objects.get(book=book, code='222105').pk
            stock = rule.code in STOCK_RECEIPTS and side == 'debit'
            if stock:
                inventory_account = config.stock_account(book, settings, rule.code, material)
                account = inventory_account.pk
            if 'aux' in selected:
                ids = config.sources_for_line(book, selected['aux'],
                    {'partner': aux, 'material': material,
                     'department': (beneficiaries or {}).get('department'),
                     'confirmed-project': (beneficiaries or {}).get('project')}, fact, rule.code)
            else:
                ids = [aux.pk] if definition.with_auxiliary else []
                if stock and material:
                    if config.dimensions(settings, inventory_account) is None:
                        ids = [material.pk]
                        if aux.category_id in inventory_account.aux_category_ids:
                            ids.append(aux.pk)
                    else:
                        ids = config.applicable_items(settings, inventory_account, {'material': material, 'supplier': aux})
                if rule.code == 'repair-service' and side == 'debit':
                    expense = Account.objects.get(book=book, pk=account)
                    ids.extend(config.applicable_items(settings, expense, beneficiaries or {}))
            lines.append({
                'account': account,
                'component': definition.component,
                side: amount,
                'aux_items': ids,
                'quantity': quantity if definition.with_quantity else ZERO,
            })
    return lines


DATED_RULES = {'delivery', 'outwork', 'semi-outwork', 'delivery-return'} | QUALITY


def prepare(book, rule, item, request, reserved_amounts, reserved_quantities, reserved_advances, settings=None,
            *, draft_sources=False, voucher_date=None, acceptance_only=False, source_dates=False, history_reference=False):
    settings = settings or {}
    code = rule.code
    if code == 'repair-service':
        source_queryset(apps.get_model(SOURCES[code].detail), request).select_for_update().filter(
            pk=item['source_id'],
        ).first()
    fact = get_fact(code, item['source_id'], request, book=book, billing_basis=item.get('billing_basis')) if code in SOURCES else {}
    if code in STOCK_RECEIPTS and not history_reference and resolve_mode(book, fact['date']):
        raise ValidationError('该收货所属期间已启用月核算，请在库存核算办理。')
    if code in DATED_RULES:
        evidence = fact['source_values'].get('settlement', {})
        confirmed = day_of(evidence.get('confirmed_at') or fact['date'])
        if source_dates:
            if not confirmed:
                raise ValidationError('缺少来源日期，请核实并填写凭证日期。')
            voucher_date = confirmed
            settings = config.effective(book, voucher_date)
        elif confirmed and voucher_date < confirmed:
            raise ValidationError('凭证日期不能早于业务确认日。')
    if code == 'invoice':
        match = match_log(book, item['match'], PURCHASE_ESTIMATES, draft=draft_sources)
    elif code in QUALITY_AR or code == 'advance-apply':
        match = match_log(book, item['match'], {'delivery'})
    else:
        match = None
    partner = fact.get('partner')
    aux = auxiliary(book, code, item, partner, voucher_date)
    if match and match.partner_item_id != aux.pk:
        raise ValidationError('来源与匹配记录的往来单位不同。')
    if code in QUALITY and VoucherGenerationLog.objects.filter(
        source_model=fact['source_model'], source_pk=fact['source_pk'], is_active=True, voucher__book=book,
    ).exists():
        raise ValidationError('该质量单已有有效财务凭证。')
    if code in RECEIPTS and CashBankJournal.objects.filter(
            cash_account__book=book, document_no__iexact=item['reference'], debit__gt=0).exists():
        raise ValidationError('该收款单号已有日记账，请从原流水制证或查看已关联凭证。')
    if code == 'invoice' and not draft_sources and FinanceInvoice.objects.filter(
            book=book, direction='purchase', partner=aux, number__iexact=item['reference']).exclude(status='voided').exists():
        raise ValidationError('该采购发票已登记，请从原发票匹配。')
    key = identity(book, code, item, fact)
    receipt_quantity = fact.get('quantity') or ZERO
    if code == 'delivery' and fact.get('date'):
        from .dispatch import policy
        if policy(book, timezone.localdate(fact['date'])) and item.get('trade') != 'processing':
            raise ValidationError('请按发出商品记录分次确认签收收入及成本。')
    net = item.get('net', cents(fact['amount']) if fact.get('amount') is not None else ZERO)
    tax = item['tax']
    source_values = fact.get('source_values', {})
    if source_values.get('fabric_purchase') and net != fact['amount']:
        raise ValidationError('历史坯料入库按已核实的原入库金额制证。')
    if settlement := source_values.get('settlement'):
        if (net != Decimal(settlement['net']) or tax != Decimal(settlement['tax'])
                or (code == 'delivery' and item.get('trade') != settlement['trade'])):
            raise ValidationError('制证金额、税额及业务类型须与已确认的结算一致。')
    if code in PURCHASE_ESTIMATES and tax:
        raise ValidationError('暂估使用确认的不含税金额，到票时再记进项税。')
    if code in RECEIPTS | {'advance-apply', 'claim', 'claim-payment'} and tax:
        raise ValidationError('当前处理不录税额。')
    if net <= 0:
        raise ValidationError('请确认大于零的入账金额。')

    values = {'net': net, 'tax': tax, 'gross': net + tax}
    if 'tax_treatment' in item:
        values['tax_treatment'] = item['tax_treatment']
    main = {
        **fields_for_log(fact), 'rule': rule, 'business_reference': item['reference'],
        'idempotency_key': key, 'partner': aux.code, 'partner_item': aux, 'allocated_amount': net + tax,
    }
    logs = [main]
    applications = []
    if code == 'invoice':
        quantity = item['quantity']
        invoiced = estimate_allocations(match)
        from .phase4 import incomplete_estimates
        if incomplete_estimates(match.allocations.all()).exists():
            raise ValidationError('请先过账该入库行的红冲和重估凭证。')
        already = active_amount(invoiced, 'allocated_quantity')
        previous_estimate = active_amount(invoiced, 'estimate_cleared')
        in_batch, reserved_estimate = reserved_quantities.get(match.pk, (ZERO, ZERO))
        if already + in_batch + quantity > match.allocated_quantity:
            raise ValidationError('到票数量超过该入库行剩余暂估数量。')
        estimate = cents(match.allocated_amount * (already + in_batch + quantity) / match.allocated_quantity)
        estimate -= previous_estimate + reserved_estimate
        reserved_quantities[match.pk] = (in_batch + quantity, reserved_estimate + estimate)
        values['estimate'] = estimate
        main.update(matched=match, allocated_quantity=quantity, estimate_cleared=estimate)
        main['advance'] = match.allocations.filter(
            is_active=True, rule__code='estimate-renew', voucher__status='posted',
        ).order_by('-voucher__voucher_date', '-pk').first()
    elif code in RECEIPTS:
        applied = ZERO
        for allocation in item['allocations']:
            amount = allocation['amount']
            target = matched_receivable(book, allocation['match'], aux, amount, reserved_amounts)
            original = config.original_line(target, 'debit', amount)
            applications.append({'account': original['account'], 'credit': amount, 'aux_items': original['aux_items'], 'original_binding': True})
            logs.append({
                'rule': rule, 'business_reference': item['reference'], 'partner': aux.code, 'partner_item': aux,
                'idempotency_key': f'{key}:apply:{target.pk}', 'matched': target, 'allocated_amount': amount,
                'source_values': {'finance_accounts': {'debit': original['account']}},
            })
            applied += amount
        if applied > net:
            raise ValidationError('核销合计不能超过实际收款。')
        values.update(applied=applied, advance=net - applied)
        main['advance_amount'] = net - applied
    elif code == 'advance-apply':
        advance = match_log(book, item['advance'], RECEIPTS)
        check_allocation(advance, aux.pk, net, reserved_advances[advance.pk])
        reserved_advances[advance.pk] += net
        matched_receivable(book, match.pk, aux, net, reserved_amounts)
        main.update(matched=match, advance=advance)
        values['applied'] = net
    elif code in QUALITY_AR:
        matched_receivable(book, match.pk, aux, net + tax, reserved_amounts)
        main['matched'] = match

    material = None
    if code in STOCK_RECEIPTS:
        material = match_material(book, RULE_ARCHIVES[code], fact['source_values']['material_code'],
                                  item.get('material_item'))
        account = config.stock_account(book, settings, code, material)
        if item.get('unit') and stock_measure.unit(item['unit']) != stock_measure.unit(account.unit):
            raise ValidationError('确认单位须与所选库存科目的基本单位一致。')
        receipt_quantity, measure = stock_measure.receipt_measure(code, fact, account.unit)
        main.update(material=material, allocated_quantity=receipt_quantity)
    beneficiaries = {}
    if code == 'repair-service':
        if not item.get('quantity') or not item.get('unit') or not (
            item.get('department') or item.get('project')
        ):
            raise ValidationError('请填写外修实际验收数量、单位和受益部门或工卡。')
        from .phase4 import item_for

        if fact['date'] and voucher_date < timezone.localdate(fact['date']):
            raise ValidationError('实际验收日期不得早于采购单日期。')
        beneficiaries = {category: item_for(book, item[category], category)
                         for category in ('department', 'project') if item.get(category)}
        main['allocated_quantity'] = item['quantity']
        main['source_values']['finance_measure'] = {'account_unit': item['unit']}
        accepted = {
            'date': voucher_date.isoformat(), 'quantity': str(item['quantity']), 'unit': item['unit'],
            'net': str(net), 'reference': item['reference'], 'supplier': aux.pk,
            **{key: choice.pk for key, choice in beneficiaries.items()},
        }
        recorded = main['source_values'].get('repair_acceptance')
        if recorded and recorded != accepted and not acceptance_only:
            raise ValidationError('验收信息已有记录，变更后请先保存验收再生成凭证。')
        main['source_values']['repair_acceptance'] = accepted
    origin = (main.get('advance') or match) if code == 'invoice' else match
    lines = posting_lines(rule, values, aux, receipt_quantity, book=book, settings=settings,
                          fact=fact, material=material, match=origin, trade=item.get('trade'), beneficiaries=beneficiaries)
    if code in RECEIPTS and len(logs) > 1:
        lines = [line for line in lines if line.get('component') != 'applied']
        lines.extend(applications)
    if code in RECEIPTS and main['advance_amount']:
        from . import prepayments
        liability = next(line for line in lines if line.get('component') == 'advance')
        prepayments.receive(book, settings, lines, liability, main)
    elif code == 'advance-apply':
        from . import prepayments
        liability = next(line for line in lines if 'debit' in line)
        prepayments.apply(advance, lines, liability, main, reserved_advances)
    if code in PURCHASE_ESTIMATES:
        if code in STOCK_RECEIPTS:
            main['source_values'].update(finance_measure=measure, invoice_unit=account.unit)
            for line in (row for row in lines if row.get('quantity')):
                line['unit_price'] = stock_measure.unit_price(line['debit'], receipt_quantity)
        else:
            main['source_values']['invoice_unit'] = item['unit']
        main['source_values']['finance_accounts'] = {side: line['account'] for side in ('debit', 'credit')
                                                      for line in lines if side in line}
        main['source_values']['finance_aux'] = {side: line['aux_items'] for side in ('debit', 'credit')
                                                for line in lines if side in line}
    elif code == 'delivery':
        income = next(line for line in lines if line.get('component') == 'net')
        if not receipt_quantity and source_values.get('invoice_unit'):
            raise ValidationError('请确认交付计费依据与对应实发数量。')
        main['allocated_quantity'] = receipt_quantity
        main['source_values']['finance_price'] = {'net': str(net), 'tax': str(tax)}
        main['source_values']['finance_accounts'] = {
            'debit': next(line['account'] for line in lines if 'debit' in line),
            'income': income['account'],
        }
        if tax_line := next((line for line in lines if line.get('component') == 'tax'), None):
            main['source_values']['finance_accounts']['tax'] = tax_line['account']
        main['source_values']['finance_aux'] = {
            'income': income['aux_items'], 'debit': next(line['aux_items'] for line in lines if 'debit' in line),
        }
        if item.get('trade'):
            main['source_values']['finance_trade'] = item['trade']
    elif code == 'invoice':
        payable = next(line for line in lines if 'credit' in line)
        main['source_values'] = {
            'finance_accounts': {'debit': lines[0]['account'], 'credit': payable['account']},
            'finance_aux': {'credit': payable['aux_items']},
            'tax_account': next((line['account'] for line in lines if line.get('component') == 'tax'), None),
            'tax_treatment': values.get('tax_treatment') or 'deductible',
        }
    elif code in QUALITY_AR | {'advance-apply'}:
        main.setdefault('source_values', {})['finance_accounts'] = {
            'debit': next(line['account'] for line in lines if 'credit' in line),
        }
    elif code in ('outwork', 'semi-outwork'):
        main['source_values']['finance_accounts'] = {'credit': next(line['account'] for line in lines if 'credit' in line)}
    adjustment_base = net + tax if values.get('tax_treatment') == 'cost' else net
    if code == 'invoice' and (difference := adjustment_base - values['estimate']):
        from .variance import split
        allocation = split(book, settings, match, aux, item.get('variance_account'), difference, voucher_date)
        if allocation:
            changes, main['source_values']['split'] = allocation
            lines.extend(changes)
        else:
            variance = variance_line(book, settings, match, aux, item.get('variance_account'), difference)
            lines.append(variance)
            main['source_values']['variance'] = {key: variance[key] for key in ('account', 'aux_items')}
    return {
        'lines': lines, 'logs': logs, 'partner': aux.code,
        'source_number': fact.get('source_number') or item['reference'],
        'source_date': fact.get('date'), 'posting_day': voucher_date,
    }


@transaction.atomic
def generate(book_id, actor, data, request, *, history_reference=False, preview=False, draft_sources=False):
    book = lock_book(book_id)
    source_dates = data.get('source_dates', False)
    if not history_reference and data['rule'] in STOCK_RECEIPTS and resolve_mode(book, data['voucher_date']):
        raise ValidationError('本期采购入库请通过月末计价工作台办理。')
    rule = VoucherRule.objects.filter(book=book, enabled=True, code=data['rule']).first()
    if rule is None:
        raise ValidationError('所选生成规则未启用。')
    groups = defaultdict(list)
    keys = set()
    quality_sources = set()
    reserved_amounts = defaultdict(lambda: ZERO)
    reserved_quantities = {}
    reserved_advances = defaultdict(lambda: ZERO)
    settings = config.effective(book, data['voucher_date'])
    returns={}
    for item in data['items']:
        if rule.code=='delivery-return':
            from .trade_movements import prepare_sales_return
            entry=prepare_sales_return(book,rule,item['source_id'],request,None if source_dates else data['voucher_date'],returns)
        else:
            entry = prepare(book, rule, item, request, reserved_amounts, reserved_quantities, reserved_advances, settings,
                        draft_sources=draft_sources, voucher_date=data['voucher_date'],
                        acceptance_only=data.get('acceptance_only', False), source_dates=source_dates,
                        history_reference=history_reference)
        if rule.code in QUALITY:
            source_id = entry['logs'][0]['source_pk']
            if source_id in quality_sources:
                raise ValidationError('同一质量单不能在本次请求中重复入账。')
            quality_sources.add(source_id)
        entry_keys = {row['idempotency_key'] for row in entry['logs']}
        if len(entry_keys) != len(entry['logs']) or entry_keys & keys:
            raise ValidationError('同一来源或匹配记录在本次请求中重复。')
        keys.update(entry_keys)
        day = entry['posting_day']
        if rule.code in ('repair-service', 'outwork', 'semi-outwork'):
            identity_key = (entry['logs'][0]['source_pk'], entry['logs'][0].get('source_line_pk'))
        elif data['group_by'] == 'per_doc':
            identity_key = entry['logs'][0].get('source_pk') or item['reference'].casefold()
        elif data['group_by'] == 'by_partner':
            identity_key = entry['partner']
        else:
            identity_key = day if source_dates else day_of(entry['source_date']) or day
        groups[day, item.get('trade'), identity_key].append(entry)
    if VoucherGenerationLog.objects.filter(idempotency_key__in=keys, is_active=True).exists():
        raise ValidationError('该业务已有有效凭证，不能重复生成。')

    if rule.code == 'repair-service' and not preview:
        from plugins.erp_base.source_continuation import save_effect

        period = lock_period(book, data['period'])
        check_date(period, data['voucher_date'])
        model = apps.get_model(SOURCES[rule.code].detail)
        for entries in groups.values():
            row = entries[0]['logs'][0]
            receipt = row['source_values']['repair_acceptance']
            save_effect(model.objects.get(pk=row['source_line_pk']), 'repair_acceptance', receipt, actor, receipt['reference'])
        if data.get('acceptance_only'):
            return []

    vouchers = []
    for (day, _, _key), entries in groups.items():
        lines = [line for entry in entries for line in entry['lines']]
        if len(lines) > 200:
            raise ValidationError('汇总后的分录超过 200 行，请减少同组来源。')
        references = '、'.join(dict.fromkeys(entry['source_number'] for entry in entries))
        if preview:
            period = AccountingPeriod.objects.get(book=book, pk=data['period'])
            check_date(period, day)
            header = Voucher(book=book, period=period, voucher_date=day)
            checked, items = validated_lines(header, lines)
            if sum(line.debit - line.credit for line in checked):
                raise ValidationError('预览分录借贷不平。')
            accounts = Account.objects.in_bulk(line.account_id for line in checked)
            vouchers.append({'source': references, 'voucher_date': day.isoformat(), 'lines': [
                {'account': accounts[line.account_id].code + ' ' + accounts[line.account_id].name,
                 'debit': format(line.debit, '.2f'), 'credit': format(line.credit, '.2f'),
                 'quantity': format(line.quantity.normalize(), 'f') if line.quantity else '',
                 'unit': line.unit,
                 'unit_price': format(line.unit_price.normalize(), 'f') if line.unit_price is not None else '',
                 'auxiliary': ' / '.join(item.code + ' ' + item.name for item in aux)}
                for line, aux in zip(checked, items)
            ]})
            continue
        voucher = save_draft(book.pk, actor, {
            **data, 'voucher_date': day, 'summary': f'{rule.name} {references}'[:255], 'attachment_count': 0, 'lines': lines,
        }, history_reference=history_reference)
        balanced(voucher)
        voucher.is_readonly_source = True
        voucher.save(update_fields=['is_readonly_source', 'update_datetime'])
        created = VoucherGenerationLog.objects.bulk_create([
            VoucherGenerationLog(voucher=voucher, creator=actor, **row)
            for entry in entries for row in entry['logs']
        ])
        if rule.code == 'invoice':
            from .variance import record
            record(created)
        log(voucher, 'generate', actor, {})
        vouchers.append(voucher)
    return vouchers


def same_snapshot(saved, current, field=''):
    """Precision changes may add trailing zeros. Identifiers always compare verbatim."""
    if saved == current:
        return True
    if isinstance(saved, dict) and isinstance(current, dict):
        return saved.keys() == current.keys() and all(
            same_snapshot(value, current[key], key) for key, value in saved.items())
    if isinstance(saved, list) and isinstance(current, list):
        if len(saved) != len(current):
            return False
        if field == 'moves':
            return all(isinstance(a, list) and isinstance(b, list) and a[:1] == b[:1]
                       and same_snapshot(a[1:], b[1:], 'quantity') for a, b in zip(saved, current))
        return all(same_snapshot(a, b, field) for a, b in zip(saved, current))
    if field in {'quantity', 'amount', 'price', 'length', 'old_price', 'old_length_qty',
                 'old_net_kg', 'old_netkg', 'old_loss_money', 'old_deduction_money'}:
        if isinstance(saved, str) and isinstance(current, str):
            try:
                return Decimal(saved).is_finite() and Decimal(saved) == Decimal(current)
            except ArithmeticError:
                return False
    return False


def check_source(row, current):
    computed = {'dispatch_event', 'pricing_policy', 'finance_accounts', 'finance_aux', 'finance_trade',
                'finance_price', 'finance_measure'}
    if row.source_values.get('dispatch_event'):
        computed.update({'invoice_unit', 'quantity', 'cost_weight'})
    if row.rule.code in PURCHASE_ESTIMATES and 'finance_measure' in row.source_values:
        computed.add('invoice_unit')
    saved = {key: value for key, value in row.source_values.items() if key not in computed}
    values = {key: current['source_values'].get(key) for key in saved}
    if row.source_pk != current['source_pk'] or not same_snapshot(saved, values):
        raise ValidationError('来源单据取数已变化，请撤销生成并复核。')


def replay_issues(logs, size=2500):
    """Check posted legacy stuff issues in bounded batches, with the same facts as posting."""
    from itertools import islice
    from .source_adapters import issue_source_fact, issue_stock, source_rows

    rows = source_rows('stuff-cost', None).filter(pk__in=logs.order_by().values('source_line_pk')).order_by('pk')
    sources = rows.iterator(chunk_size=size)
    stream = logs.select_related('rule').order_by('source_line_pk', 'pk').iterator(chunk_size=size)
    current = next(sources, None)
    while batch := list(islice(stream, size)):
        details = {}
        while current is not None and current.pk <= batch[-1].source_line_pk:
            details[current.pk] = current
            current = next(sources, None)
        stock = issue_stock('stuff-cost', list(details.values()))
        for row in batch:
            item = details.get(row.source_line_pk)
            try:
                if item is None:
                    raise ValidationError('找不到已生效的领用来源。')
                fact = issue_source_fact('stuff-cost', item, stock[item.pk])
                check_source(row, fact)
                measure = row.source_values.get('finance_measure') or {}
                quantity = Decimal(measure.get('basic_quantity', fact['quantity']))
                if (Decimal(measure.get('raw_quantity', fact['quantity'])) != fact['quantity']
                        or (row.allocated_quantity, row.allocated_amount) != (quantity, fact['amount'])):
                    raise ValidationError('原领用制证量额和库存流水不符。')
            except ValidationError as exc:
                yield row, ' '.join(exc.messages)
            else:
                yield row, ''


def validate_generated(voucher, *, checked_issues=False):
    from .phase4 import salary_fact, validate_cost
    from .source_adapters import issue_fact

    validate_cost(voucher)
    if voucher.valuation_run_id and voucher.valuation_run.confirmed:
        from .valuation import verify_run
        verify_run(voucher.valuation_run)
        return
    rows = voucher.generation_rows.filter(is_active=True)
    if checked_issues:
        rows = rows.exclude(legacy_issue_filter())
    for row in rows.select_related(
        'rule', 'matched__voucher', 'advance__voucher',
    ):
        if row.inventory_line_id or row.source_values.get('sign_event'):
            from .inventory_vouchers import validate_monthly
            validate_monthly(voucher)
            return
        if voucher.is_opening and 'opening_line' in row.source_values:
            continue
        if row.rule.code == 'year-profit':
            from .period_end import pnl_rows, year_profit_balances

            transferred = {(account, auxiliary): net for account, auxiliary, net in voucher.lines.filter(
                account__code__startswith='4103',
            ).values_list('account_id', 'aux_key', F('debit') - F('credit'))}
            if pnl_rows(voucher.period).exists() or transferred != year_profit_balances(voucher.book, voucher.period):
                raise ValidationError('年末损益或本年利润余额已变化，请作废原结转草稿后重办。')
        elif row.rule.code == 'payroll':
            label, amount, _ = salary_fact(row.source_values['kind'], row.source_pk)
            if label != row.source_model or amount != row.source_values['amount']:
                raise ValidationError('工资来源取数已变化，请撤销生成并复核。')
        elif row.rule.code == 'production-transfer' and row.source_model:
            from .automatic_facts import completion_fact

            head = source_queryset(apps.get_model(row.source_model), None).filter(pk=row.source_pk).first()
            saved = {key: value for key, value in row.source_values.items() if key not in ('finance_accounts', 'finance_aux')}
            details = saved['completion']
            amount = row.allocated_amount if details[0].get('allocated') else None
            if head is None or completion_fact(head, allocated=amount,
                    legacy='original_amount' not in details[0])['source_values'] != saved:
                raise ValidationError('完工入库依据已经变化，请撤销生成并复核。')
        elif row.rule.code == 'delivery-cost' and row.source_values.get('dispatch_event'):
            if row.matched_id != row.source_values['dispatch_event']:
                raise ValidationError('发出商品来源不一致。')
        elif row.rule.code in {'delivery-dispatch', 'delivery-dispatch-return', 'delivery-cost',
                               'delivery-cost-return', 'delivery-return', 'purchase-return'}:
            from .trade_movements import movement_payload

            item = source_queryset(apps.get_model(row.source_model), None).filter(pk=row.source_pk).first()
            original = {key: value for key, value in row.source_values.items() if key not in ('finance_accounts', 'finance_aux')}
            current = movement_payload(item) if item is not None else {}
            if item and original.get('return_event'):
                from .trade_movements import return_event
                event = return_event(voucher.book,item)
                if not event or not event.original_id or row.matched.source_values.get('sign_event')!=event.original_id:
                    raise ValidationError('实退对应的签收事件发生变化，请核实原收入。')
                current['return_event'] = event.pk
            if item is None or {key: current.get(key) for key in original} != original:
                raise ValidationError('原出库或退货依据已经变化，请撤销生成并复核。')
        elif row.source_model and (row.rule.code, row.source_model) != ('oa-payment', 'erp_oa.OaInstance'):
            source_pk = row.source_line_pk or row.source_pk
            if 'issue_stock' in row.source_values:
                current = issue_fact(row.rule.code, source_pk, reprice='pricing_policy' in row.source_values)
            else:
                current = get_fact(row.rule.code, source_pk, book=voucher.book,
                                   billing_basis=row.source_values.get('billing_basis'),
                                   original_repair=row.rule.code == 'repair-service' and
                                   'repair_acceptance' not in row.source_values)
            check_source(row, current)
        for matched in (row.matched, row.advance):
            if matched is not None and (
                not matched.is_active or matched.voucher.status != Voucher.Status.POSTED
                or matched.voucher.corrections.filter(
                    correction=Voucher.Correction.RED, status=Voucher.Status.POSTED, voided_at__isnull=True,
                ).exists()
            ):
                raise ValidationError('匹配的应收、预收或暂估已失效。')


def legacy_issue_filter():
    return (Q(rule__code='stuff-cost', source_model=SOURCES['stuff-cost'].head,
              source_line_pk__isnull=False, advance__isnull=True, matched__isnull=True,
              source_values__has_key='issue_stock') & ~Q(source_values__has_key='pricing_policy'))


def check_dependents(voucher):
    rows = voucher.generation_rows.filter(is_active=True)
    from .models import LotMovement
    if LotMovement.objects.filter(lot__receipt__in=rows, reversal=None, lotmovement=None).filter(
            Q(generation=None) | Q(generation__is_active=True)).exists():
        raise ValidationError('入库批次已有下游流转，请先逆序撤销。')
    for row in rows.filter(lot_moves__isnull=False):
        for move in row.lot_moves.all():
            if move.lot.moves.filter(pk__gt=move.pk).exclude(generation__voucher=voucher).filter(Q(generation=None) | Q(generation__is_active=True)).exists():
                raise ValidationError('请先逆序撤销后续批次流转。')
    if VoucherGenerationLog.objects.filter(is_active=True, matched__in=rows).exclude(voucher=voucher).exists() or (
        VoucherGenerationLog.objects.filter(is_active=True, advance__in=rows).exclude(voucher=voucher).exists()
    ) or FinanceInvoiceAllocation.objects.filter(source__in=rows, invoice__status='confirmed').exists():
        raise ValidationError('该凭证还有有效核销或到票匹配，请先办理关联凭证。')


@transaction.atomic
def withdraw(book_id, voucher_id, actor, reason, *, after_red=False, invoice=None, oa_source=False):
    if not reason.strip():
        raise ValidationError('请填写撤销生成或冲销后重办的原因。')
    book = lock_book(book_id)
    if after_red:
        voucher = Voucher.objects.select_for_update().get(book=book, pk=voucher_id)
        if voucher.status != Voucher.Status.POSTED or not voucher.corrections.filter(
            correction=Voucher.Correction.RED, status=Voucher.Status.POSTED, voided_at__isnull=True,
        ).exists():
            raise ValidationError('须完成全额红字冲销后才能释放生成关联。')
    else:
        voucher, _ = locked_voucher(book, voucher_id)
        if voucher.status != Voucher.Status.DRAFT or voucher.voided_at:
            raise ValidationError('仅有效机制草稿可撤销生成，请先反过账及反审核。')
    if not voucher.is_readonly_source:
        raise ValidationError('当前凭证不是业务生成凭证。')
    if not oa_source and getattr(voucher, 'oa_payment', None):
        raise ValidationError('请在 OA 出纳付款页撤销本次付款。')
    if FinanceInvoiceAllocation.objects.filter(generated__voucher=voucher, invoice__status='confirmed').exclude(
        invoice=invoice,
    ).exists():
        raise ValidationError('请在发票台账撤销对应的发票匹配。')
    check_dependents(voucher)
    if not voucher.generation_rows.filter(is_active=True).update(is_active=False):
        raise ValidationError('没有可撤销的有效生成关联。')
    if voucher.valuation_run_id and not VoucherGenerationLog.objects.filter(
            voucher__valuation_run_id=voucher.valuation_run_id, is_active=True).exists():
        from .models import ValuationRun
        ValuationRun.objects.filter(pk=voucher.valuation_run_id).update(confirmed=False)
    before = audit_state(voucher)
    if not after_red:
        CashBankJournal.objects.filter(voucher_line__voucher=voucher).update(voucher_line=None)
        voucher.voided_at = timezone.now()
        voucher.modifier = actor
        voucher.save(update_fields=['voided_at', 'modifier', 'update_datetime'])
    log(voucher, 'release_red' if after_red else 'withdraw_generation', actor, before, reason.strip())
    return voucher
