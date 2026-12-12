from collections import Counter, defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Prefetch, Q, Sum
from django.shortcuts import get_object_or_404

from application.plugins import FINANCE_ACCESS_PREFIX
from system.models import SystemConfig

from .finance_output import record
from .models import Account, CashFlowAllocation, Voucher, VoucherGenerationLog, VoucherLine
from .posting import ZERO, lock_book


GROUPS = (
    ('operating', '经营活动', (
        ('sales', '销售商品、提供劳务收到的现金', 1),
        ('tax_refund', '收到的税费返还', 1),
        ('operating_in', '收到其他与经营活动有关的现金', 1),
        ('purchase', '购买商品、接受劳务支付的现金', -1),
        ('employees', '支付给职工以及为职工支付的现金', -1),
        ('taxes', '支付的各项税费', -1),
        ('operating_out', '支付其他与经营活动有关的现金', -1),
    )),
    ('investing', '投资活动', (
        ('investment_recovery', '收回投资收到的现金', 1),
        ('investment_income', '取得投资收益收到的现金', 1),
        ('asset_disposal', '处置固定资产、无形资产和其他长期资产收回的现金净额', 1),
        ('subsidiary_disposal', '处置子公司及其他营业单位收到的现金净额', 1),
        ('investing_in', '收到其他与投资活动有关的现金', 1),
        ('asset_purchase', '购建固定资产、无形资产和其他长期资产支付的现金', -1),
        ('investment_payment', '投资支付的现金', -1),
        ('subsidiary_purchase', '取得子公司及其他营业单位支付的现金净额', -1),
        ('investing_out', '支付其他与投资活动有关的现金', -1),
    )),
    ('financing', '筹资活动', (
        ('capital', '吸收投资收到的现金', 1),
        ('borrow', '取得借款收到的现金', 1),
        ('financing_in', '收到其他与筹资活动有关的现金', 1),
        ('repayment', '偿还债务支付的现金', -1),
        ('dividend_interest', '分配股利、利润或偿付利息支付的现金', -1),
        ('financing_out', '支付其他与筹资活动有关的现金', -1),
    )),
)
FX = 'exchange'
INTERNAL = 'internal'
PROJECTS = {key: label for _, _, entries in GROUPS for key, label, _ in entries} | {
    FX: '汇率变动对现金及现金等价物的影响', INTERNAL: '现金及现金等价物内部划转',
}
REASONS = {
    'unclassified': '现金用途待分类',
    'foreign': '外币现金用途或汇率影响待核对',
    'red': '原红字业务的现金流量项目待核对',
    'stale': '凭证重过账，原分配待复核',
    'split': '现金流量分配与分录净额不一致',
    'transfer': '内部划转未成对',
}


def account_scope(book):
    key = FINANCE_ACCESS_PREFIX + book.code + '.cash_flow'
    record = SystemConfig.objects.filter(key=key, parent__isnull=True).first()
    defaults = set(Account.objects.filter(book=book, children__isnull=True).filter(
        Q(is_cash=True) | Q(is_bank=True),
    ).values_list('pk', flat=True))
    value = record.value if record else {'include': [], 'exclude': []}
    return defaults, value


def selected_accounts(defaults, value):
    return (defaults | set(value['include'])) - set(value['exclude'])


@transaction.atomic
def save_scope(book, data, actor):
    lock_book(book.pk)
    defaults, before = account_scope(book)
    include, exclude = (set(data[key]) for key in ('include', 'exclude'))
    if include & defaults or not exclude <= defaults:
        raise ValidationError('现金等价物须选择其他明细科目，受限资金须选择默认现金或银行科目。')
    if Account.objects.filter(book=book, children__isnull=True, pk__in=include).count() != len(include):
        raise ValidationError('请选择本账套的有效明细科目。')
    value = {'include': sorted(include), 'exclude': sorted(exclude)}
    setting, _ = SystemConfig.objects.update_or_create(
        parent__isnull=True, key=FINANCE_ACCESS_PREFIX + book.code + '.cash_flow',
        defaults={'title': '现金流量表取数范围', 'value': value, 'modifier': actor},
    )
    if before != value:
        record(setting, 'cash_flow_scope', actor, before, value)
    return value


def booked(book, accounts):
    return VoucherLine.objects.filter(voucher__book=book, voucher__status=Voucher.Status.POSTED,
                                      voucher__voided_at__isnull=True, account_id__in=accounts)


def activity(lines, start, end):
    return lines.filter(voucher__is_opening=False, voucher__voucher_date__range=(start, end))


def vouchers(book):
    lines = VoucherLine.objects.select_related('account').prefetch_related('cash_flow_allocations')
    rules = VoucherGenerationLog.objects.select_related('rule')
    return Voucher.objects.filter(book=book).select_related('voucher_word', 'reversed_from').prefetch_related(
        Prefetch('lines', queryset=lines), Prefetch('generation_rows', queryset=rules),
        Prefetch('reversed_from__lines', queryset=lines), Prefetch('reversed_from__generation_rows', queryset=rules),
    )


def net(line):
    return line.debit - line.credit


def bank_fee(code, summary):
    return code.startswith('660303') or (code.startswith('6603') and '手续费' in summary)


def counterpart(code, receipt, summary):
    if receipt:
        if code.startswith(('6001', '6051', '1122', '2203', '2204')):
            return 'sales'
        if code.startswith('2221') and '退税' in summary:
            return 'tax_refund'
        if code.startswith('1606'):
            return 'asset_disposal'
        if code.startswith(('2001', '2501')):
            return 'borrow'
        if code.startswith(('4001', '4002')):
            return 'capital'
    else:
        if code.startswith(('1401', '1402', '1403', '1405', '5001', '5101', '1123')):
            return 'purchase'
        if code.startswith(('2211', '660209', '660210', '660211')):
            return 'employees'
        if code.startswith('2221'):
            return 'taxes'
        if code.startswith(('6601', '6602')) or bank_fee(code, summary):
            return 'operating_out'
        if code.startswith(('1601', '1604', '1701')):
            return 'asset_purchase'
        if code.startswith(('2001', '2501')):
            return 'repayment'
        if code.startswith(('2231', '2232', '660302')):
            return 'dividend_interest'
    return None


def automatic(voucher, cash, other, currency):
    if not cash or any(line.currency != currency or line.debit < ZERO or line.credit < ZERO for line in cash):
        return {}
    if not other:
        return {line.pk: {INTERNAL: net(line)} for line in cash}
    if len(cash) == 2:
        incoming, outgoing = sorted(cash, key=net, reverse=True)
        if net(incoming) > ZERO > net(outgoing) and all(
            net(line) > ZERO and bank_fee(line.account.code, line.summary or voucher.summary)
            for line in other
        ) and net(incoming) + net(outgoing) == -sum(map(net, other), ZERO):
            return {incoming.pk: {INTERNAL: net(incoming)},
                    outgoing.pk: {INTERNAL: -net(incoming), 'operating_out': net(incoming) + net(outgoing)}}
        return {}
    if len(cash) != 1:
        return {}
    line = cash[0]
    receipt = net(line) > ZERO
    sources = list(voucher.generation_rows.all())
    rules = {row.rule.code for row in sources}
    if 'oa-payment' in rules:
        if receipt and any(row.source_values.get('oa_repayment') for row in sources):
            return {line.pk: {'operating_in': net(line)}}
        parts = [row.source_values['cash_flow'] for row in sources if 'cash_flow' in row.source_values]
        if parts:
            if not all(parts):
                return {}
            amounts = defaultdict(Decimal)
            for part in parts:
                for key, value in part.items():
                    amounts[key] += Decimal(value)
            return {line.pk: dict(amounts)}
    if receipt and rules & {'bank-receipt', 'cash-receipt'}:
        project = 'sales'
    elif not receipt and rules & {'bank-payment', 'cash-payment'}:
        equipment = sum((row.allocated_amount if row.matched_id else row.advance_amount)
                        for row in sources if row.rule.code in {'bank-payment','cash-payment'}
                        and row.source_values.get('equipment_order'))
        if equipment:
            amounts = {'asset_purchase': -equipment}
            if net(line) + equipment:
                amounts['purchase'] = net(line) + equipment
            return {line.pk: amounts}
        project = 'purchase'
    elif not receipt and 'receipt-refund' in rules:
        project = 'sales'
    elif receipt and 'payment-refund' in rules:
        project = 'purchase'
    elif not receipt and 'claim-payment' in rules:
        project = 'operating_out'
    else:
        projects = {counterpart(row.account.code, receipt, row.summary or voucher.summary)
                    for row in other if (net(row) < ZERO) == receipt}
        project = next(iter(projects)) if len(projects) == 1 and all((net(row) < ZERO) == receipt for row in other) else None
    return {line.pk: {project: net(line)}} if project else {}


def classify(voucher, accounts, currency, *, follow_original=True):
    lines = list(voucher.lines.all())
    cash = [line for line in lines if line.account_id in accounts]
    other = [line for line in lines if line.account_id not in accounts]
    original = voucher.reversed_from if voucher.correction == Voucher.Correction.RED else None
    auto = {} if original else automatic(voucher, cash, other, currency)
    if follow_original and original and original.status == Voucher.Status.POSTED and not original.voided_at:
        reversal = {line.line_no: (line, splits, issue) for line, splits, _, issue in
                    classify(original, accounts, currency, follow_original=False)}
        for line in cash:
            prior = reversal.get(line.line_no)
            if prior and prior[0].account_id == line.account_id and prior[0].currency == line.currency and (
                net(prior[0]) == -net(line) and not prior[2]
            ):
                auto[line.pk] = {project: -amount for project, amount in prior[1].items()}
    results = []
    for line in cash:
        saved = list(line.cash_flow_allocations.all())
        splits = {row.project: row.amount for row in saved} if saved else auto.get(line.pk, {})
        issue = None
        if saved and any(row.update_datetime < voucher.posted_at for row in saved):
            issue = 'stale'
        elif splits and (sum(splits.values(), ZERO) != net(line) or splits.keys() - PROJECTS.keys()):
            issue = 'split'
        elif not splits:
            issue = 'red' if original else 'foreign' if line.currency != currency else 'unclassified'
        results.append((line, splits, bool(saved), issue))
    transfer = sum((splits.get(INTERNAL, ZERO) for _, splits, _, issue in results if not issue), ZERO)
    if transfer:
        results = [(line, splits, manual, issue or ('transfer' if INTERNAL in splits else None))
                   for line, splits, manual, issue in results]
    return results


@transaction.atomic
def confirm(book, pk, splits, actor):
    book = lock_book(book.pk)
    accounts = selected_accounts(*account_scope(book))
    line = get_object_or_404(booked(book, accounts).select_related('voucher'), pk=pk, voucher__is_opening=False)
    if not splits or sum(splits.values(), ZERO) != net(line):
        raise ValidationError('分配合计必须等于资金分录的借方减贷方。')
    internal = splits.get(INTERNAL)
    if internal is not None:
        opposite = VoucherLine.objects.filter(voucher=line.voucher, account_id__in=accounts).exclude(pk=pk).annotate(
            net_amount=F('debit') - F('credit'),
        ).filter(**{'net_amount__lt' if internal > ZERO else 'net_amount__gt': ZERO})
        available = abs(opposite.aggregate(amount=Sum(F('debit') - F('credit')))['amount'] or ZERO)
        if (internal > ZERO) != (net(line) > ZERO) or abs(internal) > min(abs(net(line)), available):
            raise ValidationError('内部划转须有对应反向资金分录，且不能超过两侧资金金额。')
    before = dict(line.cash_flow_allocations.values_list('project', 'amount'))
    line.cash_flow_allocations.all().delete()
    CashFlowAllocation.objects.bulk_create([
        CashFlowAllocation(line=line, project=key, amount=value, creator=actor, modifier=actor, dept_belong_id=actor.dept_id)
        for key, value in splits.items()
    ])
    record(line, 'cash_flow_confirm', actor, {k: str(v) for k, v in before.items()}, {k: str(v) for k, v in splits.items()})


def totals(book, accounts, start, end):
    cash = booked(book, accounts)
    subject = cash.filter(voucher__voucher_date__lte=end).aggregate(
        opening=Sum(F('debit') - F('credit'), filter=Q(voucher__voucher_date__lt=start) | Q(voucher__is_opening=True)),
        closing=Sum(F('debit') - F('credit')),
    )
    opening, closing = (subject[key] or ZERO for key in ('opening', 'closing'))
    linked = activity(cash, start, end).filter(voucher_id=OuterRef('pk'))
    amounts, issues = defaultdict(lambda: ZERO), Counter()
    foreign_pending = False
    for voucher in vouchers(book).filter(Exists(linked)).order_by('pk').iterator(chunk_size=100):
        for line, splits, _, issue in classify(voucher, accounts, book.currency):
            if issue:
                issues[issue] += 1
                foreign_pending |= line.currency != book.currency
            if not issue or issue == 'transfer':
                for key, amount in splits.items():
                    if key != INTERNAL:
                        amounts[key] += amount
    rows = {}
    for key, _, entries in GROUPS:
        rows[key] = None
        for direction, suffix in ((1, 'in'), (-1, 'out')):
            group = [code for code, _, sign in entries if sign == direction]
            for code in group:
                rows[code] = amounts[code] if direction > 0 else -amounts[code]
            rows[f'{key}_{suffix}_total'] = sum((rows[code] for code in group), ZERO)
        rows[f'{key}_net'] = rows[f'{key}_in_total'] - rows[f'{key}_out_total']
    net_cash = sum((rows[f'{key}_net'] for key, *_ in GROUPS), ZERO) + amounts[FX]
    exchange = None if foreign_pending and not amounts[FX] else amounts[FX]
    rows.update({FX: exchange, 'net_increase': net_cash, 'opening': opening, 'closing': closing})
    difference = closing - opening - net_cash
    return rows, issues, difference


def layout():
    for ordinal, (key, group, entries) in zip('一二三', GROUPS):
        yield key, f'{ordinal}、{group}产生的现金流量'
        for sign, suffix, text in [(1, 'in', '流入'), (-1, 'out', '流出')]:
            for code, label, direction in entries:
                if direction == sign:
                    yield code, label
            yield f'{key}_{suffix}_total', f'{group}现金{text}小计'
        yield f'{key}_net', f'{group}产生的现金流量净额'
    yield FX, '四、' + PROJECTS[FX]
    yield 'net_increase', '五、现金及现金等价物净增加额'
    yield 'opening', '加：期初现金及现金等价物余额'
    yield 'closing', '六、期末现金及现金等价物余额'
