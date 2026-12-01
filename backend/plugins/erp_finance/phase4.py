from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Sum
from django.utils import timezone

from . import generation, posting
from . import configuration as config
from .models import Account, AuxItem, InventoryCostPeriod, Voucher, VoucherGenerationLog, VoucherLine, VoucherLineAux, VoucherRule
from .source_adapters import COST_SOURCES, ISSUE_RETURNS, decimal_source, get_fact, source_queryset
from .voucher_rules import STOCK_RECEIPTS


MECHANISMS = {
    'stuff-cost': '染化料领用计价', 'dye-cost': '染料领用计价', 'article-cost': '机物料领用计价',
    'estimate-red': '月初暂估回冲', 'estimate-renew': '月初暂估重估',
    'payroll': '工资计提', 'overhead': '制造费用分配', 'production-transfer': '生产成本结转',
    'year-profit': '年末本年利润结转', 'stuff-return': '染化料领用退回', 'article-return': '机物料领用退回',
}
ASSET_CODE = {'stuff-in': '140302', 'article-in': '140303', 'fabric-in': '140301'}
SALARY = {
    'work-qty': ('SourceDyeHSalaryWorkQty', 'old_amount'),
    'work-shift': ('SourceDyeHSalaryWorkShift', 'old_amount'),
    'changes': ('SourceDyeSalaryChanges', 'old_other_amount'),
}
ZERO = posting.ZERO


def init_mechanism_rules(book):
    for code, name in MECHANISMS.items():
        VoucherRule.objects.get_or_create(book=book, code=code, defaults={'name': name})
    # 同步 Phase 4 启用的机物料数量到已初始化账套的原模板。
    from .models import VoucherRuleLine
    VoucherRuleLine.objects.filter(rule__book=book, rule__code='article-in', side='D',
                                   account__code='140303', with_quantity=False).update(with_quantity=True)


def mechanism(book, period, word, actor, code, summary, lines, logs, day=None):
    rule = VoucherRule.objects.filter(book=book, code=code, enabled=True).first()
    if rule is None:
        raise ValidationError('期末业务规则未启用。')
    voucher = posting.save_draft(book.pk, actor, {
        'period': period.pk, 'voucher_word': word, 'voucher_date': day or period.ends,
        'summary': summary, 'attachment_count': 0, 'lines': lines,
    })
    posting.balanced(voucher)
    voucher.is_readonly_source = True
    voucher.save(update_fields=['is_readonly_source', 'update_datetime'])
    VoucherGenerationLog.objects.bulk_create([
        VoucherGenerationLog(voucher=voucher, creator=actor, **{'rule': rule, **row}) for row in logs
    ])
    posting.log(voucher, code, actor, {})
    return voucher


def item_for(book, item_id, category):
    if not item_id:
        return None
    item = AuxItem.objects.filter(pk=item_id, category__book=book, category__code=category, enabled=True).first()
    if item is None:
        raise ValidationError(f'请选择账套有效的{category}核算项目。')
    return item


def material_basis(period, account, material):
    material_link = VoucherLineAux.objects.filter(line_id=OuterRef('pk'), item=material)
    lines = VoucherLine.objects.filter(
        account=account, voucher__book=period.book, voucher__status='posted',
        voucher__voided_at__isnull=True, voucher__voucher_date__lte=period.ends,
    ).filter(Exists(material_link))
    if lines.exclude(currency=period.book.currency).exists():
        raise ValidationError('材料计价池中存在非本位币分录，请先确认折算分录。')
    earlier = lines.filter(voucher__voucher_date__lt=period.starts)
    opening = earlier.aggregate(
        amount=Sum(F('debit') - F('credit')),
        received=Sum('quantity', filter=~Q(debit=0)),
        used=Sum('quantity', filter=~Q(credit=0)),
    )
    current = lines.filter(voucher__period=period).aggregate(
        incoming_amount=Sum('debit'),
        incoming_qty=Sum('quantity', filter=~Q(debit=0)),
        value_adjustment=Sum('credit', filter=Q(quantity=0)),
        issued_qty=Sum('quantity', filter=~Q(credit=0)),
        issued_amount=Sum('credit', filter=~Q(quantity=0)),
    )
    qty = (opening['received'] or ZERO) - (opening['used'] or ZERO) + (current['incoming_qty'] or ZERO)
    amount = (opening['amount'] or ZERO) + (current['incoming_amount'] or ZERO) - (current['value_adjustment'] or ZERO)
    return qty, amount, current['issued_qty'] or ZERO, current['issued_amount'] or ZERO


@transaction.atomic
def issue_cost(book_id, actor, data, request):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    sources = sorted((row['kind'], row['id']) for row in data['sources'])
    kinds = {code for code, _ in sources}
    codes = {COST_SOURCES[code] for code in kinds}
    if len(codes) != 1 or len(sources) != len(set(sources)):
        raise ValidationError('请选取同一存货科目下不重复的领用来源。')
    rules = {row.code: row for row in VoucherRule.objects.filter(book=book, enabled=True, code__in=kinds)}
    if set(rules) != kinds:
        raise ValidationError('所选领用规则未启用。')
    material = item_for(book, data['material_item'], 'material')
    settings = config.effective(book, period.starts)
    account = config.stock_account(book, settings, sources[0][0], material)
    dept = item_for(book, data.get('department'), 'department')
    if data['unit'] != account.unit:
        raise ValidationError('领用数量须以该材料科目的基本单位确认。')
    pending = InventoryCostPeriod.objects.filter(period=period, account=account, material=material).first()
    if pending and pending.voucher.voided_at is None:
        existing = set(pending.voucher.generation_rows.filter(is_active=True).values_list('rule__code', 'source_line_pk'))
        if existing == set(sources):
            return pending
        raise ValidationError('该材料已有有效计价凭证，调整范围前请先撤销原凭证。')
    quantity, amount, issued, issued_amount = material_basis(period, account, material)
    if quantity <= 0 or amount <= 0:
        raise ValidationError('计价池的可用数量及金额须为正，请核对期初和入库。')
    unit_price = amount / quantity
    recorded_price = unit_price.quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)
    facts = [(code, get_fact(code, source_id, request)) for code, source_id in sources]
    projects = {item.code: item for item in AuxItem.objects.filter(
        category__book=book, category__code='project', enabled=True,
        code__in={fact['source_values']['project_code'] for _, fact in facts},
    )}
    seen, logs = set(), []
    costs = defaultdict(lambda: ZERO)
    allocated, allocated_qty = ZERO, ZERO
    for code, fact in facts:
        if fact['source_values'].get('material_code') != material.code.strip():
            raise ValidationError('领用明细的实际物料与计价池不一致。')
        if not fact['date'] or timezone.localdate(fact['date']) > period.ends:
            raise ValidationError('领用来源须有有效业务日期，且不得晚于所选期间。')
        key = f'{book.pk}:{code}:{fact["source_pk"]}:{fact["source_line_pk"]}'
        if key in seen:
            raise ValidationError('同一领用明细不能重复计价。')
        seen.add(key)
        movement = fact['quantity']
        cumulative = issued + allocated_qty + movement
        if cumulative > quantity:
            raise ValidationError('领用数量超过计价池可用数量。')
        # 按累计成本舍入，再取本行差额，使同一池最后一分不悬挂。
        cost = generation.cents(unit_price * cumulative) - issued_amount - allocated
        if cost < 0:
            raise ValidationError('已过账的本期领用金额高于加权成本，请复核后重新计价。')
        allocated += cost
        allocated_qty += movement
        expense = config.mechanism_account(book, settings, code)
        aux = config.applicable_items(settings, expense, {
            'material': material, 'department': dept, 'project': projects.get(fact['source_values']['project_code']),
        })
        costs[expense.pk, tuple(aux)] += cost
        fact['source_values']['finance_accounts'] = {'credit': account.pk, 'debit': expense.pk}
        fact['source_values']['finance_aux'] = {'debit': aux, 'credit': [material.pk]}
        logs.append({
            **generation.fields_for_log(fact), 'rule': rules[code], 'material': material,
            'business_reference': fact['source_number'], 'allocated_amount': cost,
            'allocated_quantity': movement, 'idempotency_key': key,
        })
    if VoucherGenerationLog.objects.filter(idempotency_key__in=seen, is_active=True).exists():
        raise ValidationError('其中一条有效领用已完成计价。')
    if not allocated:
        raise ValidationError('本次领用合计成本未达到一分。')
    lines = [{'account': expense_id, 'debit': cost, 'aux_items': list(aux)}
             for (expense_id, aux), cost in costs.items() if cost]
    lines.append({'account': account.pk, 'credit': allocated, 'quantity': allocated_qty,
                  'unit_price': recorded_price, 'aux_items': [material.pk]})
    voucher = mechanism(book, period, data['voucher_word'], actor, sources[0][0], f'月末领用计价 {material.name}', lines, logs)
    result, _ = InventoryCostPeriod.objects.update_or_create(
        period=period, account=account, material=material, defaults={
            'voucher': voucher, 'available_quantity': quantity, 'available_amount': amount,
            'unit_price': recorded_price,
            'issue_quantity': allocated_qty, 'issue_amount': allocated,
            'modifier': actor,
        },
    )
    return result


@transaction.atomic
def return_issue(book_id, actor, data, request):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    code = data['kind']
    issue = generation.match_log(book, data['issue'], {ISSUE_RETURNS[code], 'dye-cost'} if code == 'stuff-return'
                                 else {ISSUE_RETURNS[code]})
    fact = get_fact(code, data['source'], request)
    material = issue.material
    qty = -fact['quantity']
    day = timezone.localdate(fact['date']) if fact['date'] else None
    issued_at = issue.source_values.get('date', '')[:10]
    if not material or fact['source_values']['material_code'] != material.code or not day or (
        issued_at and day.isoformat() < issued_at
    ) or day > period.ends or period.starts < issue.voucher.period.starts:
        raise ValidationError('退料须与原已过账领用的物料相同，且不得早于原领用凭证。')
    key = generation.identity(book, code, {}, fact)
    if VoucherGenerationLog.objects.filter(is_active=True, idempotency_key=key).exists():
        raise ValidationError('该退料已有有效凭证。')
    returns = issue.allocations.filter(is_active=True, rule__code__in=ISSUE_RETURNS)
    returned_qty = generation.active_amount(returns, 'allocated_quantity')
    returned_cost = generation.active_amount(returns, 'allocated_amount')
    cumulative = returned_qty + qty
    if cumulative > issue.allocated_quantity:
        raise ValidationError('累计退料量已超过原领用数量。')
    amount = generation.cents(issue.allocated_amount * cumulative / issue.allocated_quantity) - returned_cost
    if not amount:
        raise ValidationError('本次退料成本未达到一分。')
    accounts = issue.source_values.get('finance_accounts', {})
    auxiliary = issue.source_values.get('finance_aux', {})
    if accounts:
        cost = {'account': accounts['debit'], 'debit': -amount, 'aux_items': auxiliary['debit'], 'original_binding': True}
        stock = {'account': accounts['credit'], 'credit': -amount, 'aux_items': auxiliary['credit'], 'original_binding': True}
    else:
        cost = config.original_line(issue, 'debit', -amount)
        stock = config.original_line(issue, 'credit', -amount)
    stock['quantity'] = -qty
    fact['source_values']['finance_accounts'] = {'credit': stock['account'], 'debit': cost['account']}
    return mechanism(book, period, data['voucher_word'], actor, code, f'领用退回 {fact["source_number"]}', [cost, stock], [{
        **generation.fields_for_log(fact), 'idempotency_key': key, 'matched': issue,
        'material': material, 'business_reference': fact['source_number'], 'allocated_amount': amount,
        'allocated_quantity': qty,
    }], period.ends)


def validate_cost(voucher):
    for cost in InventoryCostPeriod.objects.filter(voucher=voucher).select_related('period__book', 'account', 'material'):
        quantity, amount, issued, issued_amount = material_basis(cost.period, cost.account, cost.material)
        if voucher.status != Voucher.Status.POSTED:
            issued += cost.issue_quantity
            issued_amount += cost.issue_amount
        if (quantity != cost.available_quantity or amount != cost.available_amount or issued > quantity
                or amount - issued_amount < ZERO):
            raise ValidationError('存货计价基础已变化，请调整相关过账后重新计价。')


def incomplete_estimates(query):
    renewal = VoucherGenerationLog.objects.filter(
        advance_id=OuterRef('pk'), is_active=True, rule__code='estimate-renew', voucher__status='posted',
    )
    return query.filter(rule__code='estimate-red', is_active=True).exclude(Exists(renewal))


@transaction.atomic
def roll_estimate(book_id, actor, data):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    receipt = generation.match_log(book, data['receipt'], STOCK_RECEIPTS)
    if not receipt.voucher.period.is_closed or receipt.voucher.voucher_date >= period.starts:
        raise ValidationError('请选择早于所选期间且已月结的暂估入库。')
    origin = receipt.allocations.filter(is_active=True)
    invoiced = origin.filter(rule__code='invoice')
    if invoiced.exclude(voucher__status='posted').exists():
        raise ValidationError('该入库行有未过账的到票凭证。')
    if incomplete_estimates(origin.exclude(voucher__period=period)).exists():
        raise ValidationError('该暂估行有未完成的往期回冲与重估。')
    previous = {row.rule.code: row for row in origin.filter(voucher__period=period,
                rule__code__in=['estimate-red', 'estimate-renew']).select_related('voucher', 'rule')}
    if 'estimate-renew' in previous:
        return [previous[code].voucher for code in ('estimate-red', 'estimate-renew')]
    amount = receipt.allocated_amount - generation.active_amount(invoiced, 'estimate_cleared')
    if amount <= 0 or generation.active_amount(invoiced, 'allocated_quantity') >= receipt.allocated_quantity:
        return []
    def build(code, sign, advance=None):
        inventory = config.original_line(receipt, 'debit', sign * amount)
        payable = config.original_line(receipt, 'credit', sign * amount)
        return mechanism(book, period, data['voucher_word'], actor, code, MECHANISMS[code],
                         [inventory, payable],
                         [{'business_reference': receipt.source_number, 'matched': receipt, 'advance': advance,
                           'partner': receipt.partner, 'material': receipt.material, 'allocated_amount': sign * amount,
                           'source_values': {'finance_accounts': {'debit': inventory['account'], 'credit': payable['account']}},
                           'idempotency_key': f'{book.pk}:{code}:{period.pk}:{receipt.pk}'}], period.starts)
    red = previous['estimate-red'].voucher if 'estimate-red' in previous else build('estimate-red', -1)
    renewal = build('estimate-renew', 1, red.generation_rows.get(is_active=True))
    return [red, renewal]


def salary_fact(kind, pk, request=None):
    label, field = SALARY[kind]
    model = apps.get_model('erp_production', label)
    row = source_queryset(model, request).filter(pk=pk).first()
    if row is None or (kind == 'changes' and row.old_right_status != 10) or (kind == 'work-shift' and not row.old_is_calced):
        raise ValidationError('工资来源不存在、无权限或未审核。')
    number = decimal_source(getattr(row, field))
    if not number or not generation.cents(number):
        raise ValidationError('工资来源未提供可入账的非零金额。')
    return model._meta.label, str(number), generation.cents(number)


@transaction.atomic
def accounting_adjustment(book_id, actor, data, request):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    dimensions = [item_for(book, data.get(field), category) for field, category in (
        ('department', 'department'), ('project', 'project'), ('material_item', 'material'),
    )]
    aux = [item.pk for item in sorted((item for item in dimensions if item), key=lambda item: item.category_id)]
    code = data['kind']
    reference = data['reference']
    entry = {'business_reference': reference}
    if code == 'payroll':
        if not data.get('salary_kind') or not data.get('source_id'):
            raise ValidationError('请选择经确认的工资核算来源。')
        label, raw_amount, amount = salary_fact(data['salary_kind'], data['source_id'], request)
        settings = config.effective(book, period.starts)
        debit = config.mechanism_account(book, settings, 'payroll')
        credit = config.mechanism_account(book, settings, 'payroll-payable')
        key = f'{book.pk}:payroll:{label}:{data["source_id"]}'
        entry.update(source_model=label, source_pk=data['source_id'],
                     source_values={'kind': data['salary_kind'], 'amount': raw_amount})
    else:
        if not data.get('amount') or not data.get('source_account') or not data.get('destination'):
            raise ValidationError('请选择转出科目、分配金额和转入科目。')
        source_prefix, allowed_targets = ('5101', {'500101'}) if code == 'overhead' else ('5001', {'1405', '6401'})
        credit = Account.objects.filter(pk=data['source_account'], book=book, code__startswith=source_prefix).first()
        configured = config.effective(book, period.starts).get('cost', {}).get(code)
        if configured == data['destination']:
            debit = Account.objects.filter(pk=configured, book=book).first()
        else:
            debit = Account.objects.filter(pk=data['destination'], book=book, code__in=allowed_targets).first()
        if credit is None or debit is None:
            raise ValidationError('所选科目不符合制造费用或生产成本结转方向。')
        amount = data['amount']
        activity = VoucherLine.objects.filter(
            account=credit, voucher__voided_at__isnull=True, currency=book.currency, aux_key='|'.join(map(str, aux)),
        )
        if code == 'overhead':
            activity = activity.filter(voucher__period=period)
        else:
            activity = activity.filter(voucher__voucher_date__lte=period.ends)
        net = activity.filter(voucher__status='posted').aggregate(n=Sum(F('debit') - F('credit')))['n'] or ZERO
        reserved = activity.exclude(voucher__status='posted').filter(
            voucher__generation_rows__rule__code=code,
        ).aggregate(n=Sum('credit'))['n'] or ZERO
        if amount > net - reserved:
            raise ValidationError('分配额超过该科目和核算项目可结转余额。')
        key = f'{book.pk}:{code}:{period.pk}:{reference.casefold()}'
    if VoucherGenerationLog.objects.filter(idempotency_key=key, is_active=True).exists():
        raise ValidationError('此业务已有有效凭证。')
    return mechanism(book, period, data['voucher_word'], actor, code, f'{MECHANISMS[code]} {reference}'[:255],
                     [{'account': debit.pk, 'debit': amount, 'aux_items': aux},
                      {'account': credit.pk, 'credit': amount, 'aux_items': aux}],
                     [{**entry, 'idempotency_key': key, 'allocated_amount': amount}])
