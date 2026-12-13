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
from .voucher_rules import PURCHASE_ESTIMATES


MECHANISMS = {
    'fabric-cost': '自购坯布投产',
    'stuff-cost': '染化料领用计价', 'dye-cost': '染料领用计价', 'article-cost': '机物料领用计价',
    'estimate-red': '月初暂估回冲', 'estimate-renew': '月初暂估重估',
    'payroll': '工资计提', 'overhead': '制造费用分配', 'production-transfer': '生产成本结转',
    'year-profit': '年末本年利润结转', 'stuff-return': '染化料领用退回', 'article-return': '机物料领用退回',
    'fabric-return': '自购坯布投产退回',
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
def issue_cost(book_id, actor, data, request, *, valuation=None):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    from .inventory_mode import legacy_only
    legacy_only(period)
    sources = [(row['kind'], row['id']) for row in data['sources']]
    confirmations = {(row['kind'], row['id']): row for row in data['sources']}
    kinds = {code for code, _ in sources}
    if len({COST_SOURCES[code] for code in kinds}) != 1 or len(sources) != len(set(sources)):
        raise ValidationError('请选择同一存货科目下不同的领用明细。')
    rules = {rule.code: rule for rule in VoucherRule.objects.filter(book=book, enabled=True, code__in=kinds)}
    if rules.keys() != kinds:
        raise ValidationError('所选领用规则未启用。')
    material = item_for(book, data['material_item'], 'material')
    from .valuation import policy_for, lot_cost, direct_origin
    policy = policy_for(material, period.starts)
    if 'fabric-cost' in kinds and (not policy or policy.method != 'lot'):
        raise ValidationError('自购坯布须先确认按批次计价政策及货权。')
    if not policy and any(row.get('lots') or row.get('mixed_location') or row.get('mixed_evidence')
                          for row in data['sources']):
        raise ValidationError('批次取用须先设置本期物料计价政策。')
    if policy and policy.method == 'monthly' and valuation is None:
        raise ValidationError('该物料待月末加权计价，不能按原流水即时制证。')
    lot_rows = []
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
        stock = issue_stock(code, rows, reprice=bool(policy))
        facts.extend((code, issue_source_fact(code, row, stock[row.pk])) for row in rows)
    projects = {item.code: item for item in AuxItem.objects.filter(
        category__book=book, category__code='project', enabled=True,
        code__in={fact['source_values']['project_code'] for _, fact in facts},
    )}
    costs = defaultdict(lambda: ZERO)
    lines, logs, days = [], [], []
    materials, expenses, units = set(), {}, {}
    for code, fact in facts:
        values = fact['source_values']
        identity = RULE_ARCHIVES[code], values['material_code']
        if identity not in materials:
            match_material(book, *identity, material.pk)
            materials.add(identity)
        days.append(movement_day(period, fact))
        if code not in expenses:
            expenses[code] = config.mechanism_account(book, settings, code)
        expense = expenses[code]
        aux = config.applicable_items(settings, expense, {
            'material': material, 'department': department, 'project': projects.get(values['project_code']),
        })
        if policy and expense.code.startswith('5001'):
            project = projects.get(values['project_code'])
            if not project:
                raise ValidationError('直接领料须绑定本账套有效工卡。')
            aux = [project.pk]
        amount, raw_quantity = fact['amount'], fact['quantity']
        if identity not in units:
            units[identity] = 'kg' if code == 'fabric-cost' else stock_measure.stock_unit(code, values['material_code'])
        raw_unit = units[identity]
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
        key = movement_key(book, code, fact)
        if policy:
            if policy.method == 'monthly':
                share = valuation.get(key)
                if share is None or share.quantity != quantity:
                    raise ValidationError('实发数量与试算不同，请重新计价。')
                amount = share.amount
            else:
                if measured.get('mixed_location') or measured.get('mixed_evidence'):
                    from .valuation import mixed_origin
                    selections = mixed_origin(material, quantity, measured, lot_rows, days[-1])
                else:
                    selections = measured.get('lots') or direct_origin(book, code, fact, material, quantity, days[-1])
                selected = lot_cost(material, days[-1], actor, quantity, selections, lot_rows)
                amount = sum(move.amount for move in selected)
                for move in selected:
                    move.operation = key
            values['pricing_policy'] = policy.pk
            price = stock_measure.unit_price(amount, quantity)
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
    paired = {}
    if valuation:
        issues = {log['idempotency_key']: log for log in logs}
        for key, share in valuation.items():
            if 'issue' not in share.source:
                continue
            code = share.source['kind']
            fact = issue_fact(code, share.source['id'], reprice=True)
            original = issues[share.source['issue']]
            values = fact['source_values']
            values.update(pricing_policy=policy.pk, finance_accounts=original['source_values']['finance_accounts'],
                          finance_aux=original['source_values']['finance_aux'])
            days.append(movement_day(period, fact))
            lines.extend([{'account': account.pk, 'credit': share.amount, 'quantity': share.quantity,
                           'unit_price': stock_measure.unit_price(-share.amount, -share.quantity), 'aux_items': [material.pk]},
                          {'account': values['finance_accounts']['debit'], 'debit': share.amount,
                           'aux_items': values['finance_aux']['debit']}])
            return_rule = VoucherRule.objects.filter(book=book, code=code, enabled=True).first()
            if not return_rule:
                raise ValidationError('请启用对应退料规则。')
            logs.append({**generation.fields_for_log(fact), 'rule': return_rule, 'material': material,
                         'business_reference': fact['source_number'], 'allocated_amount': -share.amount,
                         'allocated_quantity': -share.quantity, 'idempotency_key': key})
            paired[key] = share.source['issue']
    keys = {row['idempotency_key'] for row in logs}
    if len(keys) != len(logs) or VoucherGenerationLog.objects.filter(idempotency_key__in=keys, is_active=True).exists():
        raise ValidationError('同一库存流水只能生成一次领用凭证。')
    if valuation:
        # Sub-cent movements keep a share and quantity, but cannot form a zero-value journal line.
        issued = [row for row in lines if row.get('credit', ZERO) >= 0 and 'credit' in row]
        amount = sum(row['credit'] for row in issued)
        quantity = sum(row['quantity'] for row in issued)
        if amount <= 0 or quantity <= 0:
            raise ValidationError('计价分组无有效金额或数量。')
        lines = [row for row in lines if row.get('credit', -1) < 0]
        lines.insert(0, {'account': account.pk, 'credit': amount, 'quantity': quantity,
                         'unit_price': stock_measure.unit_price(amount, quantity), 'aux_items': [material.pk]})
    expense_lines = [{'account': pk, 'debit': amount, 'aux_items': list(aux)}
                     for (pk, aux), amount in costs.items() if amount]
    voucher = mechanism(book, period, data['voucher_word'], actor, sources[0][0], f'领用成本 {material.name}',
                     expense_lines + lines, logs, max(days))
    if paired:
        generated = {row.idempotency_key: row for row in voucher.generation_rows.all()}
        for key, issue in paired.items():
            generated[key].matched = generated[issue]
        VoucherGenerationLog.objects.bulk_update([generated[key] for key in paired], ['matched'])
    if lot_rows:
        from .models import LotMovement
        generated = {row.idempotency_key: row for row in voucher.generation_rows.all()}
        for move in lot_rows:
            move.generation = generated[move.operation]
            move.operation = f'issue:{move.generation.pk}'
        LotMovement.objects.bulk_create(lot_rows)
    return voucher


@transaction.atomic
def return_issue(book_id, actor, data, request):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    from .inventory_mode import legacy_only
    legacy_only(period)
    code = data['kind']
    issue = generation.match_log(book, data['issue'], {ISSUE_RETURNS[code], 'dye-cost'} if code == 'stuff-return'
                                 else {ISSUE_RETURNS[code]})
    fact = issue_fact(code, data['source'], request, reprice='pricing_policy' in issue.source_values)
    material = issue.material
    raw_qty = -fact['quantity']
    day = movement_day(period, fact)
    issued_at = issue.source_values.get('date', '')[:10]
    material_code = fact['source_values']['material_code']
    if (not material and (not material_code or material_code != issue.source_values.get('material_code'))) or (
        issued_at and day.isoformat() < issued_at
    ) or period.starts < issue.voucher.period.starts:
        raise ValidationError('退料须与原已过账领用的物料相同，且不得早于原领用凭证。')
    if material:
        match_material(book, RULE_ARCHIVES[code], material_code, material.pk, original=True)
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
    restored = []
    if 'pricing_policy' in issue.source_values:
        moves = list(issue.lot_moves.all())
        if any(m.lot.moves.filter(day__gt=day).exists() for m in moves):
            raise ValidationError('请先按业务日期处理后续流转。')
        if fact['source_values'].get('project_code') != issue.source_values.get('project_code'):
            raise ValidationError('退料工卡不符。')
        amount = generation.cents(issue.allocated_amount * (returned_qty + qty) / issue.allocated_quantity)
        amount -= generation.active_amount(returns, 'allocated_amount')
        if moves:
            from .valuation import return_cost
            restored = return_cost(moves, qty, data.get('lots'), returns, fact['source_number'])
            amount = sum(part[2] for part in restored)
        if amount <= 0:
            raise ValidationError('本次退料金额为零，请复核分配精度。')
        fact['source_values']['pricing_policy'] = issue.source_values['pricing_policy']
    elif code == 'stuff-return':
        original_return = apps.get_model(SOURCES[code].stock).objects.filter(
            pk=fact['source_values']['issue_stock']['stock_id'], source_batch_id__isnull=False,
        ).exists()
        if not original_return:
            cumulative = generation.cents(issue.allocated_amount * (already_returned + raw_qty) / raw_issued)
            expected = cumulative - generation.active_amount(returns, 'allocated_amount')
            if amount != expected:
                raise ValidationError(f'本次退料须按原领用流水计价，应退金额为 {expected:.2f} 元。')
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
    if 'pricing_policy' in issue.source_values:
        price = stock_measure.unit_price(amount, qty)
    stock.update(quantity=-qty, unit_price=price)
    fact['source_values']['finance_accounts'] = {'credit': stock['account'], 'debit': cost['account']}
    if measure:
        fact['source_values']['finance_measure'] = {
            'unit': measure['unit'], 'account_unit': measure['account_unit'], 'raw_quantity': str(raw_qty),
            'basic_quantity': str(qty), 'reference': data.get('measure_reference'),
        }
    voucher = mechanism(book, period, data['voucher_word'], actor, code, f'领用退回 {fact["source_number"]}', [cost, stock], [{
        **generation.fields_for_log(fact), 'idempotency_key': key, 'matched': issue,
        'material': material, 'business_reference': fact['source_number'], 'allocated_amount': amount,
        'allocated_quantity': qty,
    }], day)
    if 'pricing_policy' in issue.source_values:
        generated = voucher.generation_rows.get()
        for move, restored_qty, restored_cost, evidence in restored:
            move.lot.moves.create(day=day, creator=actor, generation=generated, destination=move.origin,
                                  operation=f'return:{generated.pk}:{move.pk}', evidence=evidence,
                                  quantity=restored_qty, amount=restored_cost)
    return voucher


def validate_cost(voucher):
    if voucher.voucher_no is None and InventoryCostPeriod.objects.filter(voucher=voucher).exists():
        raise ValidationError('请撤销原加权计价草稿，按库存流水重新生成领用凭证。')


def incomplete_estimates(query):
    renewal = VoucherGenerationLog.objects.filter(
        advance_id=OuterRef('pk'), is_active=True, rule__code='estimate-renew', voucher__status='posted',
    )
    return query.filter(rule__code='estimate-red', is_active=True).exclude(Exists(renewal))


def roll_estimate(book_id, actor, data):
    raise ValidationError('已采用单到冲回，不能新建月初回冲和重估。')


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
    if data['kind'] == 'production-transfer':
        from .inventory_mode import legacy_only
        legacy_only(period)
    dimensions = [item_for(book, data.get(field), category) for field, category in (
        ('department', 'department'), ('project', 'project'), ('material_item', 'material'),
    )]
    code = data['kind']
    reference = data['reference']
    if code == 'production-transfer' and data.get('completion'):
        from .automatic_facts import completion_fact
        label = 'erp_warehouse.SourceDyeProdIn'
        head = source_queryset(apps.get_model(label), request).filter(pk=data['completion']).first()
        if not head or not data.get('amount') or not head.old_sheet_date:
            raise ValidationError('请提供真实完工入库和确认金额。')
        source = completion_fact(head, allocated=data['amount'])
        data['movement_date'] = timezone.localdate(head.old_sheet_date)
        posting.check_date(period, data['movement_date'])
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
        source_prefix, allowed_targets = ('5101', {'500101'}) if code == 'overhead' else ('5001', {'1405', '640101'})
        credit = Account.objects.filter(pk=data['source_account'], book=book, code__startswith=source_prefix).first()
        configured = config.effective(book, period.starts).get('cost', {}).get(code)
        if configured == data['destination']:
            debit = Account.objects.filter(pk=configured, book=book).first()
        else:
            debit = Account.objects.filter(pk=data['destination'], book=book, code__in=allowed_targets).first()
        if credit is None or debit is None:
            raise ValidationError('所选科目不符合制造费用或生产成本结转方向。')
        amount = data['amount']
        settings = config.effective(book, period.starts)
        project = dimensions[1]
        if code == 'production-transfer':
            if source:
                if (not project or source['source_values']['project'] != project.code or not debit.code.startswith('1405')
                        or VoucherGenerationLog.objects.filter(voucher__book=book, is_active=True,
                            source_model=source['source_model'], source_pk=source['source_pk']).exists()):
                    raise ValidationError('完工来源已用、工卡不符或未选择库存商品。')
            if debit.code.startswith('6401'):
                if not project or not data.get('processing') or debit.code != '640101':
                    raise ValidationError('来料加工成本须关联原工卡和加工收入制证记录。')
                sale = generation.match_log(book, data['processing'], {'delivery'})
                if (sale.source_values.get('finance_trade') != 'processing'
                        or sale.source_values.get('project_code') != project.code
                        or sale.voucher.period_id != period.pk
                        or sale.allocations.filter(is_active=True, rule__code=code).exists()):
                    raise ValidationError('加工履约、期间或工卡不符，或已结转加工成本。')
                entry['matched'] = sale
                entry['source_values'] = {'processing': sale.pk, 'project': project.code}
        activity = VoucherLine.objects.filter(account=credit, voucher__voided_at__isnull=True,
                                              voucher__is_history_reference=False, currency=book.currency)
        if code == 'overhead':
            activity = activity.filter(voucher__period=period)
        else:
            activity = activity.filter(voucher__voucher_date__lte=data.get('movement_date') or period.ends)
        if project and code == 'production-transfer':
            activity = activity.filter(aux_links__item=project)
        else:
            requested = config.applicable_items(settings, credit, dict(zip(('department', 'project', 'material'), dimensions)))
            activity = activity.filter(aux_key='|'.join(map(str, sorted(requested,
                key=lambda pk: next(item.category_id for item in dimensions if item and item.pk == pk)))))
        credits = []
        remaining = amount
        for group in activity.values('aux_key').order_by('aux_key').annotate(
                net=Sum(F('debit') - F('credit'), filter=Q(voucher__status='posted')),
                reserved=Sum('credit', filter=~Q(voucher__status='posted') & Q(credit__gt=0)),
                returns=Sum('debit', filter=~Q(voucher__status='posted') & Q(debit__lt=0))):
            available = (group['net'] or ZERO) - (group['reserved'] or ZERO) + (group['returns'] or ZERO)
            if available < 0:
                raise ValidationError('存在负数在制组合，请先核实原凭证及占用。')
            part = min(remaining, available)
            if part:
                credits.append({'account': credit.pk, 'credit': part, 'original_binding': True,
                                'aux_items': [int(key) for key in group['aux_key'].split('|') if key]})
                remaining -= part
        if remaining:
            raise ValidationError('分配额超过该科目和核算项目可结转余额。')
        key = f'{book.pk}:{code}:{period.pk}:{reference.casefold()}'
    if VoucherGenerationLog.objects.filter(idempotency_key=key, is_active=True).exists():
        raise ValidationError('此业务已有有效凭证。')
    quantity = ZERO
    if code == 'payroll':
        credits = [{'account': credit.pk, 'credit': amount, 'aux_items': config.applicable_items(
            settings, credit, dict(zip(('department', 'project', 'material'), dimensions)))}]
    debit_aux = config.applicable_items(settings, debit, dict(zip(('department', 'project', 'material'), dimensions)))
    if code in ('overhead', 'payroll') and data.get('job'):
        from .inventory_inputs import expense_distribution
        entry.setdefault('source_values', {}).update(expense_distribution(data['job'], amount))
    if source and code == 'production-transfer':
        original = entry['source_values']['completion']
        quantity = sum(decimal_source(line['quantity']) for line in original)
        entry['source_values'].update(finance_accounts={'debit': debit.pk, 'credit': credit.pk},
                                      finance_aux={'debit': debit_aux, 'credit': credits[0]['aux_items']})
    return mechanism(book, period, data['voucher_word'], actor, code, f'{MECHANISMS[code]} {reference}'[:255],
                     [{'account': debit.pk, 'debit': amount, 'aux_items': debit_aux}, *credits],
                     [{**entry, 'idempotency_key': key, 'allocated_amount': amount, 'allocated_quantity': quantity}],
                     data.get('movement_date'))
