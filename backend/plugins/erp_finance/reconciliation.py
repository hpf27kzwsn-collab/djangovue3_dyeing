from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Q, Sum
from django.db.models.fields.json import KT

from .models import Account, Voucher, VoucherGenerationLog, VoucherLine
from .phase4 import ASSET_CODE
from .posting import ZERO
from .source_adapters import COST_SOURCES, ISSUE_RETURNS, SOURCES, period_sources, source_rows
from .voucher_rules import PURCHASE_ESTIMATES, QUALITY_AR, RECEIPTS, STOCK_RECEIPTS


MODULES = {'inventory': '库存', 'receivable': '应收', 'payable': '应付'}
OUTWORK = {'outwork', 'semi-outwork'}
ESTIMATES = {'estimate-red', 'estimate-renew'}
PAYMENTS = {'bank-payment', 'cash-payment'}
AMOUNT = F('allocated_amount')


def monthly_amounts(period, mode, module):
    """按已确认的成本行核对本期发生额，保留本期补记以前月份的来源。"""
    from collections import defaultdict
    from .inventory_vouchers import Mapping, SKIP
    from .models import InventoryCostLine
    mapping=Mapping(period.book,period,mode)
    logs=VoucherGenerationLog.objects.filter(voucher__period=period,is_active=True,
        voucher__voided_at=None,inventory_line__isnull=False)
    lines=InventoryCostLine.objects.filter(Q(run__period=period,run__status='confirmed') |
        Q(pk__in=logs.values('inventory_line_id'))).exclude(purpose__in=SKIP).exclude(amount=0)
    generated=set(logs.values_list('inventory_line_id',flat=True))
    deferred=VoucherGenerationLog.objects.filter(inventory_line__run__period=period,is_active=True).exclude(
        voucher__period=period).values('inventory_line_id')
    amounts=defaultdict(lambda:ZERO)
    missing=0
    for row in lines.exclude(pk__in=deferred).iterator():
        if row.basis.get('internal'):
            continue
        if module=='payable' and row.purpose not in ('purchase','purchase_return','settle','adjust'):
            continue
        missing+=row.pk not in generated
        try:
            entries,_=mapping.build(row)
        except (ValidationError,Account.DoesNotExist):
            continue
        for entry in entries:
            code=entry['code']
            if module=='inventory' and (code.startswith(('14','50','51','64')) or code in mapping.custom.values() and not code.startswith('22')):
                amounts[code]+=entry.get('debit',ZERO)-entry.get('credit',ZERO)
            if module=='payable' and code in (mapping.codes['payable'],mapping.codes['estimate']):
                amounts[code]+=entry.get('credit',ZERO)-entry.get('debit',ZERO)
    if module=='inventory':
        for code in ('140301','140302','140303','1405','1406','500101'):
            amounts[code]+=ZERO
        for code,value in VoucherLine.objects.filter(voucher__period=period,account__code__startswith='5001',
            voucher__status='posted',voucher__generation_rows__rule__code__in=['overhead','payroll','outwork'],
            voucher__generation_rows__is_active=True).order_by().values_list('account__code').annotate(total=Sum('debit')):
            amounts[code]+=value
    return amounts,missing


def differences(book, period, module, request=None):
    from .inventory_mode import resolve_mode
    mode=resolve_mode(book,period.starts)
    monthly,missing=({},0)
    if mode and module!='receivable':
        monthly,missing=monthly_amounts(period,mode,module)
    # 已确认业务金额来自生成凭证时的来源分配，账面金额独立读取已过账分录。
    if module == 'inventory':
        sources = STOCK_RECEIPTS | COST_SOURCES.keys() | ISSUE_RETURNS.keys()
        rule_codes = sources | ESTIMATES | {'invoice', 'purchase-return', 'purchase-invoice-red'}
        amounts = {}
        for account in sorted(set(ASSET_CODE.values())):
            receipts = {code for code, asset in ASSET_CODE.items() if asset == account}
            issues = {code for code, asset in COST_SOURCES.items() if asset == account}
            returned = {code for code, issue in ISSUE_RETURNS.items() if issue in issues}
            amounts[account] = (
                Sum(AMOUNT, filter=Q(rule__code__in=receipts) | Q(rule__code__in=ESTIMATES, matched__rule__code__in=receipts), default=ZERO)
                - Sum(AMOUNT, filter=Q(rule__code__in=issues), default=ZERO)
                - Sum(AMOUNT, filter=Q(rule__code='purchase-return', matched__rule__code__in=receipts), default=ZERO)
                + Sum(AMOUNT, filter=Q(rule__code__in=returned), default=ZERO)
            )
    elif module == 'receivable':
        sources = {'delivery'} | QUALITY_AR
        rule_codes = sources | RECEIPTS | {'advance-apply', 'claim-payment', 'sales-invoice', 'delivery-return', 'receipt-refund'}
        amounts = {
            '1122': Sum(AMOUNT, filter=Q(rule__code__in={'delivery', 'sales-invoice'}), default=ZERO) - Sum(
                AMOUNT, filter=Q(rule__code__in=QUALITY_AR | {'advance-apply', 'delivery-return'})
                | Q(rule__code__in=RECEIPTS, matched__isnull=False), default=ZERO,
            ),
            '2204': Sum('advance_amount', filter=Q(rule__code__in=RECEIPTS, matched__isnull=True), default=ZERO)
            - Sum(AMOUNT, filter=Q(rule__code='advance-apply') |
                  Q(rule__code='receipt-refund', matched__isnull=False), default=ZERO),
        }
    else:
        sources = PURCHASE_ESTIMATES | OUTWORK
        rule_codes = sources | ESTIMATES | PAYMENTS | {'invoice', 'purchase-return', 'purchase-invoice-red', 'prepay-apply', 'payment-refund'}
        amounts = {
            '220201': Sum(AMOUNT, filter=Q(rule__code__in=OUTWORK | {'invoice'}), default=ZERO)
            - Sum(AMOUNT, filter=Q(rule__code__in=PAYMENTS | {'purchase-invoice-red', 'prepay-apply'},
                                    matched__isnull=False), default=ZERO),
            '220202': Sum(AMOUNT, filter=Q(rule__code__in=PURCHASE_ESTIMATES | ESTIMATES), default=ZERO)
            - Sum('estimate_cleared', filter=Q(rule__code__in={'invoice', 'purchase-return', 'purchase-invoice-red'}), default=ZERO),
            '1123': Sum('advance_amount', filter=Q(rule__code__in=PAYMENTS, matched__isnull=True), default=ZERO)
            - Sum(AMOUNT, filter=Q(rule__code='prepay-apply') |
                  Q(rule__code='payment-refund', matched__isnull=False), default=ZERO),
        }

    start, end = (period.starts if mode else book.opening_date), period.ends
    if mode and module=='inventory':
        sources,rule_codes,amounts=set(),set(),{}
    elif mode and module=='payable':
        sources=OUTWORK
    reversals = Voucher.objects.filter(
        reversed_from_id=OuterRef('voucher_id'), voucher_date__lte=end, status=Voucher.Status.POSTED,
        correction=Voucher.Correction.RED, voided_at__isnull=True,
    )
    confirmations = VoucherGenerationLog.objects.filter(
        voucher__book=book, voucher__voucher_date__lte=end, voucher__voided_at__isnull=True,
        voucher__is_history_reference=False, voucher__is_opening=False, rule__code__in=rule_codes,
    ).filter(Q(is_active=True) | Q(voucher__status=Voucher.Status.POSTED)).exclude(Exists(reversals))
    lines = VoucherLine.objects.filter(
        voucher__book=book, voucher__voucher_date__lte=end, voucher__status=Voucher.Status.POSTED,
        voucher__voided_at__isnull=True, voucher__is_opening=False,
    )
    if start:
        confirmations = confirmations.filter(voucher__voucher_date__gte=start)
        lines = lines.filter(voucher__voucher_date__gte=start)
    if mode:
        confirmations=confirmations.filter(inventory_line__isnull=True)
    expected = confirmations.aggregate(**{f'a{code}': expr for code, expr in amounts.items()}) if amounts else {}
    if module == 'receivable':
        from decimal import Decimal
        splits = confirmations.filter(source_values__has_key='advance_tax').values_list('source_values', flat=True)
        expected['a2204'] -= sum((Decimal(v['advance_tax']) for v in splits.iterator()), ZERO)
    changed = confirmations.filter(source_values__has_key='finance_accounts').order_by().annotate(
        debit_account=KT('source_values__finance_accounts__debit'),
        credit_account=KT('source_values__finance_accounts__credit'),
    ).values('rule__code', 'matched__rule__code', 'debit_account', 'credit_account').annotate(
        amount=Sum('allocated_amount'), cleared=Sum('estimate_cleared'),
    )
    codes_by_id = {str(pk): code for pk, code in book.account_set.values_list('pk', 'code')}
    signs = {code: (1 if module in ('payable', 'receivable') and code not in ('1122', '1123') else -1)
             for code in amounts}
    for row in changed:
        rule, original = row['rule__code'], row['matched__rule__code']
        debit, credit, allocated = row['debit_account'], row['credit_account'], row['amount']
        if module == 'inventory':
            if rule in STOCK_RECEIPTS | ESTIMATES:
                if rule in ESTIMATES and original not in ASSET_CODE:
                    continue
                transfers = [(ASSET_CODE[original if rule in ESTIMATES else rule], debit, allocated, -1)]
            elif rule in COST_SOURCES:
                transfers = [(COST_SOURCES[rule], credit, -allocated, -1)]
            elif rule in ISSUE_RETURNS:
                transfers = [(COST_SOURCES[ISSUE_RETURNS[rule]], credit, allocated, -1)]
            elif rule == 'purchase-return':
                transfers = [(ASSET_CODE[original], debit, -allocated, -1)]
            else:
                transfers = []
        elif module == 'receivable':
            moves_ar = (rule in sources | {'advance-apply', 'sales-invoice', 'delivery-return'}
                        or (rule in RECEIPTS and original == 'delivery'))
            transfers = [('1122', debit, allocated if rule in ('delivery', 'sales-invoice') else -allocated, -1)] \
                if moves_ar else []
        else:
            if rule in PURCHASE_ESTIMATES | ESTIMATES:
                transfers = [('220202', credit, allocated, 1)]
            elif rule in OUTWORK:
                transfers = [('220201', credit, allocated, 1)]
            elif rule in PAYMENTS | {'prepay-apply'}:
                transfers = [('220201', credit, -allocated, 1)]
            elif rule == 'purchase-invoice-red':
                transfers = [('220201', credit, -allocated, 1), ('220202', debit, -row['cleared'], 1)]
            elif rule == 'purchase-return':
                transfers = [('220202', credit, -row['cleared'], 1)]
            else:
                transfers = [('220202', debit, -row['cleared'], 1), ('220201', credit, allocated, 1)]
        for default, account_id, value, sign in transfers:
            target = codes_by_id.get(account_id, default)
            if target != default:
                expected[f'a{default}'] -= value
                expected[f'a{target}'] = expected.get(f'a{target}', ZERO) + value
                signs[target] = sign
    for code,amount in monthly.items():
        signs[code]=1 if module=='payable' else -1
        expected['a'+code]=expected.get('a'+code,ZERO)+amount
    report_codes = list(signs)
    lines = lines.filter(account__code__in=report_codes)
    if module == 'inventory' and not mode:
        # 现有到票凭证已保存财务确认的价差科目及金额，沿用这部分来源。
        invoice_ids = confirmations.filter(rule__code__in={'invoice', 'purchase-invoice-red'}).values('voucher_id')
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
        candidates = period_sources(source_rows(code, None), code, max(start or period.starts, period.starts), end)
        if code == 'delivery':
            dispatched = VoucherGenerationLog.objects.filter(
                voucher__book=book, rule__code='delivery-dispatch', is_active=True,
                source_pk=OuterRef('pk'), voucher__voucher_date__lte=end, voucher__voided_at=None)
            candidates = candidates.exclude(Exists(dispatched))
        count = candidates.exclude(Exists(confirmed)).count()
        if count:
            unconfirmed.append({'source': code, 'source_name': rules[code], 'count': count})
    result = {'module': module, 'cutoff': end, 'rows': rows, 'unconfirmed': unconfirmed}
    if mode:
        if missing:
            unconfirmed.append(dict(source='inventory-month',source_name='库存核算待处理',count=missing))
        if module=='receivable':
            from .trade_movements import pending_returns
            count=pending_returns(book,period=period).count()
            if count:
                unconfirmed.append(dict(source='delivery-return',source_name='实退待核实冲减',count=count))
        result['start']=period.starts
        return result
    if module == 'inventory':
        from .cost_control import material_balances
        result['materials'] = material_balances(book, period)
        result['finished_goods'] = finished_goods(book, start, end)
        from .trade_movements import completion_source, movement_payload

        done = VoucherGenerationLog.objects.filter(
            voucher__book=book, source_model=SOURCES['delivery'].detail, source_pk=OuterRef('pk'),
            rule__code__in=['delivery-cost', 'delivery-dispatch'], is_active=True, voucher__voucher_date__lte=end,
        )
        pending = source_rows('delivery', request).filter(
            fin_day__date__range=(max(start or period.starts, period.starts), end), old_yarn_category='本厂采购',
        ).exclude(Exists(done)).select_related('source_parent_1')
        result['finished_pending_count'] = pending.count()
        result['finished_pending'] = []
        for detail in pending.order_by('-fin_day', '-pk')[:25]:
            try:
                completion_source(book, movement_payload(detail), end)
            except ValidationError as exc:
                reason = ' '.join(exc.messages)
            else:
                reason = '已有完工来源，请核对可用重量及原成本。'
            result['finished_pending'].append({'number': detail.fin_number, 'line': detail.old_detail_no,
                                               'reason': reason})
    return result


def finished_goods(book, start, end):
    period_filter = Q(voucher__voucher_date__lte=end)
    if start:
        period_filter &= Q(voucher__voucher_date__gte=start)
    kinds = {'production-transfer': [('debit', 1)], 'delivery-cost': [('credit', -1)],
             'delivery-cost-return': [('debit', 1)], 'delivery-dispatch': [('debit', 1), ('credit', -1)],
             'delivery-dispatch-return': [('debit', 1), ('credit', -1)]}
    reversals = Voucher.objects.filter(reversed_from_id=OuterRef('voucher_id'), voucher_date__lte=end,
                                       status=Voucher.Status.POSTED, correction=Voucher.Correction.RED,
                                       voided_at__isnull=True)
    movements = VoucherGenerationLog.objects.filter(
        period_filter, voucher__book=book, voucher__is_history_reference=False, voucher__voided_at__isnull=True,
        voucher__is_opening=False, rule__code__in=kinds, source_values__has_key='finance_aux',
    ).exclude(Exists(reversals)).filter(Q(is_active=True) | Q(voucher__status=Voucher.Status.POSTED))
    amounts = {}
    openings = VoucherGenerationLog.objects.filter(
        voucher__book=book, voucher__is_opening=True, voucher__voucher_date__lte=end, is_active=True,
        rule__code__in=['production-transfer', 'delivery-dispatch'], voucher__voided_at=None)
    for record in openings.select_related('openingsource__line'):
        line = record.openingsource.line
        amounts.setdefault((line.account_id, line.aux_key), [ZERO, ZERO])[1] += record.allocated_quantity
    for move in movements.values('rule__code', 'source_values', 'allocated_amount', 'allocated_quantity'):
        values = move['source_values']
        for side, sign in kinds[move['rule__code']]:
            key = values['finance_accounts'][side], '|'.join(map(str, values['finance_aux'][side]))
            total = amounts.setdefault(key, [ZERO, ZERO])
            total[0] += move['allocated_amount'] * sign
            total[1] += move['allocated_quantity'] * sign
    accounts = dict(book.account_set.filter(
        Q(code__startswith='1405') | Q(code__startswith='1406')).values_list('id', 'code'))
    ledger = VoucherLine.objects.filter(period_filter | Q(voucher__is_opening=True, voucher__voucher_date__lte=end),
        account_id__in=accounts, voucher__status=Voucher.Status.POSTED, voucher__voided_at__isnull=True)
    opening, posted = {}, {}
    for account, key, initial, amount in ledger.order_by().values_list('account_id', 'aux_key', 'voucher__is_opening'
        ).annotate(net=Sum(F('debit') - F('credit'))):
        (opening if initial else posted)[account, key] = amount
    return [{'account_id': account, 'account_code': accounts[account], 'aux_key': key,
             'quantity': str(amounts.get((account, key), [ZERO, ZERO])[1]),
             'opening_amount': f'{opening.get((account, key), ZERO):.2f}',
             'business_amount': f'{amounts.get((account, key), [ZERO])[0] + opening.get((account, key), ZERO):.2f}',
             'ledger_amount': f'{posted.get((account, key), ZERO) + opening.get((account, key), ZERO):.2f}',
             'difference': f'{amounts.get((account, key), [ZERO])[0] - posted.get((account, key), ZERO):.2f}'}
            for account, key in sorted(amounts.keys() | opening.keys() | posted.keys())]
