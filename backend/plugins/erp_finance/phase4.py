from collections import defaultdict

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Sum
from django.utils import timezone

from . import generation, posting, stock_measure
from . import configuration as config
from .material_items import RULE_ARCHIVES, match_material
from .models import Account, AuxItem, InventoryCostPeriod, Voucher, VoucherGenerationLog, VoucherLine, VoucherRule
from .source_adapters import (COST_SOURCES, ISSUE_RETURNS, SOURCES, decimal_source, issue_fact, issue_source_fact,
                              issue_stock, pending_rows, source_queryset)
from .voucher_rules import ESTIMATE_ROLL_RULES


MECHANISMS = {
    'equipment-in': '设备验收暂估',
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


def movement_day(period, fact):
    day = timezone.localdate(fact['date']) if fact['date'] else None
    if not day or not period.starts <= day <= period.ends:
        raise ValidationError('领用或退料日期必须在所选会计期间内。')
    return day


def movement_key(book, code, fact):
    return f'{book.pk}:{SOURCES[code].stock}:{fact["source_values"]["issue_stock"]["stock_id"]}'


@transaction.atomic
def issue_cost(book_id, actor, data, request):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    sources = [(row['kind'], row['id']) for row in data['sources']]
    confirmations = {(row['kind'], row['id']): row for row in data['sources']}
    kinds = {code for code, _ in sources}
    if len({COST_SOURCES[code] for code in kinds}) != 1 or len(sources) != len(set(sources)):
        raise ValidationError('请选择同一存货科目下不同的领用明细。')
    rules = {rule.code: rule for rule in VoucherRule.objects.filter(book=book, enabled=True, code__in=kinds)}
    if rules.keys() != kinds:
        raise ValidationError('所选领用规则未启用。')
    material = item_for(book, data['material_item'], 'material')
    settings = config.effective(book, period.starts)
    account = config.stock_account(book, settings, sources[0][0], material)
    department = item_for(book, data.get('department'), 'department')
    if data.get('unit') and stock_measure.unit(data['unit']) != stock_measure.unit(account.unit):
        raise ValidationError('领用数量须以该材料科目的基本单位确认。')
    facts = []
    for code in sorted(kinds):
        ids = {pk for kind, pk in sources if kind == code}
        rows = list(pending_rows(book, code, request).filter(pk__in=ids))
        if len(rows) != len(ids):
            raise ValidationError('领用明细已生成凭证或已失效，请重新查询。')
        stock = issue_stock(code, rows)
        facts.extend((code, issue_source_fact(code, row, stock[row.pk])) for row in rows)
    projects = {item.code: item for item in AuxItem.objects.filter(
        category__book=book, category__code='project', enabled=True,
        code__in={fact['source_values']['project_code'] for _, fact in facts},
    )}
    costs = defaultdict(lambda: ZERO)
    lines, logs, days = [], [], []
    for code, fact in facts:
        values = fact['source_values']
        match_material(book, RULE_ARCHIVES[code], values['material_code'], material.pk)
        days.append(movement_day(period, fact))
        expense = config.mechanism_account(book, settings, code)
        aux = config.applicable_items(settings, expense, {
            'material': material, 'department': department, 'project': projects.get(values['project_code']),
        })
        amount, raw_quantity = fact['amount'], fact['quantity']
        raw_unit = stock_measure.stock_unit(code, values['material_code'])
        measured = confirmations[code, fact['source_line_pk']]
        different = stock_measure.unit(raw_unit) != stock_measure.unit(account.unit)
        weight = stock_measure.unit(raw_unit) in stock_measure.WEIGHT and stock_measure.unit(account.unit) in stock_measure.WEIGHT
        receipt = stock_measure.issue_receipt(book, code, fact, material) if different and not weight else None
        quantity = stock_measure.movement_quantity(raw_quantity, raw_unit, account.unit,
            basis=receipt.source_values['finance_measure'] if receipt else None,
            measured=measured.get('basic_quantity'), reference=measured.get('measure_reference'))
        price = decimal_source(values['issue_stock']['price']) if raw_quantity == quantity else (
            stock_measure.unit_price(amount, quantity)
        )
        costs[expense.pk, tuple(aux)] += amount
        lines.append({'account': account.pk, 'credit': amount, 'quantity': quantity,
                      'unit_price': price, 'aux_items': [material.pk]})
        values['finance_accounts'] = {'credit': account.pk, 'debit': expense.pk}
        values['finance_aux'] = {'debit': aux, 'credit': [material.pk]}
        values['finance_measure'] = {'unit': raw_unit, 'account_unit': account.unit, 'raw_quantity': str(raw_quantity),
                                     'basic_quantity': str(quantity),
                                     **({'receipt': receipt.pk} if receipt else {}),
                                     **({'reference': measured['measure_reference']} if measured.get('basic_quantity') else {})}
        logs.append({**generation.fields_for_log(fact), 'rule': rules[code], 'material': material,
                     'business_reference': fact['source_number'], 'allocated_amount': amount,
                     'allocated_quantity': quantity, 'idempotency_key': movement_key(book, code, fact)})
    keys = {row['idempotency_key'] for row in logs}
    if len(keys) != len(logs) or VoucherGenerationLog.objects.filter(idempotency_key__in=keys, is_active=True).exists():
        raise ValidationError('同一库存流水只能生成一次领用凭证。')
    expense_lines = [{'account': pk, 'debit': amount, 'aux_items': list(aux)} for (pk, aux), amount in costs.items()]
    return mechanism(book, period, data['voucher_word'], actor, sources[0][0], f'领用成本 {material.name}',
                     expense_lines + lines, logs, max(days))


@transaction.atomic
def return_issue(book_id, actor, data, request):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    code = data['kind']
    issue = generation.match_log(book, data['issue'], {ISSUE_RETURNS[code], 'dye-cost'} if code == 'stuff-return'
                                 else {ISSUE_RETURNS[code]})
    fact = issue_fact(code, data['source'], request)
    material = issue.material
    raw_qty = -fact['quantity']
    day = movement_day(period, fact)
    issued_at = issue.source_values.get('date', '')[:10]
    if not material or (
        issued_at and day.isoformat() < issued_at
    ) or period.starts < issue.voucher.period.starts:
        raise ValidationError('退料须与原已过账领用的物料相同，且不得早于原领用凭证。')
    match_material(book, RULE_ARCHIVES[code], fact['source_values']['material_code'], material.pk, original=True)
    key = movement_key(book, code, fact)
    if VoucherGenerationLog.objects.filter(voucher__book=book, is_active=True).filter(
        Q(idempotency_key=key) | Q(source_model=fact['source_model'], source_line_pk=fact['source_line_pk'])
    ).exists():
        raise ValidationError('该退料已有有效凭证。')
    measure = issue.source_values.get('finance_measure')
    returns = issue.allocations.filter(is_active=True, rule__code__in=ISSUE_RETURNS)
    returned_qty = generation.active_amount(returns, 'allocated_quantity')
    raw_issued = decimal_source(issue.source_values['issue_stock']['quantity'])
    already_returned = sum((-decimal_source(values['issue_stock']['quantity']) for values in
                            returns.values_list('source_values', flat=True)), ZERO)
    raw_remaining = raw_issued - already_returned
    if raw_qty > raw_remaining:
        raise ValidationError('累计退料原单位数量已超过原领用数量。')
    if measure and raw_qty == raw_remaining:
        qty = issue.allocated_quantity - returned_qty
        if data.get('basic_quantity') is not None and (
            not data.get('measure_reference') or data['basic_quantity'] != qty
        ):
            raise ValidationError('全退的实测数量及依据须与原领用剩余数量一致。')
    elif measure:
        qty = stock_measure.movement_quantity(raw_qty, measure['unit'], measure['account_unit'],
                                              basis=measure, measured=data.get('basic_quantity'),
                                              reference=data.get('measure_reference'))
    else:
        qty = raw_qty
    if qty <= 0 or returned_qty + qty > issue.allocated_quantity:
        raise ValidationError('累计退料量已超过原领用数量。')
    amount = -fact['amount']
    accounts = issue.source_values.get('finance_accounts', {})
    auxiliary = issue.source_values.get('finance_aux', {})
    if accounts:
        cost = {'account': accounts['debit'], 'debit': -amount, 'aux_items': auxiliary['debit'], 'original_binding': True}
        stock = {'account': accounts['credit'], 'credit': -amount, 'aux_items': auxiliary['credit'], 'original_binding': True}
    else:
        cost = config.original_line(issue, 'debit', -amount)
        stock = config.original_line(issue, 'credit', -amount)
    price = decimal_source(fact['source_values']['issue_stock']['price']) if raw_qty == qty else (
        stock_measure.unit_price(amount, qty)
    )
    stock.update(quantity=-qty, unit_price=price)
    fact['source_values']['finance_accounts'] = {'credit': stock['account'], 'debit': cost['account']}
    if measure:
        fact['source_values']['finance_measure'] = {
            'unit': measure['unit'], 'account_unit': measure['account_unit'], 'raw_quantity': str(raw_qty),
            'basic_quantity': str(qty), 'reference': data.get('measure_reference'),
        }
    return mechanism(book, period, data['voucher_word'], actor, code, f'领用退回 {fact["source_number"]}', [cost, stock], [{
        **generation.fields_for_log(fact), 'idempotency_key': key, 'matched': issue,
        'material': material, 'business_reference': fact['source_number'], 'allocated_amount': amount,
        'allocated_quantity': qty,
    }], day)


def validate_cost(voucher):
    if voucher.voucher_no is None and InventoryCostPeriod.objects.filter(voucher=voucher).exists():
        raise ValidationError('请撤销原加权计价草稿，按库存流水重新生成领用凭证。')


def incomplete_estimates(query):
    renewal = VoucherGenerationLog.objects.filter(
        advance_id=OuterRef('pk'), is_active=True, rule__code='estimate-renew', voucher__status='posted',
    )
    return query.filter(rule__code='estimate-red', is_active=True).exclude(Exists(renewal))


@transaction.atomic
def roll_estimate(book_id, actor, data):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    receipt = generation.match_log(book, data['receipt'], ESTIMATE_ROLL_RULES)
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
    allocated = generation.estimate_allocations(receipt)
    amount = receipt.allocated_amount - generation.active_amount(allocated, 'estimate_cleared')
    if amount <= 0 or generation.active_amount(allocated, 'allocated_quantity') >= receipt.allocated_quantity:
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
def accounting_adjustment(book_id, actor, data, request, *, source=None):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    dimensions = [item_for(book, data.get(field), category) for field, category in (
        ('department', 'department'), ('project', 'project'), ('material_item', 'material'),
    )]
    aux = [item.pk for item in sorted((item for item in dimensions if item), key=lambda item: item.category_id)]
    code = data['kind']
    reference = data['reference']
    entry = {'business_reference': reference, **(source or {})}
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
    quantity = ZERO
    if source and code == 'production-transfer':
        original = entry['source_values']['completion']
        quantity = sum(decimal_source(line['quantity']) for line in original)
        entry['source_values'].update(finance_accounts={'debit': debit.pk, 'credit': credit.pk},
                                      finance_aux={'debit': aux, 'credit': aux})
    return mechanism(book, period, data['voucher_word'], actor, code, f'{MECHANISMS[code]} {reference}'[:255],
                     [{'account': debit.pk, 'debit': amount, 'aux_items': aux},
                      {'account': credit.pk, 'credit': amount, 'aux_items': aux}],
                     [{**entry, 'idempotency_key': key, 'allocated_amount': amount, 'allocated_quantity': quantity}],
                     data.get('movement_date'))
