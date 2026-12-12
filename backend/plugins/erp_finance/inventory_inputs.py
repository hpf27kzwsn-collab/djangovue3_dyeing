"""从有效仓库流水读取实物事实。日常保存不复制仓库账，财务匹配或试算时批量取数。"""
import hashlib
import json
from datetime import datetime, time, timedelta
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone
from plugins.erp_base.source_execution_state import active
from plugins.erp_base.source_inventory_queries import FAMILIES
from .inventory_mode import day_of
from .models import (InventoryCostRun, StockSource, FinanceInvoiceAllocation, DispatchEvent,
                     InventoryAdjustment, MaterialPolicy)

ZERO = Decimal('0')
CENT = Decimal('0.01')
STAGES = {'stuff','article','gray','semi','product'}
KINDS = {'purchase','opening','issue','issue_return','purchase_return','complete','sale','dispatch',
         'sale_return','transfer_in','transfer_out','gain','loss','expense','wip_open','pending','external'}


def number(value, nullable=False):
    if value in ('', None):
        return None if nullable else ZERO
    try:
        n = Decimal(str(value))
        if not n.is_finite() or abs(n) >= 10**16 or not -12<=n.as_tuple().exponent<=16:
            raise ValueError
        return n
    except (InvalidOperation, ValueError):
        raise ValidationError('请输入有限且精度有效的数量或金额。')


def cents(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def digest(value):
    return hashlib.sha256(json.dumps(value, default=str, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def norm(value):
    return str(value or '').strip()


def ensure_editable(period):
    if period.is_closed or InventoryCostRun.objects.filter(period=period, status='confirmed').exists():
        raise ValidationError('本期已结账或已确认计价，请先解除依赖或使用开放期调整。')


def warehouse_evidence(period):
    """收发账缺少工卡、合同计量和采购性质，按原单批量补充，冲突不猜。"""
    from .models import ReceiptDecision
    from .material_items import archive_queryset
    from .stock_measure import unit
    from plugins.erp_base.source_context import SourceDocumentContext
    jobs,units,origins,decisions = {}, {}, {}, {}
    def keep(table,key,value):
        if key:
            table[key] = value if key not in table else None
    start=timezone.make_aware(datetime.combine(period.starts,time.min))
    end=timezone.make_aware(datetime.combine(period.ends+timedelta(days=1),time.min))
    stuff=apps.get_model('erp_warehouse.SourceDyeStuffOut')
    for key,job in active(stuff.objects.all()).filter(old_sheet_date__gte=start,old_sheet_date__lt=end
            ).values_list('old_sheet_series','old_job_sheet_no'):
        keep(jobs,norm(key),norm(job))
    for stage,field in [('article','old_unit'),('stuff','old_stock_unit')]:
        for code,raw in archive_queryset(stage).values_list('archive_code',field):
            keep(units,(stage,code),'kg' if stage=='stuff' and str(raw)=='1' else unit(raw))
    for key,nature in ReceiptDecision.objects.filter(book=period.book,head__old_sheet_date__gte=start,
            head__old_sheet_date__lt=end).values_list('head__old_sheet_series','nature'):
        keep(decisions,norm(key),nature)
    for effects in SourceDocumentContext.objects.filter(
            Q(effects__has_key='purchase_origin')|Q(effects__has_key='purchase_return_origin'),
            entity__in=['erp_warehouse.SourceDye'+name+'In' for name in ('Stuff','Article','Gray','Semi')]
            ).values_list('effects',flat=True).iterator():
        origin=effects.get('purchase_origin') or effects.get('purchase_return_origin') or {}
        for label,keys in effects.get('stock_rows',{}).items():
            if len(keys)==1:
                origins[label,keys[0]]=origin.get('terms') or {}
    return jobs, units, origins, decisions


def ledger_rows(period, mode):
    from .dispatch import policy
    from .book_scope import active_code
    if period.book.code != active_code():
        raise ValidationError('业务库存不属于当前账套。')
    dispatch = policy(period.book, period.starts)
    jobs,units,origins,decisions=warehouse_evidence(period)
    for family, (table, _, mat, measures) in FAMILIES.items():
        model = apps.get_model('erp_warehouse.SourceDye' + table)
        fields = model.SOURCE_FIELDS
        query = active(model.objects.all()).filter(
            old_book_date__gte=timezone.make_aware(datetime.combine(period.starts,time.min)),
            old_book_date__lt=timezone.make_aware(datetime.combine(period.ends+timedelta(days=1),time.min)))
        names = [mat, 'BookDate','BookKind','SheetKind','SheetSeries','SheetNo','DetailNo','WareHouseID',
                 'InMoney','OutMoney','Price','LotNo','JobSheetNo','SupplierID','CustomerID','ColorID',
                 'InDetailNo','ReceSheetNo','DeptID','StockUnit','StorageUnitIDs']
        names += [d + field for d in ('In','Out') for field, _ in measures if field != 'Money']
        columns = {name:fields[name] for name in names if name in fields}
        for raw in query.values('pk', *columns.values()).order_by('pk').iterator(chunk_size=2000):
            r = {k:raw[f] for k,f in columns.items()}
            code, warehouse = norm(r.get(mat)), norm(r.get('WareHouseID'))
            series = norm(r.get('SheetSeries') or r.get('SheetNo'))
            detail = norm(r.get('DetailNo') or r.get('ReceSheetNo'))
            job = norm(r.get('JobSheetNo'))
            terms=origins.get((model._meta.label,raw['pk']))
            kind = r.get('SheetKind') or r.get('BookKind')
            signed = []
            for direction in ('In','Out'):
                order=[('NetKg','kg'), ('WeightQty','kg'), ('LengthQty','米'),
                       ('Qty',norm(r.get('StockUnit')) or units.get((family,code),'kg' if family=='stuff' else '') or ''),
                       ('Rolls','卷'), ('Packs','件')]
                if terms and terms.get('stock_unit'):
                    order.sort(key=lambda item:item[1]!=terms['stock_unit'])
                for measure, unit in order:
                    qty = r.get(direction+measure)
                    if qty:
                        signed.append((direction, Decimal(str(qty)), unit))
                        break
            for direction, qty, unit in signed or [('In', ZERO, '')]:
                inbound = direction == 'In'
                action = 'pending'
                if kind in (33, 34):
                    action = 'gain' if (qty > 0) == inbound else 'loss'
                elif inbound and (qty < 0 or kind == 16):
                    action = 'purchase_return' if family not in ('product','semi') else 'sale_return'
                elif not inbound and qty < 0:
                    action = 'issue_return'
                elif inbound and (terms is not None or (family,kind) in {
                        ('stuff',13),('article',11),('gray',18)} or
                        family=='stuff' and decisions.get(series)=='purchase'):
                    action = 'purchase'
                elif inbound and family=='stuff' and decisions.get(series)=='opening':
                    action = 'opening'
                elif inbound and family in ('product','semi') and job:
                    action = 'complete'
                elif not inbound and family == 'product':
                    action = 'dispatch' if dispatch else 'sale'
                elif not inbound and family != 'product':
                    action = 'issue'
                if series.startswith(('TO','SR')) and family=='stuff' and kind != 13:
                    action = 'transfer_in' if inbound else 'transfer_out'
                action = mode.settings.get('kinds', {}).get(f'{family}:{direction}:{kind}', action)
                amount = r.get(direction+'Money')
                if not amount and r.get('Price') and qty:
                    amount = Decimal(str(r['Price'])) * abs(qty)
                facts = dict(stage=family, material=code, warehouse=warehouse, kind=action,
                             quantity=str(abs(qty)), unit=unit, series=series, detail=detail,
                             lot=norm(r.get('LotNo')), color=norm(r.get('ColorID')),
                             job=(jobs.get(series) or '') if family=='stuff' and not inbound else job,
                             supplier=norm(r.get('SupplierID')), department=norm(r.get('DeptID')),
                             customer=norm(r.get('CustomerID')), source_kind=kind, direction=direction,
                             location=norm(r.get('StorageUnitIDs')), origin=norm(r.get('InDetailNo')),
                             owner='own' if family in ('article','stuff') or terms is not None else 'unknown',
                             amount=str(cents(abs(amount))) if amount and action in ('purchase','purchase_return','gain','opening') else None)
                if terms:
                    facts['purchase_terms']=terms
                    if terms.get('stock_unit') and unit!=terms['stock_unit']:
                        facts['unit']=''
                if action.startswith('transfer'):
                    facts['transfer'] = series[2:] + '/' + code + '/' + detail.rsplit('-',1)[-1]
                key = digest([table,series,detail,direction,warehouse])
                if not series or not detail:
                    key = digest([key,raw['pk']])
                    facts['unstable'] = True
                yield StockSource(period=period, key='stock:'+key, ledger=table, ledger_pk=raw['pk'],
                                  day=day_of(r['BookDate']), facts=facts)


def incoming_dispatch(period):
    """切换月承接原发出商品剩余份额，不重复计入仓库收发或生成发货凭证。"""
    from .models import InventoryMode, VoucherGenerationLog
    from django.db.models import Sum
    first=InventoryMode.objects.filter(book=period.book,enabled=True).order_by('start').first()
    if not first or first.start!=period.starts:
        return
    rows=VoucherGenerationLog.objects.filter(voucher__book=period.book,voucher__status='posted',
        voucher__voucher_date__lt=period.starts,voucher__voided_at=None,is_active=True,rule__code='delivery-dispatch')
    used=Q(allocations__is_active=True,allocations__voucher__voided_at=None,
           allocations__rule__code__in=['delivery-cost','delivery-dispatch-return'])
    rows=rows.annotate(taken=Sum('allocations__allocated_quantity',filter=used),
                       spent=Sum('allocations__allocated_amount',filter=used)).select_related('voucher')
    for row in rows.order_by('pk'):
        left=row.allocated_quantity-(row.taken or ZERO)
        if left<=0:
            continue
        data=row.source_values
        yield StockSource(period=period,day=period.starts,ledger='LegacyDispatch',ledger_pk=row.pk,
            key='legacy-dispatch:'+str(row.pk),facts=dict(kind='dispatch_open',stage='product',owner='own',
            material=data.get('material'),unit='kg',quantity=str(left),amount=str(row.allocated_amount-(row.spent or ZERO)),
            customer=row.partner,job=data.get('project'),legacy_log=row.pk,detail=row.business_reference,
            original_day=row.voucher.voucher_date.isoformat(),direction='Out'))


def sync(period, mode):
    """锁定期间后调用。不能通过重新建流水让已匹配的原单悄悄换成另一笔。"""
    ensure_editable(period)
    old = {s.key:s for s in StockSource.objects.filter(period=period).exclude(ledger='')}
    incoming = list(ledger_rows(period, mode))
    incoming.extend(incoming_dispatch(period))
    counts = Counter(s.key for s in incoming)
    create, update = [], []
    linked = set(FinanceInvoiceAllocation.objects.filter(stock_source__period=period,
                 invoice__status='confirmed').values_list('stock_source_id',flat=True))
    linked.update(DispatchEvent.objects.filter(source__period=period, active=True).values_list('source_id',flat=True))
    linked.update(int(k) for k in DispatchEvent.objects.filter(period=period, active=True,
                  evidence__has_key='return_source').values_list('evidence__return_source',flat=True))
    for row in incoming:
        if counts[row.key] > 1:
            row.key += ':' + str(row.ledger_pk)
            row.facts['unstable'] = True
        prior = old.pop(row.key,None)
        if not prior:
            create.append(row)
        elif (prior.facts,prior.day,prior.active) != (row.facts,row.day,True):
            if prior.pk in linked:
                raise ValidationError('已匹配的收发事实变化，请撤销原匹配后重取。')
            prior.day, prior.facts, prior.ledger_pk = row.day, row.facts, row.ledger_pk
            prior.active, prior.inputs, prior.version = True, {}, prior.version+1
            update.append(prior)
        elif prior.ledger_pk != row.ledger_pk:
            prior.ledger_pk = row.ledger_pk
            update.append(prior)
    for prior in old.values():
        if prior.active:
            if prior.pk in linked:
                raise ValidationError('缺少已匹配的来源，请先处理发票或签收。')
            prior.active = False
            prior.version += 1
            update.append(prior)
    StockSource.objects.bulk_create(create, batch_size=500)
    StockSource.objects.bulk_update(update, ['day','facts','ledger_pk','active','inputs','version'],batch_size=300)


def input_rows(period, mode):
    from .models import FinanceInvoice
    rows = list(StockSource.objects.filter(period=period,active=True).order_by('day','key'))
    allocs = defaultdict(list)
    for a in FinanceInvoiceAllocation.objects.filter(stock_source__period=period,invoice__invoice_date__lte=period.ends,
            invoice__status=FinanceInvoice.Status.CONFIRMED).select_related('invoice').order_by('id'):
        allocs[a.stock_source_id].append([a.pk, str(a.quantity),str(a.net),str(a.tax),a.invoice.partner_id])
    policies = {}
    for p in MaterialPolicy.objects.filter(material__category__book=period.book, start__lte=period.starts
            ).select_related('material').order_by('start','id'):
        policies[p.material.source_archive,p.material.code] = (p.method,p.cost_by_batch)
    facts = []
    for s in rows:
        f = {**s.facts, **s.inputs, 'key':s.key, 'source':s.pk,'day':s.day.isoformat(),'version':s.version}
        f['invoices'] = allocs[s.pk]
        stage, code = f.get('stage'), f.get('material')
        f.setdefault('owner','unknown')
        archive = {'stuff':'stuff','article':'article','gray':'fabric'}.get(stage)
        default = mode.settings.get('methods',{}).get(stage,'batch' if stage in ('gray','semi') else 'monthly')
        method, by_batch = policies.get((archive,code),(default,False))
        f['method'] = 'batch' if by_batch and method=='monthly' else method
        f['range'] = mode.settings.get('warehouses',{}).get(f.get('warehouse'), 'shared')
        f['color_cost'] = stage in mode.settings.get('color_stages',[])
        facts.append(f)
    events = list(DispatchEvent.objects.filter(period=period,active=True).order_by('id').values(
        'id','source_id','kind','day','quantity','original_id','event','evidence'))
    adjustments = list(InventoryAdjustment.objects.filter(period=period).select_related('original','invoice').order_by('id'))
    prior = InventoryCostRun.objects.filter(period__book=period.book,period__is_closed=True,status='confirmed').filter(
        Q(period__year__lt=period.year) | Q(period__year=period.year,period__month__lt=period.month)
    ).order_by('-period__year','-period__month').first()
    opening = prior.snapshot['closing'] if prior else []
    data = [facts,events,opening,mode.pk,mode.settings,mode.control_level,[
        [a.pk,str(a.amount),a.distribution,a.original_id,a.targets,a.reason,a.reference,
         [a.invoice_id,a.invoice.status,a.invoice.partner_id,str(a.invoice.net),str(a.invoice.tax)] if a.invoice_id else None]
        for a in adjustments]]
    return facts, events, opening, adjustments, digest(data)


def verify_ledgers(period, mode):
    recorded = {(name,pk,facts['direction']): (day,facts) for name,pk,day,facts in
        StockSource.objects.filter(period=period,active=True).exclude(ledger='').values_list(
            'ledger','ledger_pk','day','facts')}
    from itertools import chain
    for s in chain(ledger_rows(period,mode),incoming_dispatch(period)):
        old = recorded.pop((s.ledger,s.ledger_pk,s.facts['direction']),None)
        if old and old[1].get('unstable'):
            s.facts['unstable']=True
        if old!=(s.day,s.facts):
            raise ValidationError('库存明细新增或变更，请核对库存截止及来源覆盖。')
    if recorded:
        raise ValidationError('库存明细被删除或失效，请重新核算。')
