from django.db.models import Exists, F, OuterRef, Q, Sum
from django.db.models.fields.json import KT

from .models import Account, Voucher, VoucherGenerationLog, VoucherLine
from .phase4 import ASSET_CODE
from .posting import ZERO
from .source_adapters import COST_SOURCES, ISSUE_RETURNS, SOURCES, source_rows
from .voucher_rules import QUALITY_AR, RECEIPTS, STOCK_RECEIPTS


MODULES = {'inventory': '库存', 'receivable': '应收', 'payable': '应付'}
OUTWORK = {'outwork', 'semi-outwork'}
ESTIMATES = {'estimate-red', 'estimate-renew'}
AMOUNT = F('allocated_amount')


def differences(book, period, module):
    # 已确认业务金额来自生成凭证时的来源分配，账面金额独立读取已过账分录。
    if module == 'inventory':
        sources = STOCK_RECEIPTS | COST_SOURCES.keys() | ISSUE_RETURNS.keys()
        rule_codes = sources | ESTIMATES | {'invoice'}
        amounts = {}
        for account in sorted(set(ASSET_CODE.values())):
            receipts = {code for code, asset in ASSET_CODE.items() if asset == account}
            issues = {code for code, asset in COST_SOURCES.items() if asset == account}
            returned = {code for code, issue in ISSUE_RETURNS.items() if issue in issues}
            amounts[account] = (
                Sum(AMOUNT, filter=Q(rule__code__in=receipts) | Q(rule__code__in=ESTIMATES, matched__rule__code__in=receipts), default=ZERO)
                - Sum(AMOUNT, filter=Q(rule__code__in=issues), default=ZERO)
                + Sum(AMOUNT, filter=Q(rule__code__in=returned), default=ZERO)
            )
    elif module == 'receivable':
        sources = {'delivery'} | QUALITY_AR
        rule_codes = sources | RECEIPTS | {'advance-apply', 'claim-payment'}
        amounts = {
            '1122': Sum(AMOUNT, filter=Q(rule__code='delivery'), default=ZERO) - Sum(
                AMOUNT, filter=Q(rule__code__in=QUALITY_AR | {'advance-apply'})
                | Q(rule__code__in=RECEIPTS, matched__isnull=False), default=ZERO,
            ),
            '2204': Sum('advance_amount', filter=Q(rule__code__in=RECEIPTS, matched__isnull=True), default=ZERO)
            - Sum(AMOUNT, filter=Q(rule__code='advance-apply'), default=ZERO),
        }
    else:
        sources = STOCK_RECEIPTS | OUTWORK
        rule_codes = sources | ESTIMATES | {'invoice'}
        amounts = {
            '220201': Sum(AMOUNT, filter=Q(rule__code__in=OUTWORK | {'invoice'}), default=ZERO),
            '220202': Sum(AMOUNT, filter=Q(rule__code__in=STOCK_RECEIPTS | ESTIMATES), default=ZERO)
            - Sum('estimate_cleared', filter=Q(rule__code='invoice'), default=ZERO),
        }

    start, end = book.opening_date, period.ends
    reversals = Voucher.objects.filter(
        reversed_from_id=OuterRef('voucher_id'), voucher_date__lte=end, status=Voucher.Status.POSTED,
        correction=Voucher.Correction.RED, voided_at__isnull=True,
    )
    confirmations = VoucherGenerationLog.objects.filter(
        voucher__book=book, voucher__voucher_date__lte=end, voucher__voided_at__isnull=True,
        voucher__is_history_reference=False, rule__code__in=rule_codes,
    ).filter(Q(is_active=True) | Q(voucher__status=Voucher.Status.POSTED)).exclude(Exists(reversals))
    lines = VoucherLine.objects.filter(
        voucher__book=book, voucher__voucher_date__lte=end, voucher__status=Voucher.Status.POSTED,
        voucher__voided_at__isnull=True, voucher__is_opening=False,
    )
    if start:
        confirmations = confirmations.filter(voucher__voucher_date__gte=start)
        lines = lines.filter(voucher__voucher_date__gte=start)
    expected = confirmations.aggregate(**{f'a{code}': expr for code, expr in amounts.items()})
    changed = confirmations.filter(source_values__has_key='finance_accounts').order_by().annotate(
        debit_account=KT('source_values__finance_accounts__debit'),
        credit_account=KT('source_values__finance_accounts__credit'),
    ).values('rule__code', 'matched__rule__code', 'debit_account', 'credit_account').annotate(
        amount=Sum('allocated_amount'), cleared=Sum('estimate_cleared'),
    )
    codes_by_id = {str(pk): code for pk, code in book.account_set.values_list('pk', 'code')}
    signs = {code: (1 if module in ('payable', 'receivable') and code != '1122' else -1)
             for code in amounts}
    for row in changed:
        rule, original = row['rule__code'], row['matched__rule__code']
        debit, credit, allocated = row['debit_account'], row['credit_account'], row['amount']
        if module == 'inventory':
            if rule in STOCK_RECEIPTS | ESTIMATES:
                transfers = [(ASSET_CODE[original if rule in ESTIMATES else rule], debit, allocated, -1)]
            elif rule in COST_SOURCES:
                transfers = [(COST_SOURCES[rule], credit, -allocated, -1)]
            elif rule in ISSUE_RETURNS:
                transfers = [(COST_SOURCES[ISSUE_RETURNS[rule]], credit, allocated, -1)]
            else:
                transfers = []
        elif module == 'receivable':
            moves_ar = rule in sources or rule == 'advance-apply' or (rule in RECEIPTS and original == 'delivery')
            transfers = [('1122', debit, allocated if rule == 'delivery' else -allocated, -1)] \
                if moves_ar else []
        else:
            if rule in STOCK_RECEIPTS | ESTIMATES:
                transfers = [('220202', credit, allocated, 1)]
            elif rule in OUTWORK:
                transfers = [('220201', credit, allocated, 1)]
            else:
                transfers = [('220202', debit, -row['cleared'], 1), ('220201', credit, allocated, 1)]
        for default, account_id, value, sign in transfers:
            target = codes_by_id.get(account_id, default)
            if target != default:
                expected[f'a{default}'] -= value
                expected[f'a{target}'] = expected.get(f'a{target}', ZERO) + value
                signs[target] = sign
    report_codes = list(signs)
    lines = lines.filter(account__code__in=report_codes)
    if module == 'inventory':
        # 现有到票凭证已保存财务确认的价差科目及金额，沿用这部分来源。
        invoice_ids = confirmations.filter(rule__code='invoice').values('voucher_id')
        variations = VoucherLine.objects.filter(
            voucher_id__in=invoice_ids, account__code__in=report_codes,
        ).order_by().values_list('account__code').annotate(net=Sum(F('debit') - F('credit')))
        for code, amount in variations:
            expected[f'a{code}'] += amount
    posted = dict(lines.order_by().values_list('account__code').annotate(net=Sum(F('debit') - F('credit'))))
    rows = []
    for pk, code, name in Account.objects.filter(book=book, code__in=report_codes).values_list('pk', 'code', 'name'):
        confirmed_amount = expected[f'a{code}']
        ledger_amount = posted.get(code, ZERO) * -signs[code] or ZERO
        rows.append({'account_id': pk, 'account_code': code, 'account_name': name, 'business_amount': f'{confirmed_amount:.2f}',
                     'ledger_amount': f'{ledger_amount:.2f}', 'difference': f'{confirmed_amount - ledger_amount:.2f}'})

    unconfirmed = []
    rules = dict(book.voucherrule_set.filter(code__in=sources, enabled=True).values_list('code', 'name'))
    for code in sorted(rules.keys() & SOURCES.keys()):
        spec = SOURCES[code]
        identity = 'source_line_pk' if spec.detail else 'source_pk'
        confirmed = confirmations.filter(source_model=spec.head, **{identity: OuterRef('pk')})
        count = source_rows(code, None).filter(
            fin_day__date__range=(max(start or period.starts, period.starts), end),
        ).exclude(Exists(confirmed)).count()
        if count:
            unconfirmed.append({'source': code, 'source_name': rules[code], 'count': count})
    return {'module': module, 'cutoff': end, 'rows': rows, 'unconfirmed': unconfirmed}
