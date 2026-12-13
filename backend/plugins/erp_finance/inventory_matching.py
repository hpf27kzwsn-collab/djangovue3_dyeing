"""先匹配业务明细，成本凭证留到月末。所有写请求先锁账套和期间。"""
from django.core.exceptions import ValidationError
from django.db.models import Q, Sum

from .inventory_inputs import ZERO, ensure_editable, number, norm
from .inventory_mode import day_of, resolve_mode
from .models import (StockSource, DispatchEvent, FinanceInvoiceAllocation, InventoryCostRun,
                     InventoryAdjustment)
from .partners import resolve_partner


def candidates(invoice, search, *, refresh=False, request=None, selected=None):
    from .models import PartnerBinding
    codes = list(PartnerBinding.objects.filter(item=invoice.partner).values_list('source_code',flat=True))
    codes.append(invoice.partner.code)
    if refresh and invoice.direction=='purchase' and invoice.status=='pending':
        from .models import AccountingPeriod
        from .inventory_inputs import sync
        period=AccountingPeriod.objects.select_for_update().filter(book=invoice.book,is_closed=False,
            year=invoice.invoice_date.year,month=invoice.invoice_date.month).first()
        mode=resolve_mode(invoice.book,invoice.invoice_date)
        if period and mode and not InventoryCostRun.objects.filter(period=period,status='confirmed').exists():
            sync(period,mode,suppliers=codes)
    rows = StockSource.objects.filter(period__book=invoice.book,period__is_closed=False,active=True,
        day__year=invoice.invoice_date.year,day__month=invoice.invoice_date.month).exclude(period__inventorycostrun__status='confirmed')
    from django.db.models import F, DecimalField
    from django.db.models.functions import Cast, NullIf
    from django.db.models.fields.json import KeyTextTransform
    from django.db.models import Value
    from . import selection
    from .models import QUANTITY
    from core.responses import Pagination, success
    from django.db.models import Case, When
    def effective(key):
        return Case(When(inputs__has_key=key,then=KeyTextTransform(key,'inputs')),
                    default=KeyTextTransform(key,'facts'))
    rows=rows.annotate(**{'_'+k:effective(k) for k in ('kind','owner','supplier','series','material','detail','unit','quantity','stage')})
    from django.db.models import OuterRef, Exists
    from django.db.models.functions import Trim
    rows=rows.alias(_supplier_code=Trim('_supplier')).filter(_kind='purchase',_owner='own',_supplier_code__in=codes)
    # 与 resolve_partner 同步。曾经绑定但当日失效的编码不得回退到同码手工项目。
    bindings=PartnerBinding.objects.filter(item__category__book=invoice.book,item__category__code='supplier',
                                          source_code=OuterRef('_supplier_code'))
    active=bindings.filter(effective_date__lte=OuterRef('day'), item__enabled=True).filter(
        Q(end_date=None)|Q(end_date__gt=OuterRef('day'))).exclude(master__old_is_stop=True)
    linked=Exists(active.filter(item=invoice.partner)) & ~Exists(active.exclude(item=invoice.partner))
    if invoice.partner.enabled and not invoice.partner.source_archive:
        linked |= ~Exists(bindings) & Q(_supplier_code=invoice.partner.code)
    rows=rows.filter(linked)
    matches=FinanceInvoiceAllocation.objects.filter(stock_source_id=OuterRef('pk'), invoice__status='confirmed')
    if invoice.original_id:
        rows=rows.filter(Exists(matches.filter(invoice_id=invoice.original_id)))
        matches=matches.filter(Q(invoice_id=invoice.original_id)|Q(invoice__original_id=invoice.original_id))
    used=selection.total(matches,'stock_source_id','quantity',True)
    left=used if invoice.original_id else Cast(NullIf(F('_quantity'),Value('')),DecimalField(**QUANTITY))-used
    rows=rows.annotate(available=left).filter(available__gt=0)
    if selected:
        rows=rows.filter(pk__in=selected)
    params=request.query_params if request else {}
    if request and params.get('probe')=='1':
        return success({'available':rows.exists()})
    if request:
        rows=selection.scoped_materials(request,invoice.book,rows.alias(_code=F('_material'),_archive=F('_stage')))
    if search:
        predicate=Q(_series__icontains=search)|Q(_detail__icontains=search)|Q(_material__icontains=search)
        if request:
            predicate |= Q(resolved_name__icontains=search)
        rows=rows.filter(predicate)
    rows=selection.dates(rows,params,'day')
    rows=selection.limits(rows,params,'quantity','available')
    if params.get('unit'):
        rows=rows.filter(_unit=params['unit'])
    rows=rows.order_by({'date':'day','-available':'-available'}.get(params.get('sort'),'-day'),'-pk')
    pager = Pagination() if params.get('page') else None
    page = pager.paginate_queryset(rows,request) if pager else rows[:100]
    result=[dict(id=s.pk,version=s.version,reference=s._series,source_id=s._detail,line_no=s._detail,
                 voucher_date=s.day, material_name=getattr(s,'resolved_name',None) or '',material_code=s._material,
                 unit=s._unit,quantity=s._quantity,open_quantity=str(s.available)) for s in page]
    return pager.get_paginated_response(result) if pager else result


def purchase_allocations(invoice, data, actor):
    if invoice.direction != 'purchase':
        raise ValidationError('库存收货仅支持采购发票。')
    if data.get('tax_treatment','deductible') != 'deductible' and invoice.tax:
        raise ValidationError('该税额处理需先确认税额去向。')
    raw = data['allocations']
    ids = [row.get('stock_source') for row in raw]
    sources = {row.pk:row for row in StockSource.objects.filter(period__book=invoice.book, active=True,
                    pk__in=ids).select_related('period').select_for_update().order_by('pk')}
    if len(sources) != len(ids):
        raise ValidationError('收货来源不存在、重复或混用了旧凭证。')
    rows = []
    for row in raw:
        source = sources[row['stock_source']]
        ensure_editable(source.period)
        if not resolve_mode(invoice.book, source.day) or not source.period.starts<=invoice.invoice_date<=source.period.ends:
            raise ValidationError('已跨期的收货请在开放期按原暂估办理调整。')
        facts = {**source.facts, **source.inputs}
        if facts['kind'] != 'purchase' or facts.get('owner') != 'own' or facts['unit'] != row['unit']:
            raise ValidationError('请选择同单位自有采购入库。')
        if row.get('version') != source.version:
            raise ValidationError('采购明细已变更，请刷新。')
        partner = resolve_partner(invoice.book,'supplier',facts.get('supplier'),day=source.day)
        if partner.pk != invoice.partner_id:
            raise ValidationError('发票与入库供应商不一致。')
        qty = row['quantity']
        if qty <= 0:
            raise ValidationError('匹配数量必须为正数。')
        allocated = source.allocations.filter(invoice__status='confirmed')
        original = None
        if invoice.original_id:
            original = allocated.filter(invoice=invoice.original).first()
            if not original or row['net'] >= 0 or row['tax'] > 0:
                raise ValidationError('红字分配须引用对应蓝票。')
            used = list(original.red_allocations.filter(invoice__status='confirmed'))
            if (qty - sum(a.quantity for a in used) > original.quantity or
                    original.net + row['net'] + sum(a.net for a in used) < 0 or
                    original.tax + row['tax'] + sum(a.tax for a in used) < 0):
                raise ValidationError('超出原蓝票未冲数量或金额。')
            qty = -qty
        elif row['net'] <= 0 or row['tax'] < 0:
            raise ValidationError('请确认蓝票金额方向。')
        taken = allocated.aggregate(total=Sum('quantity'))['total'] or ZERO
        if not ZERO <= taken+qty <= number(facts['quantity']):
            raise ValidationError('超过收货净数量。')
        rows.append(FinanceInvoiceAllocation(invoice=invoice, stock_source=source, creator=actor,
                    quantity=qty, unit=row['unit'], net=row['net'], tax=row['tax'], original=original))
    if sum(a.net for a in rows)!=invoice.net or sum(a.tax for a in rows)!=invoice.tax:
        raise ValidationError('分配净额和税额须分别等于票面金额。')
    FinanceInvoiceAllocation.objects.bulk_create(rows)
    invoice.status = 'confirmed'
    invoice.modifier = actor
    invoice.save(update_fields=['status','modifier','update_datetime'])
    return invoice


def dispatch_event(period, actor, data):
    ensure_editable(period)
    source = StockSource.objects.select_for_update().filter(period__book=period.book,active=True,
                                                             pk=data.get('stock_source')).first()
    if not source or source.version != data.get('version'):
        raise ValidationError('请刷新原发货明细。')
    f = {**source.facts, **source.inputs}
    if f.get('kind') not in ('dispatch','dispatch_open') or f.get('owner')!='own':
        raise ValidationError('请选择自有发出商品来源。')
    kind, reference = data.get('action'), norm(data.get('reference'))
    if not reference or len(reference)>100:
        raise ValidationError('请填写业务事件号。')
    prior = source.events.filter(event=reference).first()
    if DispatchEvent.objects.filter(source__period__book=period.book,event=reference).exclude(source=source).exists():
        raise ValidationError('本账套的事件号已在其他发货行使用。')
    if kind=='cancel':
        if not prior or prior.period_id != period.pk or not prior.active or prior.dispatchevent_set.filter(active=True).exists():
            raise ValidationError('事件不存在或仍有下游引用。')
        if prior.kind=='sold':
            from .models import VoucherGenerationLog
            if VoucherGenerationLog.objects.filter(voucher__book=period.book,is_active=True,
                    source_values__return_event=prior.pk).exists():
                raise ValidationError('请先撤销本次签收退货的应收冲减凭证。')
        if prior.evidence.get('revenue'):
            from .generation import withdraw
            withdraw(period.book_id, prior.evidence['revenue'], actor, '撤回签收收入')
        prior.active = False
        prior.save(update_fields=['active'])
        return {'event':prior.pk, 'active':False}
    day = day_of(data.get('day'))
    qty = number(data.get('quantity'))
    if (kind not in ('sign','return','sold') or not day or day < source.day or
            not period.starts<=day<=period.ends or qty<=0 or qty.as_tuple().exponent < -6):
        raise ValidationError('签收、实退的日期、方向或数量不正确。')
    evidence = {k:str(data[k]) for k in ('billing_quantity','billing_unit','net','tax','return_source') if data.get(k)}
    if kind=='sign' and data.get('return_source'):
        raise ValidationError('签收事件不应同时引用实退。')
    if prior:
        if ((prior.kind,prior.day,prior.quantity) != (kind,day,qty) or not prior.active or
                {k:v for k,v in prior.evidence.items() if k!='revenue'} != evidence or
                prior.original_id != data.get('original')):
            raise ValidationError('事件号已使用，不能重复分配。')
        return {'event':prior.pk, 'active':True, 'voucher':prior.evidence.get('revenue')}
    original = None
    if kind=='sign' and data.get('billing_quantity') not in (None,''):
        billed = number(data['billing_quantity'])
        if (billed<=0 or billed>=10**12 or billed.as_tuple().exponent < -6 or not data.get('billing_unit')
                or data['billing_unit']==f['unit'] and billed!=qty):
            raise ValidationError('请核对签收计费量与计费单位。')
        if data['billing_unit']=='吨' and f['unit']=='kg' and billed*1000!=qty:
            raise ValidationError('吨与公斤计费量不一致。')
    elif kind=='sign' and data.get('billing_unit') and data['billing_unit']!=f.get('unit'):
        raise ValidationError('计费单位与实物单位不同时请单独填写计费量。')
    if kind=='sold':
        original = source.events.filter(pk=data.get('original'),active=True,kind='sign',day__lte=day).first()
        if not original or qty+sum(x.quantity for x in original.dispatchevent_set.filter(active=True))>original.quantity:
            raise ValidationError('超出原签收可退数量。')
    else:
        used = source.events.filter(active=True, kind__in=['sign','return']).aggregate(q=Sum('quantity'))['q'] or ZERO
        if used+qty>number(f.get('quantity')):
            raise ValidationError('签收及实退超过原发出量。')
    if kind in ('return','sold'):
        received = StockSource.objects.filter(pk=data.get('return_source'),period=period,active=True).first()
        incoming = {**received.facts, **received.inputs} if received else {}
        if (incoming.get('kind')!='sale_return' or incoming.get('material')!=f['material']
                or incoming.get('from_series') and incoming['from_series']!=f.get('series')
                or incoming.get('from_detail') and incoming['from_detail']!=f.get('detail')
                or incoming.get('customer') and f.get('customer') and incoming['customer']!=f['customer']
                or incoming.get('owner')!='own' or incoming.get('stage')!=f.get('stage')
                or incoming.get('unit')!=f['unit'] or number(incoming.get('quantity'))!=qty
                or DispatchEvent.objects.filter(active=True,period=period,
                         evidence__return_source=str(received.pk)).exists()):
            raise ValidationError('请选择同物料、相同数量且未匹配的实际退回行。')
    event = DispatchEvent.objects.create(source=source,period=period,kind=kind,day=day,event=reference,
                                        quantity=qty,creator=actor,evidence=evidence,original=original)
    if kind=='sign' and data.get('net'):
        from .inventory_vouchers import signed_revenue
        from .models import VoucherGenerationLog
        from .dispatch import policy
        if not policy(period.book,source.day) or VoucherGenerationLog.objects.filter(
                voucher__book=period.book,is_active=True,rule__code='delivery',
                business_reference=f.get('detail')).exists():
            raise ValidationError('原发货未启用签收确认收入或已有独立收入，请仅登记签收量。')
        evidence['revenue'] = signed_revenue(period,actor,event,f,data)
        event.save(update_fields=['evidence'])
    return {'event':event.pk,'active':True,'voucher':evidence.get('revenue')}


def available_lots(period):
    from .inventory_inputs import previous_closing
    available={}
    for row in previous_closing(period):
        f=row['dimensions']
        if f.get('method')=='lot' and not row.get('unallocated') and not row.get('job'):
            available[f.get('pool') or row['group']]=number(row['quantity'])
    assignments=StockSource.objects.filter(period=period,active=True,facts__has_key='assignment')
    for key,qty in assignments.values_list('facts__origin','facts__quantity'):
        if key in available:
            available[key]-=number(qty)
    return available


def allocate(period,actor,data):
    """补配只占原来那一份未分配量，撤销保留来源和操作记录。"""
    from .models import InventoryCostLine
    if data.get('cancel'):
        row=StockSource.objects.select_for_update().filter(period=period,pk=data['cancel'],
            facts__has_key='assignment').first()
        if not row:
            raise ValidationError('仅可撤销本期补配。')
        if row.active:
            row.active=False
            row.version+=1
            row.modifier=actor
            row.save(update_fields=['active','version','modifier','update_datetime'])
        return {'source':row.pk}
    old=InventoryCostLine.objects.filter(run__status='confirmed',run__period__book=period.book,
        run__period__is_closed=True).exclude(Q(run__period__year__gt=period.year) |
            Q(run__period__year=period.year,run__period__month__gte=period.month))
    line=old.filter(pk=data.get('line'),purpose='pending',basis__method='lot').first()
    origin=old.filter(pk=data.get('origin'),purpose__in=['purchase','opening','complete','transfer_in']).first()
    qty=number(data.get('quantity'))
    reason=norm(data.get('reason'))
    if (not line or not origin or not reason or qty<=0 or qty.as_tuple().exponent < -6 or
            line.basis.get('kind') not in ('issue','sale','loss') or
            any(line.basis.get(k)!=origin.basis.get(k) for k in ('material','unit','owner','stage','range'))):
        raise ValidationError('请选择对应出库、同范围入库并填写补配数量和依据。')
    key='assign:'+str(line.pk)+':'+str(origin.pk)+':'+str(data.get('request_id') or '')
    facts={k:line.basis.get(k) for k in ('stage','material','warehouse','unit','owner','kind','job','series',
        'detail','direction','color','lot','method','range','color_cost','department','customer')}
    facts.update(assignment=line.pk,original_group=line.group_key,origin=origin.basis.get('pool') or origin.group_key,
        quantity=str(qty),evidence=reason)
    row,created=StockSource.objects.get_or_create(period=period,key=key,defaults={
        'day':period.starts,'facts':facts,'creator':actor})
    if not created and (row.facts!=facts or not row.active):
        raise ValidationError('补配已变更或撤回，请重新选择。')
    if available_lots(period).get(facts['origin'], -1)<0:
        raise ValidationError('超过原批剩余可分配数量。')
    used=StockSource.objects.filter(period__book=period.book,active=True,facts__assignment=line.pk)
    if sum(number(r) for r in used.values_list('facts__quantity',flat=True))>line.quantity:
        raise ValidationError('超过原出库待配余量。')
    return {'source':row.pk}


def adjust(period, actor, data):
    ensure_editable(period)
    original = InventoryCostRun.objects.filter(period__book=period.book, status='confirmed',
        period__is_closed=True,lines__pk=data.get('original')).first()
    if not original or original.period.ends>=period.starts:
        raise ValidationError('请选择本账套较早已结期间的原成本行。')
    line = original.lines.get(pk=data['original'])
    ref, reason = norm(data.get('reference')), norm(data.get('reason'))
    split = data.get('distribution')
    if not ref or len(ref)>120 or not reason or len(reason)>255 or not isinstance(split,dict) or not split:
        raise ValidationError('请提供差额事件号、依据及分配去向。')
    amount = number(data.get('amount'))
    if (not amount and not data.get('invoice') or sum(number(v) for v in split.values())!=amount):
        raise ValidationError('去向无效或分配合计与差额不符。')
    targets = {}
    for target in split:
        role,_,key = target.partition(':')
        if role not in ('inventory','wip','sales','dispatch'):
            raise ValidationError('未知调整去向。')
        dest = original.lines.filter(pk=int(key)).first() if key.isdecimal() else line if not key else None
        if not dest or role=='wip' and not dest.basis.get('job') or dest.basis.get('owner')!='own':
            raise ValidationError('去向须引用原月同账套自有库存或工卡。')
        targets[target]={'group':dest.group_key,'basis':{k:dest.basis.get(k) for k in (
            'material','owner','stage','unit','method','range','warehouse','lot','color','job','origin','detail')}}
    if any(number(v).as_tuple().exponent < -2 for v in [amount,*split.values()]):
        raise ValidationError('调整金额精确到分。')
    reversal = None
    if data.get('reversal'):
        reversal = InventoryAdjustment.objects.filter(pk=data['reversal'],original=line,reversal=None).first()
        if not reversal or reversal.amount != -amount or set(reversal.distribution)!=set(split) or any(
                number(split[k]) != -number(v) for k,v in reversal.distribution.items()):
            raise ValidationError('冲销须完整冲回原调整。')
    prior = line.adjustments.filter(reference=ref).first()
    if prior:
        if (prior.period != period or prior.amount!=amount or prior.distribution!=split or
                prior.invoice_id!=data.get('invoice') or prior.reason!=reason):
            raise ValidationError('调整事件已存在。')
        return prior
    if reversal and line.adjustments.filter(reversal=reversal).exists():
        raise ValidationError('原调整已冲销。')
    if line.amount is None and not reversal and line.adjustments.filter(
            reversal=None,inventoryadjustment=None).exists():
        raise ValidationError('该未定来源已经补价。')
    invoice = None
    if reversal and reversal.invoice_id:
        raise ValidationError('到票补差须另办红票，不能只冲成本。')
    if data.get('invoice'):
        from .models import FinanceInvoice
        invoice = FinanceInvoice.objects.select_for_update().filter(pk=data['invoice'],book=period.book,
            direction='purchase',status='pending',original=None,invoice_date__range=(period.starts,period.ends)).first()
        rest = line.quantity-number(line.basis.get('billed'))
        estimate = number(line.basis.get('estimated'),True)
        if (not invoice or line.purpose!='purchase' or estimate is None or rest<=0 or
                line.adjustments.filter(invoice__isnull=False).exists() or invoice.net-estimate!=amount or
                not line.generations.filter(is_active=True,voucher__status='posted').exists()):
            raise ValidationError('仅支持本期蓝票全额结清原行剩余已过账暂估，请核对净额与差额。')
        partner = resolve_partner(period.book,'supplier',line.basis.get('supplier'),day=line.source.day)
        if invoice.partner_id!=partner.pk:
            raise ValidationError('到票供应商与暂估往来不符。')
        FinanceInvoiceAllocation.objects.create(invoice=invoice,stock_source=line.source,quantity=rest,
            unit=line.basis['unit'],net=invoice.net,tax=invoice.tax,creator=actor)
        invoice.status='confirmed'
        invoice.save(update_fields=['status','update_datetime'])
    return InventoryAdjustment.objects.create(original=line, period=period, reference=ref,invoice=invoice,targets=targets,
        reason=reason, amount=amount,distribution=split,creator=actor,reversal=reversal)
