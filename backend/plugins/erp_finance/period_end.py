from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from plugins.erp_base.models import BusinessAction

from . import cash_reports, cashbook, configuration as config, generation, posting
from .models import Account, AccountPeriodBalance, AccountingPeriod, CashBankJournal, Voucher, VoucherGenerationLog, VoucherWord
from .phase4 import incomplete_estimates
from .source_adapters import SOURCES, pending_rows, period_sources


ZERO = posting.ZERO


def period_log(period, actor, action, before, after, reason=''):
    BusinessAction.objects.create(entity=period._meta.label, object_id=period.pk, action=action,
                                  creator=actor, modifier=actor, reason=reason, before=before, after=after)


def opening_lines(rows, group):
    lines = []
    for row in rows:
        debit, credit = (row.get(f'{group}_{side}', ZERO) for side in ('debit', 'credit'))
        if group == 'prior' and debit and credit:
            raise ValidationError('上年年末余额不可在同一组合同时填借贷。')
        for side, amount in (('debit', debit), ('credit', credit)):
            qty = row.get(f'{group}_{side}_qty', ZERO)
            if qty and not amount:
                raise ValidationError('录入期初数量时，请一并提供该方向的金额。')
            if amount:
                lines.append({'account': row['account'], side: amount, 'quantity': qty, 'aux_items': row['aux_items']})
    debit = sum((line.get('debit', ZERO) for line in lines), ZERO)
    credit = sum((line.get('credit', ZERO) for line in lines), ZERO)
    if debit != credit or (lines and len(lines) < 2):
        raise ValidationError('上年年末余额和切换前本年累计须分别借贷相等。')
    return lines, {'debit': debit, 'credit': credit}


def opening_post(book, period, word, lines, actor, summary):
    voucher = posting.save_draft(book.pk, actor, {
        'period': period.pk, 'voucher_word': word.pk, 'voucher_date': period.ends,
        'summary': summary, 'attachment_count': 0, 'lines': lines,
    })
    posting.apply_balance(voucher, posting.balanced(voucher), 1)
    voucher.is_opening = True
    voucher.is_readonly_source = True
    voucher.status = Voucher.Status.POSTED
    voucher.poster = actor
    voucher.posted_at = timezone.now()
    voucher.voucher_no = 1
    voucher.save()
    posting.log(voucher, 'opening_import', actor, {}, summary)


@transaction.atomic
def import_opening(book_id, actor, data):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    word = VoucherWord.objects.get(book=book, pk=data['voucher_word'])
    if period.year < 2:
        raise ValidationError('启用期间需要可用的上年日期。')
    vouchers = Voucher.objects.filter(book=book)
    if book.opening_date or vouchers.filter(Q(voucher_no__isnull=False) | Q(status=Voucher.Status.POSTED)).exists():
        raise ValidationError('已有启用期初或正式过账记录，不能重复导入期初。')
    prior_drafts = vouchers.filter(voucher_date__lt=period.starts, voided_at__isnull=True).exclude(status=Voucher.Status.POSTED)
    if prior_drafts.filter(is_readonly_source=False).exists():
        raise ValidationError('请先处理启用日前的手工凭证。')
    if CashBankJournal.objects.filter(cash_account__book=book).exists():
        raise ValidationError('已有资金流水，不能重复导入期初。')
    keys = {(row['account'], tuple(sorted(row['aux_items']))) for row in data['rows']}
    if len(keys) != len(data['rows']):
        raise ValidationError('期初表的科目与核算项目组合重复。')
    prior, prior_totals = opening_lines(data['rows'], 'prior')
    ytd, ytd_totals = opening_lines(data['rows'], 'ytd')
    if period.month == 1 and ytd:
        raise ValidationError('一月启用无需填写切换前本年累计。')
    totals = {'prior': prior_totals, 'ytd': ytd_totals}
    for lines in (prior, ytd):
        posting.validated_lines(Voucher(book=book, period=period, summary='期初导入'), lines)
    if data['trial']:
        return {'trial': True, **totals}
    previous = period.starts - timedelta(days=1)
    for year, month, lines, title in [
        (period.year - 1, 12, prior, '期初导入：上年年末余额'),
        (previous.year, previous.month, ytd, '期初导入：切换前本年累计'),
    ]:
        if not lines:
            continue
        imported, _ = AccountingPeriod.objects.get_or_create(book=book, year=year, month=month)
        opening_post(book, imported, word, lines, actor, title)
        for fund in cashbook.accounts(book):
            cashbook.import_ledger(book.pk, fund.pk, imported.pk, actor)
        imported.is_closed = True
        imported.save(update_fields=['is_closed', 'update_datetime'])
    book.opening_date = period.starts
    book.save(update_fields=['opening_date', 'update_datetime'])
    prior_drafts.update(is_history_reference=True)
    period_log(period, actor, 'opening_enabled', {}, {
        'opening_date': period.starts.isoformat(), 'ytd_profit_verified': data.get('ytd_profit_verified', False),
    })
    return {'trial': False, **totals}


def pnl_rows(period):
    return AccountPeriodBalance.objects.filter(period=period).filter(
        (Q(account__code__startswith='6') & ~Q(account__code__startswith='6901')) | Q(account__code__startswith='530101'),
    ).exclude(debit=F('credit')).order_by('account_id', 'currency', 'aux_key')


@transaction.atomic
def transfer_profit(book_id, actor, data):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    existing = Voucher.objects.filter(book=book, period=period, is_closing_pnl=True, voided_at__isnull=True).exclude(
        generation_rows__rule__code='year-profit',
    )
    draft = existing.exclude(status=Voucher.Status.POSTED).first()
    if draft:
        return draft
    lines = []
    profit_totals = {'debit': ZERO, 'credit': ZERO}
    for balance in pnl_rows(period).select_related('account'):
        if balance.currency != book.currency:
            raise ValidationError('存在外币损益余额，请先按已核实汇率完成手工结转。')
        net = balance.debit - balance.credit
        line = {'account': balance.account_id,
                'aux_items': [int(value) for value in balance.aux_key.split('|') if value]}
        if balance.account.direction == 'D':
            line['credit'] = net
            profit_totals['debit'] += net
        else:
            line['debit'] = -net
            profit_totals['credit'] -= net
        lines.append(line)
    if not lines:
        return existing.order_by('-pk').first()
    if any(profit_totals.values()):
        equity = config.mechanism_account(book, config.effective(book, period.starts), 'profit')
        lines.extend({'account': equity.pk, side: amount} for side, amount in profit_totals.items() if amount)
    voucher = posting.save_draft(book.pk, actor, {
        **data, 'voucher_date': period.ends, 'attachment_count': 0, 'summary': '期末结转损益', 'lines': lines,
    })
    voucher.is_readonly_source = True
    voucher.is_closing_pnl = True
    voucher.save(update_fields=['is_readonly_source', 'is_closing_pnl', 'update_datetime'])
    posting.log(voucher, 'pnl_transfer_created', actor, {})
    return voucher


def year_profit_balances(book, period):
    balances = AccountPeriodBalance.objects.filter(book=book, account__code__startswith='4103').filter(
        Q(period__year__lt=period.year) | Q(period__year=period.year, period__month__lte=period.month),
    ).order_by().values('account_id', 'currency', 'aux_key').annotate(net=Sum(F('credit') - F('debit'))).exclude(net=ZERO)
    result = {}
    for balance in balances:
        if balance['currency'] != book.currency:
            raise ValidationError('存在外币本年利润余额，请先完成手工结转。')
        result[balance['account_id'], balance['aux_key']] = balance['net']
    return result


@transaction.atomic
def transfer_year_profit(book_id, actor, data):
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    if period.month != 12:
        raise ValidationError('本年利润转入未分配利润应在十二月办理。')
    if pnl_rows(period).exists():
        raise ValidationError('请先将十二月损益结转并过账。')
    if draft := Voucher.objects.filter(
        book=book, period=period, voided_at__isnull=True, generation_rows__rule__code='year-profit',
    ).exclude(status=Voucher.Status.POSTED).first():
        return draft
    balances = year_profit_balances(book, period)
    if not balances:
        return None
    lines = [
        {'account': account_id, 'debit' if amount > ZERO else 'credit': abs(amount),
         'aux_items': [int(value) for value in key.split('|') if value]}
        for (account_id, key), amount in sorted(balances.items())
    ]
    retained = config.mechanism_account(book, config.effective(book, period.starts), 'retained')
    net = sum(balances.values(), ZERO)
    if net:
        lines.append({'account': retained.pk, 'credit' if net > ZERO else 'debit': abs(net)})
    from .phase4 import mechanism
    previous = VoucherGenerationLog.objects.filter(voucher__period=period, rule__code='year-profit').count()
    voucher = mechanism(book, period, data['voucher_word'], actor, 'year-profit', '年末本年利润转入未分配利润', lines, [{
        'idempotency_key': f'{book.pk}:year-profit:{period.pk}:{previous}',
        'business_reference': str(period.year), 'allocated_amount': net,
    }])
    voucher.is_closing_pnl = True
    voucher.save(update_fields=['is_closing_pnl', 'update_datetime'])
    return voucher


@transaction.atomic
def inventory(book_id, actor, data):
    from .models import ValuationRun
    book = posting.lock_book(book_id)
    period = posting.lock_period(book, data['period'])
    closed = data['closed']
    if period.inventory_closed != closed:
        if not closed:
            posting.check_later_periods(book, period)
            from .models import InventoryCostRun
            if InventoryCostRun.objects.filter(period=period, status='confirmed').exists():
                raise ValidationError('请先显式撤销本期计价确认。')
            if ValuationRun.objects.filter(period=period, confirmed=True).exists():
                raise ValidationError('请先按依赖顺序撤销已确认计价凭证。')
        period.inventory_closed = closed
        period.save(update_fields=['inventory_closed', 'update_datetime'])
        period_log(period, actor, 'inventory_close' if closed else 'inventory_reopen',
                   {'inventory_closed': not closed}, {'inventory_closed': closed}, data['reason'])
    return period


def pending_checks(book, period, *, monthly=False):
    result = []
    if posting.earlier_reopening(book, period):
        result.append('前期已反月结，请先重新月结。')
    posted = Voucher.objects.filter(book=book, period=period, status=Voucher.Status.POSTED)
    if Voucher.objects.filter(book=book, period=period, voided_at__isnull=True, is_history_reference=False).exclude(
        status=Voucher.Status.POSTED,
    ).exists():
        result.append('本期有未过账凭证。')
    if pnl_rows(period).exists():
        result.append('损益科目仍有本期余额，请完成损益结转并过账。')
    for row in cash_reports.reconcile(book, {}, period):
        if row['row_type'] == '差额' and any(row[key] for key in (
            'opening', 'debit', 'credit', 'closing', 'missing_journal', 'missing_ledger',
        )):
            result.append(f'{row["cash_name"]}日记账与总账未对平。')
    estimates = VoucherGenerationLog.objects.filter(voucher__period=period)
    if incomplete_estimates(estimates).exists():
        result.append('本期有未完成的暂估回冲和重估。')
    from .models import MaterialPolicy, ValuationRun
    if not period.inventory_closed and MaterialPolicy.objects.filter(
            material__category__book=book, start__lte=period.starts).exists():
        result.append('本期已启用材料计价政策，请先库存关账。')
    from .cost_control import exceptions
    if not monthly:
        result.extend(exceptions(book, period))
    from .valuation import verify_run
    for run in ValuationRun.objects.filter(period=period, confirmed=True):
        try:
            verify_run(run)
        except ValidationError as exc:
            result.append(f'{run.policy.material.code} 月末计价已失效：{" ".join(exc.messages)}')
    enabled = dict(book.voucherrule_set.filter(enabled=True).values_list('code', 'name'))
    for code in sorted(SOURCES.keys() & enabled.keys()):
        if monthly:
            from .voucher_rules import STOCK_RECEIPTS
            from .source_adapters import COST_SOURCES, ISSUE_RETURNS
            if code in STOCK_RECEIPTS | COST_SOURCES.keys() | ISSUE_RETURNS.keys():
                continue
        if period_sources(pending_rows(book, code, None), code, period.starts, period.ends).exists():
            result.append(f'{enabled[code]}存在本期未生成凭证的来源。')
    candidates = posted.exclude(valuation_run__confirmed=True)
    logs = VoucherGenerationLog.objects.filter(voucher__in=candidates, is_active=True, source_model__gt='')
    legacy = generation.legacy_issue_filter()
    failures = {}
    if logs.filter(legacy).exists():
        for entry, error in generation.replay_issues(logs.filter(legacy)):
            if error:
                failures.setdefault(entry.voucher_id, error)
    for pk, number in posted.filter(pk__in=failures).values_list('pk', 'voucher_no'):
        result.append(f'凭证 {number}：{failures[pk]}')
    for voucher in candidates.filter(pk__in=logs.exclude(legacy).order_by().values('voucher_id')):
        try:
            generation.validate_generated(voucher, checked_issues=True)
        except ValidationError as exc:
            result.append(f'凭证 {voucher.voucher_no}：{" ".join(exc.messages)}')
    balances = AccountPeriodBalance.objects.filter(book=book).filter(
        Q(period__year__lt=period.year) | Q(period__year=period.year, period__month__lte=period.month),
    )
    # Include pre-cutover materials without a policy. A WIP debit can otherwise
    # offset missing raw-material receipts in both the trial balance and the balance sheet.
    negative = balances.filter(account__code__startswith='1403').order_by().values(
        'account__code', 'aux_key', 'currency',
    ).annotate(value=Sum(F('debit') - F('credit')),
               quantity=Sum(F('debit_quantity') - F('credit_quantity'))).filter(
        Q(value__lt=0) | Q(quantity__lt=0))
    if not monthly and (count := negative.count()):
        result.append(f'原材料有 {count} 个科目、辅助项目及币别组合为负，请核实期初、入库和领退料。')
    if (balances.aggregate(net=Sum(F('debit') - F('credit')))['net'] or ZERO) != ZERO:
        result.append('总账试算借贷不平。')
    return result


@transaction.atomic
def close(book_id, actor, data):
    book = posting.lock_book(book_id)
    period = AccountingPeriod.objects.select_for_update().get(book=book, pk=data['period'])
    if book.opening_date and period.starts < book.opening_date:
        raise ValidationError('期初导入基准期间不参与月结。')
    year, month = (period.year + 1, 1) if period.month == 12 else (period.year, period.month + 1)
    if period.is_closed:
        return AccountingPeriod.objects.get(book=book, year=year, month=month)
    older = AccountingPeriod.objects.filter(book=book, is_closed=False).filter(
        Q(year__lt=period.year) | Q(year=period.year, month__lt=period.month),
    )
    if any(not book.opening_date or old.starts >= book.opening_date for old in older):
        raise ValidationError('请先结清较早的已启用期间。')
    from .inventory_mode import resolve_mode
    mode = resolve_mode(book,period.starts)
    if mode:
        from .inventory_close import accept
        accept(period,mode,data,actor)
    elif blockers := pending_checks(book, period):
        raise ValidationError(blockers)
    later, _ = AccountingPeriod.objects.get_or_create(book=book, year=year, month=month)
    period.is_closed = True
    period.save(update_fields=['is_closed', 'update_datetime'])
    period_log(period, actor, 'period_close', {'is_closed': False}, {'is_closed': True, 'next_period': later.pk})
    return later


@transaction.atomic
def reopen(book_id, actor, data):
    if not data['reason'].strip():
        raise ValidationError('反月结必须填写原因。')
    book = posting.lock_book(book_id)
    period = AccountingPeriod.objects.select_for_update().get(book=book, pk=data['period'])
    if not period.is_closed or (book.opening_date and period.starts < book.opening_date):
        raise ValidationError('仅可重开最近已结的实际会计期间。')
    posting.check_later_periods(book, period)
    from .models import InventoryCostRun
    if InventoryCostRun.objects.filter(period__book=book,status='confirmed').filter(
            Q(period__year__gt=period.year)|Q(period__year=period.year,period__month__gt=period.month)).exists():
        raise ValidationError('后续期间已确认成本，请先逆序撤销。')
    period.is_closed = False
    period.save(update_fields=['is_closed', 'update_datetime'])
    before={'is_closed':True}
    prior=InventoryCostRun.objects.filter(period=period,status='confirmed').first()
    if prior:
        before['inventory_close']=prior.closing
    period_log(period, actor, 'period_reopen', before, {'is_closed': False}, data['reason'].strip())
    return period
