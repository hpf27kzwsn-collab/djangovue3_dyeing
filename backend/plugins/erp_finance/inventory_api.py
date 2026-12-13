"""库存月末工作台。全部接口使用登录账套，写入统一先锁账套再锁期间。"""
from datetime import datetime, time
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from core.responses import success
from . import posting, inventory_costing as costing, inventory_vouchers as vouchers
from .inventory_close import checks
from .inventory_inputs import STAGES, KINDS, ensure_editable, number, norm, sync
from .inventory_matching import adjust
from .inventory_mode import resolve_mode
from .models import (AccountingPeriod, InventoryCostRun, InventoryMode, StockSource, InventoryAdjustment,
                     VoucherGenerationLog, DispatchEvent, ValuationRun)
from .phase4_api import PeriodInput
from .views import FinanceView, validated


def describe(run):
    if not run:
        return None
    return dict(id=run.pk, version=run.version, status=run.status, fingerprint=run.fingerprint,
                coverage=run.snapshot['coverage'], warnings=len(run.snapshot['warnings']),
                confirmed_at=run.confirmed_at, confirmed_by=run.confirmed_by_id, closing=run.closing)


def configure(period, actor, data):
    book = period.book
    later = Q(year__gt=period.year) | Q(year=period.year, month__gte=period.month)
    affected = AccountingPeriod.objects.filter(later,book=book)
    from .source_adapters import COST_SOURCES, ISSUE_RETURNS
    from .voucher_rules import STOCK_RECEIPTS
    old = set(STOCK_RECEIPTS) | set(COST_SOURCES) | set(ISSUE_RETURNS) | {'production-transfer','dispatch-cost'}
    if (affected.filter(Q(is_closed=True)|Q(inventory_closed=True)).exists() or
            InventoryCostRun.objects.filter(period__in=affected).exists() or
            ValuationRun.objects.filter(period__in=affected,confirmed=True).exists() or
            VoucherGenerationLog.objects.filter(voucher__period__in=affected,is_active=True,rule__code__in=old).exists()):
        raise ValidationError('生效范围含关账、原库存凭证或已有核算版本，请核对切换期。')
    settings = data.get('settings',{})
    level = data.get('control_level','warn')
    enabled = data.get('enabled',True)
    if level not in ('off','warn','strict') or not isinstance(enabled,bool) or not isinstance(settings,dict):
        raise ValidationError('请核实启用标志和控制级别。')
    if not enabled:
        from .inventory_inputs import ledger_rows
        current=resolve_mode(book,period.starts)
        if (StockSource.objects.filter(period__in=affected).exists() or
                InventoryMode.objects.filter(book=book,start__lt=period.starts,enabled=True).exists() or
                current and any(next(ledger_rows(p,current),None) for p in affected)):
            raise ValidationError('已有库存业务或前期已启用，不能直接切回旧模式。')
    if set(settings)-{'methods','warehouses','kinds','accounts','color_stages','material_methods'}:
        raise ValidationError('未知计价设置。')
    exceptions=settings.get('material_methods',{})
    if not isinstance(exceptions,dict) or any(stage not in STAGES or not isinstance(codes,dict) or
        any(not code.strip() or method not in ('batch','monthly','lot') for code,method in codes.items())
        for stage,codes in exceptions.items()):
        raise ValidationError('请按阶段和物料编码填写计价例外。')
    for key in ('methods','warehouses','kinds','accounts'):
        items = settings.get(key,{})
        if not isinstance(items,dict) or any(not isinstance(v,str) or not v.strip() for v in items.values()):
            raise ValidationError('分组与科目设置需填写有效编码。')
    if (set(settings.get('methods',{}))-STAGES or
            set(settings.get('methods',{}).values())-{'monthly','batch','lot'} or
            set(settings.get('kinds',{}).values())-KINDS or
            not isinstance(settings.get('color_stages',[]),list) or
            any(v not in STAGES for v in settings.get('color_stages',[]))):
        raise ValidationError('未知阶段、收发性质或计价方法。')
    mode,_ = InventoryMode.objects.update_or_create(book=book,start=period.starts,defaults={
        'enabled':enabled,'settings':settings,'control_level':level,'creator':actor})
    return {'start':mode.start,'enabled':mode.enabled}


FIELDS = {'kind','unit','owner','supplier','customer','job','department','estimate','amount','origin',
          'prior_line','lot','weight','completion_amount','transfer','color','evidence'}


def edit(period,mode,actor,data):
    ensure_editable(period)
    if data.get('allocation'):
        from .inventory_matching import allocate
        return allocate(period,actor,data['allocation'])
    if data.get('sync'):
        sync(period,mode)
        return {'count':StockSource.objects.filter(period=period,active=True).count()}
    if data.get('manual'):
        item = data['manual']
        if not isinstance(item,dict):
            raise ValidationError('请填写有效的期初或费用明细。')
        ref = norm(data.get('reference'))
        kind = item.get('kind')
        if not ref or len(ref)>120 or not norm(item.get('evidence')) or kind not in ('expense','wip_open','opening'):
            raise ValidationError('请填写期初或费用来源编号、类型和依据。')
        if kind!='expense' and mode.start!=period.starts:
            raise ValidationError('期初只能在切换月导入。')
        if kind!='expense' and InventoryCostRun.objects.filter(period__book=period.book,
                period__is_closed=True,status='confirmed').exists():
            raise ValidationError('已承接前期结存，请通过开放期调整。')
        if kind=='opening':
            if item.get('stage') not in STAGES or not all(norm(item.get(k)) for k in ('material','unit','quantity')):
                raise ValidationError('请填写期初物料、单位及数量。')
        elif not norm(item.get('job')):
            raise ValidationError('请填写费用或在制对应工卡。')
        amount = number(item.get('amount'),True)
        qty = number(item.get('quantity')) if kind=='opening' else number(0)
        if (amount is None and kind!='opening' or amount is not None and amount.as_tuple().exponent < -2 or
                qty.as_tuple().exponent < -6 or abs(qty)>=10**12):
            raise ValidationError('金额精确到分，数量精确到六位。')
        facts = {k:norm(item.get(k)) for k in ('kind','job','unit','material','lot','warehouse','origin','stage','color','evidence')}
        facts.update(quantity=str(qty),amount=None if amount is None else str(amount),owner='own',detail=ref)
        row,_ = StockSource.objects.get_or_create(period=period,key='manual:'+ref,defaults={
            'day':period.starts,'facts':facts,'creator':actor})
        if row.facts!=facts:
            raise ValidationError('该期初或费用编号已经使用。')
        return {'source':row.pk}
    changes = data.get('rows')
    if (not isinstance(changes,list) or not 0<len(changes)<=500 or
            any(not isinstance(c,dict) or type(c.get('id'))!=int for c in changes)):
        raise ValidationError('请选择一至五百条依据。')
    rows = {r.pk:r for r in StockSource.objects.select_for_update().filter(period=period,active=True,
        pk__in=[c.get('id') for c in changes]).order_by('pk')}
    if len(rows)!=len(changes):
        raise ValidationError('来源重复或失效。')
    linked=set(StockSource.objects.filter(pk__in=rows).filter(
        Q(allocations__invoice__status='confirmed')|Q(events__active=True)).values_list('pk',flat=True))
    linked.update(int(k) for k in DispatchEvent.objects.filter(period=period,active=True,
        evidence__return_source__in=[str(pk) for pk in rows]).values_list('evidence__return_source',flat=True))
    for c in changes:
        row = rows[c['id']]
        if row.ledger=='VoucherLine':
            raise ValidationError('生产费用请在原凭证核对分配依据。')
        if row.ledger=='LegacyDispatch':
            raise ValidationError('原发出结存只能在原单核对。')
        values = c.get('values')
        if row.version!=c.get('version') or not isinstance(values,dict) or set(values)-FIELDS or not norm(values.get('evidence')):
            raise ValidationError('请刷新来源并核实更改依据。')
        if row.facts['kind']=='wip_transfer' or row.facts.get('assignment'):
            raise ValidationError('请从原交接或补配更正。')
        if not row.ledger and set(values)-{'amount','evidence'}:
            raise ValidationError('期初与费用只支持更正金额。')
        if row.pk in linked:
            if any(norm(values[key])!=norm(row.inputs.get(key))
                   for key in set(values)-{'amount','estimate','evidence'}):
                raise ValidationError('请先撤销已关联的匹配。')
        for key,value in values.items():
            if value in ('',None):
                row.inputs.pop(key,None)
            elif key in ('estimate','amount','weight','completion_amount'):
                v = number(value)
                if (v<0 and row.ledger or key in ('amount','completion_amount') and v.as_tuple().exponent < -2):
                    raise ValidationError('请核实非负单价、金额或权重。')
                row.inputs[key] = str(v)
            elif key=='prior_line':
                if not str(value).isdecimal():
                    raise ValidationError('请选择原成本行。')
                row.inputs[key] = int(value)
            else:
                row.inputs[key] = norm(value)
        f = {**row.facts,**row.inputs}
        if (f['kind'] not in KINDS or f['owner'] not in ('own','customer','unknown') or
                row.ledger and f['kind'] in ('expense','opening','wip_open')):
            raise ValidationError('请核实业务性质及货权。')
        if (row.ledger and f.get('kind') in ('sale','dispatch','issue','transfer_out') and f.get('direction')!='Out'
            or row.ledger and f.get('kind') in ('purchase','complete','transfer_in') and f.get('direction')!='In'):
            raise ValidationError('业务性质与实际收发方向不符。')
        row.version += 1
        row.inputs['operator'] = actor.pk
    StockSource.objects.bulk_update(rows.values(),['inputs','version'])
    return {'count':len(rows)}


def options(period,params):
    """候选只返回当前账套的业务标识，保存时仍按原单和可用份额核实。"""
    from .models import InventoryCostLine, FinanceInvoice
    from django.db.models import Sum
    target=params.get('target')
    search=norm(params.get('search'))
    past=Q(period__year__lt=period.year) | Q(period__year=period.year,period__month__lte=period.month)
    result=[]
    if target=='invoice':
        rows=FinanceInvoice.objects.filter(book=period.book,direction='purchase',status='pending',original=None,
            invoice_date__range=(period.starts,period.ends),number__icontains=search)
        return [dict(id=r.pk,label=f'{r.number} · {r.partner.name} · {r.net}') for r in rows.select_related('partner')[:50]]
    if target=='reversal':
        rows=InventoryAdjustment.objects.filter(period__book=period.book,original_id=params.get('original'),
            reversal=None,inventoryadjustment=None,reference__icontains=search)
        return [dict(id=r.pk,label=f'{r.reference} · {r.amount} · {r.reason}') for r in rows[:50]]
    if target=='sign':
        rows=DispatchEvent.objects.filter(past,period__book=period.book,active=True,source_id=params.get('stock_source'),
            kind='sign',event__icontains=search).annotate(taken=Sum('dispatchevent__quantity',filter=Q(dispatchevent__active=True)))
        return [dict(id=r.pk,label=f'{r.day} · {r.event} · 可退 {r.quantity-(r.taken or 0)}')
                for r in rows[:50] if r.quantity>(r.taken or 0)]
    if target in ('dispatch','return'):
        rows=StockSource.objects.filter(past,period__book=period.book,active=True).filter(
            Q(facts__series__icontains=search)|Q(facts__detail__icontains=search)|Q(facts__material__icontains=search))
        kinds=['dispatch','dispatch_open'] if target=='dispatch' else ['sale_return']
        rows=rows.filter(Q(inputs__kind__in=kinds)|Q(facts__kind__in=kinds))
        if target=='return':
            rows=rows.filter(period=period)
        for row in rows.order_by('-day','-pk').prefetch_related('events')[:50]:
            f={**row.facts,**row.inputs}
            if f['kind'] not in kinds or f['owner']!='own':
                continue
            left=number(f['quantity'])-sum(e.quantity for e in row.events.all() if e.active and e.kind in ('sign','return'))
            result.append(dict(id=row.pk,version=row.version,label=' · '.join(filter(None,[str(row.day),f.get('series'),
                f.get('detail'),f.get('material'),f.get('customer'),f"余 {left} {f.get('unit','')}"]))))
        return result
    before=Q(run__period__year__lt=period.year) | Q(run__period__year=period.year,run__period__month__lt=period.month)
    rows=InventoryCostLine.objects.filter(before,run__status='confirmed',run__period__book=period.book,
        run__period__is_closed=True,basis__owner='own')
    if target in ('semi','product'):
        rows=rows.filter(run__lines__pk=params.get('original'),basis__stage=target,purpose__in=['complete','opening','purchase'])
    if target=='origin':
        from .inventory_matching import available_lots
        available=available_lots(period)
        rows=rows.filter(basis__pool__in=[key for key,qty in available.items() if qty>0],
            purpose__in=['purchase','opening','complete','transfer_in'],basis__method='lot',
            basis__material=params.get('material'))
    if search:
        rows=rows.filter(Q(basis__series__icontains=search)|Q(basis__job__icontains=search)|
            Q(basis__material__icontains=search)|Q(basis__detail__icontains=search))
    for r in rows.order_by('-pk')[:50]:
        f=r.basis
        qty = '可配 '+str(available[f['pool']]) if target=='origin' else str(r.quantity)
        result.append(dict(id=r.pk,label=' · '.join(filter(None,[f.get('day'),f.get('series'),f.get('detail'),
            f.get('material'),f.get('job'),f.get('lot'),f"{qty} {f.get('unit','')}"]))))
    return result


class InventoryView(FinanceView):
    actions = ('cost-config','cost-lines','cost-inputs','cost-adjust','cost-trial','cost-confirm',
               'cost-unconfirm','cost-preview','cost-generate','checks')
    action = ''

    def get(self,request):
        if self.action!='cost-lines':
            return self.http_method_not_allowed(request)
        params = request.query_params
        period = get_object_or_404(AccountingPeriod,book=self.book(),pk=validated(PeriodInput,params)['period'])
        if params.get('kind')=='options':
            return success(options(period,params))
        mode = resolve_mode(period.book,period.starts)
        run = InventoryCostRun.objects.filter(period=period).order_by('-version').first()
        page = str(params.get('page',1))
        if not page.isdecimal() or not 1<=int(page)<=10000000:
            raise ValidationError('无效页码。')
        start = (int(page)-1)*50
        kind = params.get('kind','sources')
        data = []
        if kind=='sources':
            data = StockSource.objects.filter(period=period,active=True).order_by('day','pk').values(
                'id','day','ledger','ledger_pk','version','facts','inputs')
        elif kind=='lines' and run:
            data = run.lines.order_by('pk').values('id','source_id','purpose','group_key','quantity','amount','basis')
        elif kind in ('closing','warnings') and run:
            data = run.snapshot[kind]
        elif kind=='pending':
            data = vouchers.pending_lines(period).values('id','run_id','source_id','purpose','quantity','amount','basis')
        elif kind=='events':
            data = DispatchEvent.objects.filter(period=period).order_by('id').values()
        elif kind=='adjustments':
            data = InventoryAdjustment.objects.filter(period=period).order_by('id').values()
        elif kind=='incomplete':
            from .inventory_mode import incomplete
            data = incomplete(period)
        count = len(data) if isinstance(data,list) else data.count()
        rows = list(data[start:start+50])
        if kind=='warnings':
            sources = StockSource.objects.filter(period__book=period.book, pk__in=[
                row['source'] for row in rows if row.get('source')])
            facts = {r.pk: {**r.facts, **r.inputs} for r in sources}
            rows = [dict(row, facts=facts.get(row.get('source'), {})) for row in rows]
        if kind=='incomplete':
            for row in rows:
                row['message']=row['scope']+' · '+'、'.join(w['reason'] for w in (
                    row['effects__pending_revision__reasons'] or row['effects__pending_stock']))
        if kind=='sources':
            from plugins.erp_base.source_stuff_prices import latest_stuff_prices
            prices = latest_stuff_prices([r['facts']['material'] for r in rows if r['facts'].get('stage')=='stuff'
                     and r['facts'].get('kind')=='purchase'],as_of=timezone.make_aware(datetime.combine(period.ends,time.max)))
            for r in rows:
                if r['facts'].get('stage')=='stuff':
                    r['suggested_price']=prices.get(r['facts']['material'].upper())
        return success(dict(rows=rows,count=count,run=describe(run),start=mode.start if mode else None,
                       settings=mode.settings if mode else {},control_level=mode.control_level if mode else 'warn'))

    @transaction.atomic
    def post(self,request):
        if self.action=='cost-lines':
            return self.http_method_not_allowed(request)
        data,actor = request.data,request.user
        book = posting.lock_book(self.book().pk)
        period = posting.lock_period(book,validated(PeriodInput,data)['period'])
        if self.action=='cost-config':
            return success(configure(period,actor,data))
        mode = resolve_mode(book,period.starts)
        if not mode:
            raise ValidationError('所选月份未启用月末库存核算。')
        if self.action=='cost-inputs':
            return success(edit(period,mode,actor,data))
        if self.action=='cost-adjust':
            if data.get('invoice') and not request.finance_grant.allows('finance_generation:invoice-confirm'):
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied('到票补差需要发票确认权限。')
            return success({'id':adjust(period,actor,data).pk})
        if self.action=='checks':
            return success(checks(period,mode))
        if self.action=='cost-trial':
            run = costing.trial(period,mode,actor)
            return success({**describe(run), 'voucher_warnings':vouchers.trial_warnings(period,mode,run)})
        run = get_object_or_404(InventoryCostRun.objects.select_for_update(),period=period,pk=data.get('run'))
        if self.action=='cost-confirm':
            return success(describe(costing.confirm(run,mode,actor,data.get('fingerprint'))))
        if run.status!='confirmed':
            raise ValidationError('请先确认当前试算。')
        if self.action=='cost-unconfirm':
            reason = norm(data.get('reason'))
            if (not reason or VoucherGenerationLog.objects.filter(inventory_line__run=run,is_active=True).exists()
                    or InventoryAdjustment.objects.filter(original__run=run).exists() or
                    InventoryCostRun.objects.filter(period__book=book,status='confirmed').filter(
                        Q(period__year__gt=period.year)|Q(period__year=period.year,period__month__gt=period.month)).exists()):
                raise ValidationError('请填写撤销原因并先处理后续月份、补差及已生成凭证。')
            run.status='revoked'
            run.closing={**run.closing,'revoked':reason,'revoked_by':actor.pk}
            run.save(update_fields=['status','closing'])
            return success(describe(run))
        if self.action=='cost-preview':
            return success(vouchers.preview(period,mode,run))
        return success(vouchers.generate(period,mode,run,actor,data))
