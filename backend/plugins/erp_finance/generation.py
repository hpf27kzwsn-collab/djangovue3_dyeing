from collections import defaultdict
from decimal import ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from . import configuration as config
from .integration_models import VoucherGenerationLog, VoucherRule
from .models import Account, AccountingPeriod, AuxItem, Voucher
from .posting import CENT, ZERO, balanced, check_date, locked_voucher, lock_book, log, audit_state, save_draft, validated_lines
from .source_adapters import SOURCES, get_fact
from .voucher_rules import QUALITY, QUALITY_AR, RECEIPTS, STOCK_RECEIPTS


def cents(number):
    return number.quantize(CENT, rounding=ROUND_HALF_UP)


def active_amount(rows, field):
    return rows.filter(is_active=True).aggregate(total=Sum(field))['total'] or ZERO


def match_log(book, pk, kinds):
    item = VoucherGenerationLog.objects.select_related('voucher', 'rule').filter(
        pk=pk, voucher__book=book, is_active=True, voucher__status=Voucher.Status.POSTED,
        rule__code__in=kinds, matched__isnull=True,
    ).first()
    if item is None or item.voucher.corrections.filter(
        correction=Voucher.Correction.RED, status=Voucher.Status.POSTED, voided_at__isnull=True,
    ).exists():
        raise ValidationError('匹配记录须是本账套有效的已过账来源。')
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


def auxiliary(book, code, request, partner):
    family = 'supplier' if code in STOCK_RECEIPTS or code in ('invoice', 'outwork', 'semi-outwork') else 'customer'
    item = AuxItem.objects.filter(
        pk=request['partner_item'], enabled=True, category__book=book, category__code=family,
    ).first()
    if item is None or (partner and item.code.strip() != partner.strip()):
        raise ValidationError('客户或供应商核算项目须与来源或匹配记录的往来编码一致。')
    return item


def matched_receivable(book, pk, partner, amount, reserved):
    target = match_log(book, pk, {'delivery'})
    used = active_amount(target.allocations, 'allocated_amount') + reserved.get(pk, ZERO)
    if target.partner != partner or amount > target.allocated_amount - used:
        raise ValidationError('核销对象、往来单位或剩余应收金额不匹配。')
    reserved[pk] += amount
    return target


def posting_lines(rule, values, aux, quantity, *, book, settings, fact, material=None, match=None, trade=None):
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
            stock = rule.code in STOCK_RECEIPTS and side == 'debit'
            if stock:
                account = config.stock_account(book, settings, rule.code, material).pk
            if 'aux' in selected:
                ids = config.sources_for_line(book, selected['aux'], {'partner': aux, 'material': material}, fact)
            else:
                ids = [aux.pk] if definition.with_auxiliary else []
                if stock and material:
                    ids.append(material.pk)
            lines.append({
                'account': account,
                'component': definition.component,
                side: amount,
                'aux_items': ids,
                'quantity': quantity if definition.with_quantity else ZERO,
            })
    return lines


def prepare(book, rule, item, request, reserved_amounts, reserved_quantities, reserved_advances, settings=None):
    settings = settings or {}
    code = rule.code
    fact = get_fact(code, item['source_id'], request) if code in SOURCES else {}
    if code == 'invoice':
        match = match_log(book, item['match'], STOCK_RECEIPTS)
    elif code in QUALITY_AR or code == 'advance-apply':
        match = match_log(book, item['match'], {'delivery'})
    else:
        match = None
    partner = fact.get('partner') or (match.partner if match else '')
    aux = auxiliary(book, code, item, partner)
    if match and match.partner != aux.code:
        raise ValidationError('来源与匹配记录的往来单位不同。')
    if code in QUALITY and VoucherGenerationLog.objects.filter(
        source_model=fact['source_model'], source_pk=fact['source_pk'], is_active=True, voucher__book=book,
    ).exists():
        raise ValidationError('该质量单已有有效财务凭证。')
    key = identity(book, code, item, fact)
    receipt_quantity = fact.get('quantity') or ZERO
    net = item.get('net', cents(fact['amount']) if fact.get('amount') is not None else ZERO)
    tax = item['tax']
    if code in STOCK_RECEIPTS and tax:
        raise ValidationError('暂估使用确认的不含税金额，到票时再记进项税。')
    if code in RECEIPTS | {'advance-apply', 'claim', 'claim-payment'} and tax:
        raise ValidationError('当前处理不录税额。')
    if net <= 0:
        raise ValidationError('请确认大于零的入账金额。')

    values = {'net': net, 'tax': tax, 'gross': net + tax}
    main = {
        **fields_for_log(fact), 'rule': rule, 'business_reference': item['reference'],
        'idempotency_key': key, 'partner': aux.code, 'allocated_amount': net + tax,
    }
    logs = [main]
    applications = []
    if code in STOCK_RECEIPTS:
        if code in ('stuff-in', 'fabric-in') and item.get('unit') != 'kg':
            raise ValidationError('请确认入账数量的基本单位为 kg。')
        main['allocated_quantity'] = receipt_quantity
    elif code == 'invoice':
        quantity = item['quantity']
        invoiced = match.allocations.filter(rule__code='invoice')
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
            target = matched_receivable(book, allocation['match'], aux.code, amount, reserved_amounts)
            original = config.original_line(target, 'debit', amount)
            applications.append({'account': original['account'], 'credit': amount, 'aux_items': original['aux_items'], 'original_binding': True})
            logs.append({
                'rule': rule, 'business_reference': item['reference'], 'partner': aux.code,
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
        used = active_amount(advance.advance_uses, 'allocated_amount') + reserved_advances[advance.pk]
        if advance.partner != aux.code or net > advance.advance_amount - used:
            raise ValidationError('预收款所属客户或可抵扣金额不符。')
        reserved_advances[advance.pk] += net
        matched_receivable(book, match.pk, aux.code, net, reserved_amounts)
        main.update(matched=match, advance=advance)
        values['applied'] = net
    elif code in QUALITY_AR:
        matched_receivable(book, match.pk, aux.code, net + tax, reserved_amounts)
        main['matched'] = match

    material = None
    if code in STOCK_RECEIPTS and 'material_item' in item:
        material = AuxItem.objects.filter(
            pk=item['material_item'], category__book=book, category__code='material', enabled=True,
        ).first()
        source_code = fact['source_values'].get('material_code')
        if material is None or (source_code and source_code != material.code.strip()):
            raise ValidationError('存货核算项目与入库明细物料不一致。')
        main['material'] = material
    elif code in STOCK_RECEIPTS and code in settings.get('materials', {}):
        source_code = fact['source_values']['material_code']
        material = AuxItem.objects.filter(category__book=book, category__code='material',
                                          code=source_code, enabled=True).first() if source_code else None
        if material is None:
            raise ValidationError('按物料制证前须确认原单对应的存货核算项目。')
        main['material'] = material
    origin = (main.get('advance') or match) if code == 'invoice' else match
    lines = posting_lines(rule, values, aux, receipt_quantity, book=book, settings=settings,
                          fact=fact, material=material, match=origin, trade=item.get('trade'))
    if code in RECEIPTS and len(logs) > 1:
        lines = [line for line in lines if line.get('component') != 'applied']
        lines.extend(applications)
    if code in STOCK_RECEIPTS:
        main['source_values']['finance_accounts'] = {side: line['account'] for side in ('debit', 'credit')
                                                      for line in lines if side in line}
        main['source_values']['finance_aux'] = {side: line['aux_items'] for side in ('debit', 'credit')
                                                for line in lines if side in line}
    elif code == 'delivery':
        income = next(line for line in lines if line.get('component') == 'net')
        main['source_values']['finance_accounts'] = {
            'debit': next(line['account'] for line in lines if 'debit' in line),
            'income': income['account'],
        }
        main['source_values']['finance_aux'] = {
            'income': income['aux_items'], 'debit': next(line['aux_items'] for line in lines if 'debit' in line),
        }
        if item.get('trade'):
            main['source_values']['finance_trade'] = item['trade']
    elif code == 'invoice':
        main['source_values'] = {'finance_accounts': {
            'debit': lines[0]['account'], 'credit': next(line['account'] for line in lines if 'credit' in line),
        }}
    elif code in QUALITY_AR | {'advance-apply'}:
        main.setdefault('source_values', {})['finance_accounts'] = {
            'debit': next(line['account'] for line in lines if 'credit' in line),
        }
    elif code in ('outwork', 'semi-outwork'):
        main['source_values']['finance_accounts'] = {'credit': next(line['account'] for line in lines if 'credit' in line)}
    if code == 'invoice' and (difference := net - values['estimate']):
        account = Account.objects.filter(
            pk=item.get('variance_account'), book=book, enabled=True, children__isnull=True,
        ).first()
        if account is None:
            raise ValidationError('有采购价差时须选填财务确认的明细科目。')
        aux_ids = [aux.pk] if account.aux_category_ids else []
        if match.material_id and account.is_quantity:
            aux_ids.append(match.material_id)
        lines.append({'account': account.pk, 'debit': difference, 'aux_items': aux_ids})
    return {
        'lines': lines, 'logs': logs, 'partner': aux.code,
        'source_number': fact.get('source_number') or item['reference'],
        'source_date': fact.get('date'),
    }


@transaction.atomic
def generate(book_id, actor, data, request, *, history_reference=False, preview=False):
    book = lock_book(book_id)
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
    for item in data['items']:
        entry = prepare(book, rule, item, request, reserved_amounts, reserved_quantities, reserved_advances, settings)
        if rule.code in QUALITY:
            source_id = entry['logs'][0]['source_pk']
            if source_id in quality_sources:
                raise ValidationError('同一质量单不能在本次请求中重复入账。')
            quality_sources.add(source_id)
        entry_keys = {row['idempotency_key'] for row in entry['logs']}
        if len(entry_keys) != len(entry['logs']) or entry_keys & keys:
            raise ValidationError('同一来源或匹配记录在本次请求中重复。')
        keys.update(entry_keys)
        if data['group_by'] == 'per_doc':
            identity_key = entry['logs'][0].get('source_pk') or item['reference'].casefold()
        elif data['group_by'] == 'by_partner':
            identity_key = entry['partner']
        else:
            identity_key = timezone.localdate(entry['source_date']) if entry['source_date'] else data['voucher_date']
        groups[identity_key].append(entry)
    if VoucherGenerationLog.objects.filter(idempotency_key__in=keys, is_active=True).exists():
        raise ValidationError('该业务已有有效凭证，不能重复生成。')

    vouchers = []
    for entries in groups.values():
        lines = [line for entry in entries for line in entry['lines']]
        if len(lines) > 200:
            raise ValidationError('汇总后的分录超过 200 行，请减少同组来源。')
        references = '、'.join(dict.fromkeys(entry['source_number'] for entry in entries))
        if preview:
            period = AccountingPeriod.objects.get(book=book, pk=data['period'])
            check_date(period, data['voucher_date'])
            header = Voucher(book=book, period=period, voucher_date=data['voucher_date'])
            checked, items = validated_lines(header, lines)
            if sum(line.debit - line.credit for line in checked):
                raise ValidationError('预览分录借贷不平。')
            accounts = Account.objects.in_bulk(line.account_id for line in checked)
            vouchers.append({'source': references, 'lines': [
                {'account': accounts[line.account_id].code + ' ' + accounts[line.account_id].name,
                 'debit': format(line.debit, '.2f'), 'credit': format(line.credit, '.2f'),
                 'auxiliary': ' / '.join(item.code + ' ' + item.name for item in aux)}
                for line, aux in zip(checked, items)
            ]})
            continue
        voucher = save_draft(book.pk, actor, {
            **data, 'summary': f'{rule.name} {references}'[:255], 'attachment_count': 0, 'lines': lines,
        }, history_reference=history_reference)
        balanced(voucher)
        voucher.is_readonly_source = True
        voucher.save(update_fields=['is_readonly_source', 'update_datetime'])
        VoucherGenerationLog.objects.bulk_create([
            VoucherGenerationLog(voucher=voucher, creator=actor, **row)
            for entry in entries for row in entry['logs']
        ])
        log(voucher, 'generate', actor, {})
        vouchers.append(voucher)
    return vouchers


def validate_generated(voucher):
    from .phase4 import salary_fact, validate_cost

    validate_cost(voucher)
    for row in voucher.generation_rows.filter(is_active=True).select_related(
        'rule', 'matched__voucher', 'advance__voucher',
    ):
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
        elif row.source_model:
            current = get_fact(row.rule.code, row.source_line_pk or row.source_pk)
            saved = {key: value for key, value in row.source_values.items()
                     if key not in ('finance_accounts', 'finance_aux', 'finance_trade')}
            values = {key: current['source_values'].get(key) for key in saved}
            if saved != values or row.source_pk != current['source_pk']:
                raise ValidationError('来源单据取数已变化，请撤销生成并复核。')
        for matched in (row.matched, row.advance):
            if matched is not None and (
                not matched.is_active or matched.voucher.status != Voucher.Status.POSTED
                or matched.voucher.corrections.filter(
                    correction=Voucher.Correction.RED, status=Voucher.Status.POSTED, voided_at__isnull=True,
                ).exists()
            ):
                raise ValidationError('匹配的应收、预收或暂估已失效。')


def check_dependents(voucher):
    rows = voucher.generation_rows.filter(is_active=True)
    if VoucherGenerationLog.objects.filter(is_active=True, matched__in=rows).exclude(voucher=voucher).exists() or (
        VoucherGenerationLog.objects.filter(is_active=True, advance__in=rows).exclude(voucher=voucher).exists()
    ):
        raise ValidationError('该凭证还有有效核销或到票匹配，请先办理关联凭证。')


@transaction.atomic
def withdraw(book_id, voucher_id, actor, reason, *, after_red=False):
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
    check_dependents(voucher)
    if not voucher.generation_rows.filter(is_active=True).update(is_active=False):
        raise ValidationError('没有可撤销的有效生成关联。')
    before = audit_state(voucher)
    if not after_red:
        voucher.voided_at = timezone.now()
        voucher.modifier = actor
        voucher.save(update_fields=['voided_at', 'modifier', 'update_datetime'])
    log(voucher, 'release_red' if after_red else 'withdraw_generation', actor, before, reason.strip())
    return voucher
