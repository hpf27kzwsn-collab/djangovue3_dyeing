"""按版本核验并封存本次允许带走的例外。"""
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone

from .inventory_costing import verify
from .inventory_inputs import digest, number, ZERO
from .inventory_vouchers import pending_lines, validate_monthly, monthly_logs
from .models import InventoryCostRun, Voucher, VoucherGenerationLog, AccountPeriodBalance


def checks(period,mode):
    from .period_end import pending_checks
    book = period.book
    blockers = pending_checks(book,period,monthly=True)
    warnings = []
    run = InventoryCostRun.objects.filter(period=period,status='confirmed').first()
    if not period.inventory_closed:
        blockers.append('请先完成库存截止。')
    if not run:
        blockers.append('请完成本期收发覆盖核对并确认计价。')
    else:
        try:
            verify(run,mode)
        except ValidationError as exc:
            blockers.extend(exc.messages)
        warnings.extend(run.snapshot['warnings'])
    from .trade_movements import pending_returns
    sales_returns=pending_returns(book,period=period).count()
    if sales_returns:
        warnings.append({'message':f'有 {sales_returns} 笔客户实退需核实原收入或办理应收冲减'})
    pending = list(pending_lines(period).values_list('pk',flat=True))
    if pending:
        warnings.append({'message':f'有 {len(pending)} 条库存成本未制证或待补，延续至开放期。'})
    from django.db.models import Q
    from .inventory_mode import incomplete
    unresolved = incomplete(period)
    if unresolved:
        warnings.append({'message':f'业务待补清单有 {len(unresolved)} 笔，含未定日期事项，未追加实物量。'})
    logs = VoucherGenerationLog.objects.filter(Q(inventory_line__isnull=False) |
        Q(source_values__has_key='sign_event'),voucher__period=period,is_active=True)
    from .models import DispatchEvent
    from django.db.models import Prefetch
    expected = set(DispatchEvent.objects.filter(period=period,period__book=book,active=True,kind='sign',
        evidence__has_key='revenue').values_list('pk','evidence__revenue'))
    links = list(logs.filter(source_values__has_key='sign_event').values_list('source_values__sign_event','voucher_id'))
    if expected!=set(links) or len(links)!=len(expected):
        blockers.append('本期签收收入与凭证关联缺失、重复或失效，请核对签收事件。')
    posted = Voucher.objects.filter(pk__in=logs.values('voucher_id'),status='posted')
    for voucher in posted.select_related('period').prefetch_related('lines',
            Prefetch('generation_rows',queryset=monthly_logs(logs),to_attr='monthly_rows')):
        try:
            validate_monthly(voucher,voucher.monthly_rows,expected)
        except ValidationError as exc:
            blockers.extend(f'凭证 {voucher.draft_no} {message}' for message in exc.messages)
    totals = {'confirmed':'0.00','draft':'0.00','posted':'0.00','pending':len(pending)}
    if run:
        total = run.lines.exclude(purpose__in=['opening','wip_open','external','expense','dispatch_open']).exclude(
            basis__internal=True,basis__has_key='internal').aggregate(
            amount=Sum('amount'))['amount'] or ZERO
        totals['confirmed']=str(total)
        for state, key in [(True,'posted'),(False,'draft')]:
            selected = run.lines.filter(pk__in=logs.filter(voucher__status='posted').values('inventory_line_id')
                          if state else logs.exclude(voucher__status='posted').values('inventory_line_id'))
            totals[key] = str(selected.aggregate(amount=Sum('amount'))['amount'] or ZERO)
    balances = AccountPeriodBalance.objects.filter(book=book,period__year__lte=period.year).exclude(
        period__year=period.year,period__month__gt=period.month).order_by('account__code').values(
        'account__code').annotate(d=Sum('debit'),c=Sum('credit'),
            current_d=Sum('debit',filter=Q(period=period)),current_c=Sum('credit',filter=Q(period=period)))
    actual = {r['account__code']:r['d']-r['c'] for r in balances}
    stock_codes = set(mode.settings.get('accounts',{}).get(k) for k in ('stuff','article','gray','semi','product'))
    stock = sum((v for code,v in actual.items() if code.startswith(('1403','1405')) or code in stock_codes),ZERO)
    totals['inventory_gl']=str(stock)
    opening_gl = stock - sum(((r['current_d'] or ZERO)-(r['current_c'] or ZERO) for r in balances
        if r['account__code'].startswith(('1403','1405')) or r['account__code'] in stock_codes),ZERO)
    totals['inventory_opening_gl'] = str(opening_gl)
    if run:
        balances = [f for f in run.snapshot['closing'] if not f['job']]
        missing = any(f['amount'] is None for f in balances)
        cost = sum((number(f['amount']) for f in balances),ZERO)
        totals.update(inventory_cost=None if missing else str(cost),difference=None if missing else str(cost-stock))
        if missing or stock!=cost:
            warnings.append({'message':'期末存货仍有待定金额' if missing else f'存货成本与已过账总账差额 {cost-stock}，总账期初存货 {opening_gl}，请分别核对期初和本期发生额'})
    if any(v<0 for k,v in actual.items() if k.startswith(('1403','1405','5001'))):
        warnings.append({'message':'总账存在负库存或负在制金额。'})
    snapshot = dict(blocking=blockers,warnings=warnings,totals=totals,run=run.pk if run else None,
                    pending=pending,incomplete=unresolved)
    states = list(Voucher.objects.filter(period=period).order_by('pk').values_list('pk','status','update_datetime','voided_at'))
    snapshot['digest'] = digest([period.pk,snapshot,states,actual,run.fingerprint if run else None])
    return snapshot


def accept(period,mode,data,actor):
    result = checks(period,mode)
    if result['blocking']:
        raise ValidationError(result['blocking'])
    if data.get('digest') != result['digest']:
        raise ValidationError('月结检查结果变化，请重新核对。')
    reason = data.get('reason','').strip()
    if result['warnings'] and (not data.get('accepted') or not reason):
        raise ValidationError('请确认本期例外并填写接受说明。')
    run = InventoryCostRun.objects.select_for_update().get(pk=result['run'])
    run.closing = {**result, 'actor':actor.pk,'reason':reason,'time':timezone.now().isoformat()}
    run.save(update_fields=['closing'])
