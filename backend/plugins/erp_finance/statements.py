from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from itertools import zip_longest

from django.db.models import Case, CharField, F, Q, Sum, Value, When
from django.shortcuts import get_object_or_404

from plugins.erp_base.models import BusinessAction

from .models import AccountingPeriod, AccountPeriodBalance, AuxItem, VoucherLine
from .posting import ZERO
from .configuration import effective


STATEMENTS = {'balance-sheet-2019': '资产负债表（2019）', 'income-statement-2019': '利润表（2019）'}
INCOME_SPANS = {'month': '单月', 'quarter': '季度', 'ytd': '本年累计', 'year': '全年'}

# 财会〔2019〕6号附件2的项目顺序。编码按随账套提供的科目树读取。
ASSETS = """
current|流动资产：
cash|货币资金|1001 1002 1012
trading|交易性金融资产|1101
derivative|衍生金融资产
notes|应收票据|1121
ar|应收账款
receivable_financing|应收款项融资
prepaid|预付款项
other_ar|其他应收款|1131 1132 1221 123102
inventory|存货|1401 1402 1403 1404 1405 1406 1407 1408 1411 1471 5001 5101 5201
contract_asset|合同资产
held|持有待售资产|1481 1482
due_asset|一年内到期的非流动资产
other_current|其他流动资产|1412 1465 1466 1467 1468
current_total|流动资产合计
non_current|非流动资产：
debt|债权投资|1501 1502
other_debt|其他债权投资|1503
long_ar|长期应收款|1531 1532
equity_investment|长期股权投资|1511 1512
equity_tools|其他权益工具投资|1504
other_financial|其他非流动金融资产
real_estate|投资性房地产|1521
fixed|固定资产|1601 1602 1603 1606
construction|在建工程|1604 1605
biological|生产性生物资产|1621 1622
oil|油气资产
right_of_use|使用权资产|1607 1608 1609
intangible|无形资产|1701 1702 1703
development|开发支出|530102
goodwill|商誉|1711
deferred_expenses|长期待摊费用|1801
deferred_tax|递延所得税资产|1811
other_non_current|其他非流动资产
non_current_total|非流动资产合计
"""

LIABILITIES = """
current|流动负债：
loans|短期借款|2001
trading|交易性金融负债|2101
derivative|衍生金融负债
notes|应付票据|2201
ap|应付账款
advances|预收款项
contract_liability|合同负债
payroll|应付职工薪酬|2211
tax|应交税费|2221
other_payables|其他应付款|2231 2232 2241
held|持有待售负债|2245
due_liability|一年内到期的非流动负债
other_current|其他流动负债
current_total|流动负债合计
non_current|非流动负债：
long_loans|长期借款|2501
bonds|应付债券|2502
bond_preferred|其中：优先股|250201
bond_perpetual|永续债|250202
lease|租赁负债|2601
long_ap|长期应付款|2701 2702 2711
estimated|预计负债|2801
deferred_income|递延收益|2401
deferred_tax|递延所得税负债|2901
other_non_current|其他非流动负债
non_current_total|非流动负债合计
liabilities_total|负债合计
equity|所有者权益（或股东权益）：
capital|实收资本（或股本）|4001
equity_tools|其他权益工具|4401
equity_preferred|其中：优先股|440101
equity_perpetual|永续债|440102
capital_surplus|资本公积|4002
treasury|减：库存股|4201
oci|其他综合收益|4003
reserve|专项储备|4301
retained_reserve|盈余公积|4101
undistributed|未分配利润
equity_total|所有者权益（或股东权益）合计
"""

INCOME = """
revenue|一、营业收入|6001 6051
cost|减：营业成本|6401 6402
tax_expense|税金及附加|6403
selling|销售费用|6601
administration|管理费用|6602
research|研发费用|660219
finance|财务费用|6603
interest_expense|其中：利息费用|660302
interest_income|利息收入|660304
subsidy|加：其他收益|6115
investment|投资收益（损失以“-”号填列）|6111
joint_investment|其中：对联营企业和合营企业的投资收益
derecognition|以摊余成本计量的金融资产终止确认收益（损失以“-”号填列）
hedge|净敞口套期收益（损失以“-”号填列）|6118
fair_value|公允价值变动收益（损失以“-”号填列）|6101
credit_loss|信用减值损失（损失以“-”号填列）|6702
asset_loss|资产减值损失（损失以“-”号填列）|6701
disposal|资产处置收益（损失以“-”号填列）|6117
operating|二、营业利润（亏损以“-”号填列）
other_income|加：营业外收入|6301
other_expense|减：营业外支出|6711
before_tax|三、利润总额（亏损总额以“-”号填列）
income_tax|减：所得税费用|6801
net|四、净利润（净亏损以“-”号填列）
continuing|（一）持续经营净利润（净亏损以“-”号填列）
discontinued|（二）终止经营净利润（净亏损以“-”号填列）
oci|五、其他综合收益的税后净额|4003
oci_permanent|（一）不能重分类进损益的其他综合收益
defined_benefit|1．重新计量设定受益计划变动额
equity_permanent|2．权益法下不能转损益的其他综合收益
equity_fair_value|3．其他权益工具投资公允价值变动
credit_risk|4．企业自身信用风险公允价值变动
permanent_gap|……
oci_reclassified|（二）将重分类进损益的其他综合收益
equity_reclassified|1．权益法下可转损益的其他综合收益
debt_fair_value|2．其他债权投资公允价值变动
reclassification|3．金融资产重分类计入其他综合收益的金额
debt_provision|4．其他债权投资信用减值准备|400301
cash_hedge|5．现金流量套期储备|400302
exchange|6．外币财务报表折算差额
reclassified_gap|……
comprehensive|六、综合收益总额
eps|七、每股收益：
basic_eps|（一）基本每股收益
diluted_eps|（二）稀释每股收益
"""


def definitions(text):
    return [(key, label, codes[0].split() if codes else [])
            for line in text.strip().splitlines() for key, label, *codes in [line.split('|')]]


ASSET_ROWS = definitions(ASSETS)
LIABILITY_ROWS = definitions(LIABILITIES)
INCOME_ROWS = definitions(INCOME)
BALANCE_COLUMNS = [
    ('asset', '资产'), ('asset_row', '行次'), ('asset_current', '期末余额'), ('asset_prior', '上年年末余额'),
    ('liability', '负债和所有者权益（或股东权益）'), ('liability_row', '行次'),
    ('liability_current', '期末余额'), ('liability_prior', '上年年末余额'),
]
INCOME_COLUMNS = [('item', '项目'), ('line_number', '行次'), ('current_amount', '本期金额'), ('prior_amount', '上期金额')]
STATEMENT_MONEY = {key for key, _ in BALANCE_COLUMNS + INCOME_COLUMNS if key.endswith(('_amount', '_current', '_prior'))}


def net_total(amounts, *codes):
    return sum((amount for code, amount in amounts.items() if code.startswith(codes)), ZERO) if codes else ZERO


def account_family(book):
    return {pk: (code, parent) for pk, code, parent in book.account_set.values_list('id', 'code', 'parent_id')}


def term_codes(family, term):
    ids = {term['account']}
    if term['children']:
        while children := {pk for pk, (_, parent) in family.items() if parent in ids} - ids:
            ids.update(children)
    return {family[pk][0] for pk in ids}


def map_totals(amounts, layout, sign, overrides, family):
    values = {}
    for key, _, codes in layout:
        if key not in overrides:
            values[key] = sign * net_total(amounts, *codes)
            continue
        total = ZERO
        for term in overrides[key]:
            for code in term_codes(family, term):
                amount = amounts.get(code, ZERO)
                mode = term['mode']
                if mode == 'debit':
                    amount = max(amount, ZERO)
                elif mode == 'credit':
                    amount = max(-amount, ZERO)
                else:
                    amount *= sign
                total += term['sign'] * amount
        values[key] = total
    return values


REPORT_LAYOUTS = {'assets': ASSET_ROWS, 'liabilities': LIABILITY_ROWS, 'income': INCOME_ROWS}
RECLASSIFICATION = [
    ('customer', '客户往来 → 应收账款／预收款项', ['1122', '2203']),
    ('supplier', '供应商往来 → 预付款项／应付账款', ['1123', '2202']),
    ('ar_allowance', '应收账款准备科目', ['123101']),
    ('contract_asset', '直接列入合同资产的科目', ['1462', '1463']),
    ('contract_net', '按项目重分类的合同科目', ['1464']),
    ('contract_liability', '直接列入合同负债的科目', ['2204']),
    ('derivative', '按余额方向重分类的衍生工具科目', ['3101', '3201', '3202']),
]
RECLASS_PREFIXES = {role: tuple(codes) for role, _, codes in RECLASSIFICATION}
CALCULATED = {
    'assets': {'current', 'non_current', 'current_total', 'non_current_total', 'ar', 'prepaid',
               'contract_asset', 'derivative'},
    'liabilities': {'current', 'non_current', 'equity', 'current_total', 'non_current_total', 'liabilities_total',
                    'equity_total', 'undistributed', 'ap', 'advances', 'contract_liability', 'derivative'},
    'income': {'operating', 'before_tax', 'net', 'continuing', 'oci_reclassified', 'comprehensive',
               'eps', 'basic_eps', 'diluted_eps', 'permanent_gap', 'reclassified_gap'},
}


def editable_rows():
    rows = {group: [(key, label, codes) for key, label, codes in layout if key not in CALCULATED[group]]
            for group, layout in REPORT_LAYOUTS.items()}
    return {**rows, 'reclassification': RECLASSIFICATION}


def balance_amounts(book, year, month, settings=None, *, include_unposted=False):
    if settings is None:
        settings = effective(book, date(year, month, 1)).get('reports', {})
    span = Q(period__year__lt=year) | Q(period__year=year, period__month__lte=month)
    amounts = defaultdict(lambda: ZERO)
    family = account_family(book)
    reclassified = settings.get('reclassification', {})
    scope = {role: {code for term in terms for code in term_codes(family, term)}
             for role, terms in reclassified.items()}
    def in_scope(role, code):
        if role in scope:
            return code in scope[role]
        return code.startswith(RECLASS_PREFIXES[role])

    def reclass_amount(role):
        return sum((net for code, net in amounts.items() if in_scope(role, code)), ZERO)

    # Only party and contract reclassification needs an auxiliary breakdown.
    # Sum material and work-order combinations in the database.
    detailed = [pk for pk, (code, _) in family.items()
                if any(in_scope(role, code) for role in ('customer', 'supplier', 'contract_net'))]

    def grouped_amounts(rows):
        return rows.order_by().values('account__code', dimension=Case(
            When(account_id__in=detailed, then=F('aux_key')),
            default=Value(''), output_field=CharField(),
        )).annotate(net=Sum(F('debit') - F('credit')))

    grouped = list(grouped_amounts(AccountPeriodBalance.objects.filter(span, book=book)))
    if include_unposted:
        grouped.extend(grouped_amounts(VoucherLine.objects.filter(
            voucher__book=book, voucher__voucher_date__lte=date(year, month, monthrange(year, month)[1]),
            voucher__status__in=('draft', 'audited'), voucher__voided_at__isnull=True,
            voucher__is_history_reference=False,
        )))
    item_map = dict(AuxItem.objects.filter(category__book=book, category__code__in=['customer', 'supplier', 'project']).values_list(
        'pk', 'category__code',
    ))
    party = defaultdict(lambda: ZERO)
    contracts = defaultdict(lambda: ZERO)
    missing_project = defaultdict(lambda: ZERO)
    for row in grouped:
        code, net = row['account__code'], row['net']
        amounts[code] += net
        items = {item_map[int(part)]: int(part) for part in row['dimension'].split('|') if part and int(part) in item_map}
        for role in ('customer', 'supplier'):
            if in_scope(role, code):
                item = items.get(role)
                # 保留按科目组和客商重分类的现行口径。
                root = code[:4]
                party[role, root, item if item is not None else code] += net
        if in_scope('contract_net', code):
            if project := items.get('project'):
                contracts[project] += net
            else:
                missing_project[code] += net
    assets = map_totals(amounts, ASSET_ROWS, 1, settings.get('assets', {}), family)
    liabilities = map_totals(amounts, LIABILITY_ROWS, -1, settings.get('liabilities', {}), family)
    assets['ar'] = sum((n for (role, _, _), n in party.items() if role == 'customer' and n > 0), ZERO)
    assets['ar'] += reclass_amount('ar_allowance')
    assets['prepaid'] = sum((n for (role, _, _), n in party.items() if role == 'supplier' and n > 0), ZERO)
    liabilities['ap'] = -sum((n for (role, _, _), n in party.items() if role == 'supplier' and n < 0), ZERO)
    liabilities['advances'] = -sum((n for (role, _, _), n in party.items() if role == 'customer' and n < 0), ZERO)
    assets['contract_asset'] = reclass_amount('contract_asset') + sum((max(n, ZERO) for n in contracts.values()), ZERO)
    liabilities['contract_liability'] = -reclass_amount('contract_liability') + sum((max(-n, ZERO) for n in contracts.values()), ZERO)
    derivative = reclass_amount('derivative')
    assets['derivative'], liabilities['derivative'] = max(derivative, ZERO), max(-derivative, ZERO)
    liabilities['undistributed'] = -net_total(amounts, '4103', '4104', '6', '530101')
    liabilities['treasury'] = -liabilities['treasury']

    summarize_balance(assets, liabilities)
    classified = {prefix for group in ('assets', 'liabilities') for key, _, codes in REPORT_LAYOUTS[group]
                  if key not in settings.get(group, {}) for prefix in codes}
    assigned = {code for group in ('assets', 'liabilities') for terms in settings.get(group, {}).values()
                for term in terms for code in term_codes(family, term)}
    assigned.update(code for code in amounts if any(in_scope(role, code) for role, _, _ in RECLASSIFICATION))
    classified.update(('4103', '4104', '6', '530101'))
    unmapped = [code for code, balance in amounts.items()
                if balance and code not in assigned and not code.startswith(tuple(classified))]
    return assets, liabilities, unmapped, bool(grouped), missing_project


def summarize_balance(a, l):
    for keys, values in ((ASSET_ROWS, a), (LIABILITY_ROWS, l)):
        category = None
        for key, _, _ in keys:
            if key in ('current', 'non_current', 'equity'):
                category = key
                values[category] = None
                accumulator = ZERO
            elif key == category + '_total':
                values[key] = accumulator
            elif key not in ('liabilities_total', 'treasury', 'bond_preferred', 'bond_perpetual',
                             'equity_preferred', 'equity_perpetual'):
                accumulator += values[key]
            elif key == 'treasury':
                accumulator -= values[key]
    l['liabilities_total'] = l['current_total'] + l['non_current_total']
    a['total'] = a['current_total'] + a['non_current_total']
    l['total'] = l['liabilities_total'] + l['equity_total']


def balance_sheet(book, period, *, include_unposted=False):
    current, liability, unmapped, _, missing = balance_amounts(
        book, period.year, period.month, include_unposted=include_unposted,
    )
    prior, liability_prior, prior_unmapped, available, prior_missing = balance_amounts(book, period.year - 1, 12)
    layout_left = ASSET_ROWS + [(None, None, [])] * (len(LIABILITY_ROWS) - len(ASSET_ROWS))
    paired = zip_longest(layout_left + [('total', '资产总计', [])],
                         LIABILITY_ROWS + [('total', '负债和所有者权益（或股东权益）总计', [])])
    rows = [
        {'asset': left[1], 'asset_row': None, 'asset_current': current.get(left[0]),
         'asset_prior': prior.get(left[0]) if available else None,
         'liability': right[1], 'liability_row': None, 'liability_current': liability.get(right[0]),
         'liability_prior': liability_prior.get(right[0]) if available else None}
        for left, right in paired
    ]
    return BALANCE_COLUMNS, rows, {
        'is_balanced': current['total'] == liability['total'],
        'comparison_balanced': (prior['total'] == liability_prior['total']) if available else None,
        'unmapped_accounts': sorted(set(unmapped) | set(prior_unmapped)),
        'comparison_available': available,
        'period_label': period.ends.isoformat(),
        'comparison_label': f'{period.year - 1:04d}-12-31' if period.year > 1 else None,
        'warnings': [
            f'{label} {code} 缺少项目，待核对净额 {net:.2f}'
            for label, amounts in (('期末', missing), ('上年年末', prior_missing))
            for code, net in sorted(amounts.items())
        ],
    }


def income_amounts(book, start, end, imported_date, settings=None, *, include_unposted=False):
    if settings is None:
        settings = effective(book, end).get('reports', {})
    states = Q(voucher__status='posted')
    if include_unposted:
        states |= Q(voucher__status__in=('draft', 'audited'), voucher__is_history_reference=False)
    groups = VoucherLine.objects.filter(
        states, voucher__book=book, voucher__voucher_date__range=(start, end),
        voucher__voided_at__isnull=True, voucher__is_closing_pnl=False,
    ).exclude(
        voucher__correction='red', voucher__reversed_from__is_closing_pnl=True,
    ).filter(
        Q(voucher__is_opening=False) | Q(voucher__is_opening=True, voucher__voucher_date=imported_date)
    ).order_by().values('account__code').annotate(net=Sum(F('debit') - F('credit')))
    amounts = {row['account__code']: row['net'] for row in groups}
    overrides = settings.get('income', {})
    expenses = {'cost', 'tax_expense', 'selling', 'administration', 'research', 'finance', 'interest_expense',
                'other_expense', 'income_tax'}
    family = account_family(book) if overrides else {}
    mapped = map_totals(amounts, [row for row in INCOME_ROWS if row[0] not in expenses], -1, overrides, family)
    mapped.update(map_totals(amounts, [row for row in INCOME_ROWS if row[0] in expenses], 1, overrides, family))
    if 'administration' not in overrides:
        mapped['administration'] -= net_total(amounts, '660219')
    if 'research' not in overrides:
        mapped['research'] += net_total(amounts, '530101')
    mapped['operating'] = sum((mapped[k] for k in ('revenue', 'subsidy', 'investment', 'hedge', 'fair_value',
                               'credit_loss', 'asset_loss', 'disposal')), ZERO) - sum(
        (mapped[k] for k in ('cost', 'tax_expense', 'selling', 'administration', 'research', 'finance')), ZERO)
    mapped['before_tax'] = mapped['operating'] + mapped['other_income'] - mapped['other_expense']
    mapped['net'] = mapped['before_tax'] - mapped['income_tax']
    mapped['continuing'] = mapped['net']
    mapped['oci_reclassified'] = mapped['debt_provision'] + mapped['cash_hedge']
    mapped['comprehensive'] = mapped['net'] + mapped['oci']
    for key in ('eps', 'basic_eps', 'diluted_eps', 'permanent_gap', 'reclassified_gap'):
        mapped[key] = None
    return mapped


def income_range(year, month, span):
    if span == 'year':
        first, last = 1, 12
    elif span == 'quarter':
        first = (month - 1) // 3 * 3 + 1
        last = first + 2
    else:
        first, last = (1 if span == 'ytd' else month), month
    return date(year, first, 1), date(year, last, monthrange(year, last)[1])


def income_statement(book, period, comparison_id, span='month', *, include_unposted=False):
    current_range = income_range(period.year, period.month, span)
    if comparison_id and span == 'month':
        comparison = get_object_or_404(AccountingPeriod, book=book, pk=comparison_id)
        prior_range = comparison.starts, comparison.ends
    elif span == 'month' and period.starts > date.min:
        previous = period.starts - timedelta(days=1)
        prior_range = income_range(previous.year, previous.month, span)
    else:
        prior_range = income_range(period.year - 1, period.month, span) if period.year > 1 else None

    def amounts(interval, *, comparison=False):
        if interval is None:
            return {}, '缺少可比期间数据。'
        start, end = interval
        imported_date = None
        if book.opening_date and start < book.opening_date:
            if (span not in ('ytd', 'year') or start.year != book.opening_date.year or end < book.opening_date
                    or not BusinessAction.objects.filter(
                        entity=AccountingPeriod._meta.label, action='opening_enabled', object_id__in=book.accountingperiod_set.filter(
                            year=book.opening_date.year, month=book.opening_date.month,
                        ), after__ytd_profit_verified=True,
                    ).exists()):
                return {}, '期间覆盖切换前账务，缺少可核实的实际损益或月份分布。'
            imported_date = book.opening_date - timedelta(days=1)
        if comparison:
            first = max(start, book.opening_date or start)
            months = (end.year - first.year) * 12 + end.month - first.month + 1
            if book.accountingperiod_set.filter(year=end.year, month__range=(first.month, end.month)).count() < months:
                return {}, '缺少可比期间数据。'
        return income_amounts(book, start, end, imported_date, include_unposted=include_unposted and not comparison), None

    current, current_issue = amounts(current_range)
    prior, prior_issue = amounts(prior_range, comparison=True)
    rows = [{'item': label, 'line_number': None, 'current_amount': current.get(key),
             'prior_amount': prior.get(key)} for key, label, _ in INCOME_ROWS]
    return INCOME_COLUMNS, rows, {
        'comparison_available': prior_issue is None,
        'comparison_period': prior_range[0].strftime('%Y-%m') if prior_range and span == 'month' else None,
        'period_label': f'{current_range[0]} 至 {current_range[1]}',
        'comparison_label': f'{prior_range[0]} 至 {prior_range[1]}' if prior_range else None,
        'warnings': [f'{label} {issue}' for label, issue in (('本期', current_issue), ('上期', prior_issue)) if issue],
    }
