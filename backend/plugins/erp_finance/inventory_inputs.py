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
                     InventoryAdjustment)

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


def warehouse_evidence(period, suppliers=None):
    """收发账缺少工卡、合同计量和采购性质，按原单批量补充，冲突不猜。"""
    from .models import ReceiptDecision
    from .material_items import archive_queryset
    from .stock_measure import unit
    jobs,units,decisions = {}, {}, {}
    def keep(table,key,value):
        if key:
            table[key] = value if key not in table else None
    start=timezone.make_aware(datetime.combine(period.starts,time.min))
    end=timezone.make_aware(datetime.combine(period.ends+timedelta(days=1),time.min))
    stuff=apps.get_model('erp_warehouse.SourceDyeStuffOut')
    for key,job in () if suppliers else active(stuff.objects.all()).filter(old_sheet_date__gte=start,old_sheet_date__lt=end
            ).values_list('old_sheet_series','old_job_sheet_no'):
        keep(jobs,norm(key),norm(job))
    for stage,field in [('article','old_unit'),('stuff','old_stock_unit')]:
        for code,raw in archive_queryset(stage).values_list('archive_code',field):
            keep(units,(stage,code),'kg' if stage=='stuff' and str(raw)=='1' else unit(raw))
    for key,nature in ReceiptDecision.objects.filter(book=period.book,head__old_sheet_date__gte=start,
            head__old_sheet_date__lt=end).values_list('head__old_sheet_series','nature'):
        keep(decisions,norm(key),nature)
    return jobs, units, decisions


def line_evidence(family, table, mat, ledger, period):
    """只查当期流水涉及的原单及其引用，不按相同单号或客户猜货权。"""
    from plugins.erp_base.source_context import SourceDocumentContext
    from .models import VoucherGenerationLog
    def model(name):
        return apps.get_model('erp_warehouse.SourceDye'+name)
    def owner(value):
        return {'本厂采购':'own','本厂生产':'own','自有':'own','客户来纱':'customer',
                '客户来料':'customer','客供':'customer'}.get(norm(value))
    def keep(target,k,v):
        target[k] = v if k not in target else {'conflict':'原单明细重复'}
    series=ledger.order_by().values('old_sheet_series')
    prefix=table.removesuffix('StockBook')
    lines,receipts,orders = {},{},{}
    received=model(prefix+'In')
    heads=active(received.objects.filter(old_sheet_series__in=series))
    returns={}
    evidence=SourceDocumentContext.objects.filter(entity=received._meta.label,object_id__in=heads.values('pk')).filter(
        Q(effects__has_key='purchase_origin') | Q(effects__has_key='purchase_return_origin') |
        Q(effects__has_key='material_return_origin') | Q(effects__product_dispatch_origin__purpose='delivery_return'))
    for pk,effects in evidence.values_list('object_id','effects').iterator():
        origin=effects.get('purchase_origin') or effects.get('purchase_return_origin') or {}
        if origin.get('line_id'):
            orders[origin['line_id']]=origin
        returned=effects.get('material_return_origin') or effects.get('product_dispatch_origin')
        if returned:
            returns[returned.get('detail_id',pk)]=returned['source']
    repairs=set()
    if family=='article':
        repairs.update(VoucherGenerationLog.objects.filter(voucher__book=period.book,is_active=True,
            rule__code='repair-service').values_list('source_line_pk',flat=True))
        repairs.update(SourceDocumentContext.objects.filter(entity='erp_purchase.SourceDyeArticlePurDetail',
            effects__has_key='repair_acceptance').values_list('object_id',flat=True))
    for direction in ('In','Out'):
        if direction=='Out' and family in ('gray','semi','stuff'):
            continue
        head=family=='product' and direction=='In'
        doc=model(prefix+direction+('' if head else 'Detail'))
        key='SheetSeries' if head else 'ReceSheetNo' if family in ('semi','gray') else 'DetailNo'
        columns={k:doc.SOURCE_FIELDS[k] for k in ('SheetSeries',key,mat,'JobSheetNo','YarnCategory',
            'ProjectNo','NetKg','WeightQty','PurDetailNo') if k in doc.SOURCE_FIELDS}
        lookup=Q(old_sheet_series__in=series)
        if family in ('gray','semi'):
            lookup |= Q(old_rece_sheet_no__in=ledger.order_by().values('old_rece_sheet_no'))
        for record in active(doc.objects.filter(lookup)).values('pk',*columns.values()).iterator():
            row={k:record[v] for k,v in columns.items()}
            identity=(norm(row['SheetSeries']),norm(row[key]),norm(row[mat]),direction)
            info={'doc_id':record['pk'],'owner':owner(row.get('YarnCategory')), 'job':norm(row.get('JobSheetNo')),
                  'project':norm(row.get('ProjectNo')), 'net':row.get('NetKg'),'gross':row.get('WeightQty')}
            if direction=='In' and record['pk'] in returns:
                original=returns[record['pk']]
                info['return_kind']='sale_return' if head else 'issue_return'
                info['from_id']=original.get('id')
                info['from_series']=norm(original.get('old_sheet_series'))
                info['from_detail']=norm(original.get('old_detail_no') or original.get('old_assigned_no'))
                info['receipt']=norm(original.get('old_rece_sheet_no'))
            origin=orders.get(record['pk']) if direction=='In' else None
            if origin:
                info['terms']=origin.get('terms') or {}
                if info['owner']=='customer':
                    info['conflict']='采购与客户来料货权冲突'
                else:
                    info['owner']='own'
                if (family=='article' and origin.get('entity','').endswith('ArticlePurDetail')
                        and origin['source']['id'] in repairs):
                    info['conflict']='采购行已按外修服务验收或入账'
            keep(lines,identity,info)
            if family in ('gray','semi') and identity[1]:
                keep(receipts,identity[1:3],info)
    return lines,receipts


def ledger_rows(period, mode, suppliers=None):
    from .dispatch import policy
    from .book_scope import active_code
    if period.book.code != active_code():
        raise ValidationError('业务库存不属于当前账套。')
    dispatch = policy(period.book, period.starts)
    jobs,units,decisions=warehouse_evidence(period,suppliers)
    for family, (table, _, mat, measures) in FAMILIES.items():
        model = apps.get_model('erp_warehouse.SourceDye' + table)
        fields = model.SOURCE_FIELDS
        query = active(model.objects.all()).filter(
            old_book_date__gte=timezone.make_aware(datetime.combine(period.starts,time.min)),
            old_book_date__lt=timezone.make_aware(datetime.combine(period.ends+timedelta(days=1),time.min)))
        if suppliers:
            if 'SupplierID' not in fields:
                continue
            from django.db.models.functions import Trim
            query=query.alias(_supplier_code=Trim('old_supplier_id')).filter(_supplier_code__in=suppliers)
        if not query.exists():
            continue
        names = [mat, 'BookDate','BookKind','SheetKind','SheetSeries','SheetNo','DetailNo','WareHouseID',
                 'InMoney','OutMoney','Price','LotNo','JobSheetNo','SupplierID','CustomerID','ColorID',
                 'InDetailNo','ReceSheetNo','DeptID','StockUnit','StorageUnitIDs']
        names += [d + field for d in ('In','Out') for field, _ in measures if field != 'Money']
        columns = {name:fields[name] for name in names if name in fields}
        details,receipts = line_evidence(family,table,mat,query,period)
        for raw in query.values('pk', *columns.values()).order_by('pk').iterator(chunk_size=2000):
            r = {k:raw[f] for k,f in columns.items()}
            code, warehouse = norm(r.get(mat)), norm(r.get('WareHouseID'))
            series = norm(r.get('SheetSeries') or r.get('SheetNo'))
            detail = norm(r.get('DetailNo') or r.get('ReceSheetNo'))
            job = norm(r.get('JobSheetNo'))
            kind = r.get('SheetKind') or r.get('BookKind')
            signed = []
            for direction in ('In','Out'):
                evidence=details.get((series,detail,code,direction),{})
                terms=evidence.get('terms')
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
                evidence=details.get((series,detail,code,direction),{})
                terms=evidence.get('terms')
                job = norm(r.get('JobSheetNo')) or evidence.get('job','')
                receipt = norm(r.get('ReceSheetNo'))
                prev=receipts.get((receipt,code),{}) if not inbound else {}
                owner = evidence.get('owner') or prev.get('owner') or ('own' if family in ('article','stuff') else 'unknown')
                issue=evidence.get('conflict') or prev.get('conflict')
                if family=='product' and unit=='kg':
                    net,gross=r.get(direction+'NetKg'),r.get(direction+'WeightQty')
                    if net==0 or (net and gross and (abs(net)>abs(gross) or net*gross<0)) or (
                            evidence.get('net') is not None and evidence['net']!=net):
                        issue='净重、毛重或原单与流水不一致'
                action = 'pending'
                if evidence.get('return_kind'):
                    action=evidence['return_kind']
                elif kind in (33, 34):
                    action = 'gain' if (qty > 0) == inbound else 'loss'
                elif inbound and family=='semi' and kind==13:
                    action='issue_return'
                elif inbound and family in ('semi','gray') and kind==15:
                    action='sale_return'
                elif inbound and (qty < 0 or kind == 16):
                    action = 'purchase_return' if terms is not None or family not in ('product','semi') else 'sale_return'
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
                    action = 'dispatch' if dispatch and owner != 'customer' else 'sale'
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
                             location=norm(r.get('StorageUnitIDs')), origin=receipt if family in ('semi','gray') and (not inbound or kind==16) else norm(r.get('InDetailNo')),
                             owner=owner,
                             amount=str(cents(abs(amount))) if amount and action in ('purchase','purchase_return','gain','opening') else None)
                if family=='product' and evidence.get('doc_id'):
                    facts['document_id']=evidence['doc_id']
                if evidence.get('return_kind'):
                    if family=='product':
                        facts['from_id']=evidence.get('from_id')
                    facts.update(from_series=evidence['from_series'],from_detail=evidence['from_detail'],
                                 origin=evidence['receipt'] or facts['origin'])
                if issue:
                    facts.update(kind='pending',problem=issue)
                    if family=='product' and unit=='kg':
                        facts.update(net_weight=str(net) if net is not None else None,
                                     gross_weight=str(gross) if gross is not None else None)
                if family=='article':
                    facts['project']=evidence.get('project','')
                if terms and terms.get('stock_quantity') and abs(qty)!=abs(number(terms['stock_quantity'])):
                    facts.update(kind='pending',problem='实收量与采购计量依据不一致')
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


def expense_distribution(text, amount):
    """单卡或从费用表粘贴的逐卡分配。比例采用累计取整，差额留待分配。"""
    rows = [r.strip() for r in text.splitlines() if r.strip()]
    if len(rows) == 1 and '=' not in rows[0] and len(rows[0]) <= 80:
        return {'job': rows[0]}
    shares, allocated, total = {}, ZERO, ZERO
    percent = rows[0].endswith('%')
    for row in rows:
        job, _, value = (part.strip() for part in row.partition('='))
        if not job or len(job)>80 or job in shares or not value or value.endswith('%') != percent:
            raise ValidationError('请每行填写不同的工卡号=金额或工卡号=比例%，同一分配请使用同一种口径。')
        part = number(value.removesuffix('%'))
        total += part
        if part <= 0 or total > (100 if percent else amount) or (not percent and part != cents(part)):
            raise ValidationError('请核对分配金额或比例，金额精确到分，合计不能超过本笔费用。')
        due = cents(amount * total / 100) if percent else total
        shares[job] = str(due - allocated)
        allocated = due
    if allocated < amount:
        shares[''] = str(amount - allocated)
    return {'job_shares': shares}


def production_expenses(period):
    """只承接已过账的生产成本借方，按分录取一次，不再计入归集前的制造费用。"""
    from .models import VoucherLine, VoucherGenerationLog
    posted=VoucherGenerationLog.objects.filter(voucher__period=period,voucher__status='posted',
        is_active=True,rule__code__in=['payroll','overhead','outwork','semi-outwork'])
    jobs = {}
    for pk, values in posted.values_list('voucher_id', 'source_values'):
        # 历史汇总凭证没有逐行来源对应关系，保留金额待分配。
        jobs[pk] = {} if pk in jobs else values
    lines=VoucherLine.objects.filter(voucher_id__in=posted.values('voucher_id'),account__code__startswith='5001').exclude(debit=0)
    for line in lines.select_related('voucher').order_by('pk'):
        values = jobs[line.voucher_id]
        shares = values.get('job_shares')
        if shares and sum(number(v) for v in shares.values()) != line.debit:
            raise ValidationError('费用分录已变更，请重新核实工卡分配。')
        yield StockSource(period=period,day=line.voucher.voucher_date,key='expense:'+str(line.pk),
            ledger='VoucherLine',ledger_pk=line.pk,facts=dict(kind='expense',direction='Cost',owner='own',
                job=values.get('job') or values.get('settlement', {}).get('job', ''), **({'job_shares': shares} if shares else {}), quantity='0',amount=str(line.debit),series=str(line.voucher.draft_no),
                detail=str(line.line_no),evidence=line.summary))


def sync(period, mode, suppliers=None):
    """锁定期间后调用。不能通过重新建流水让已匹配的原单悄悄换成另一笔。"""
    ensure_editable(period)
    existing = StockSource.objects.filter(period=period).exclude(ledger='')
    if suppliers:
        existing=existing.filter(facts__supplier__in=suppliers)
    old = {s.key:s for s in existing}
    incoming = list(ledger_rows(period, mode, suppliers))
    if not suppliers:
        incoming.extend(incoming_dispatch(period))
        incoming.extend(production_expenses(period))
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
            metadata_only = (prior.active and prior.day==row.day and
                {k:v for k,v in row.facts.items() if k not in ('document_id','from_id')}==
                {k:v for k,v in prior.facts.items() if k not in ('document_id','from_id')})
            if prior.pk in linked and not metadata_only:
                raise ValidationError('已匹配的收发事实变化，请撤销原匹配后重取。')
            prior.day, prior.facts, prior.ledger_pk = row.day, row.facts, row.ledger_pk
            prior.active, prior.version = True, prior.version+1
            if not metadata_only:
                prior.inputs={}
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


def previous_closing(period):
    prior = InventoryCostRun.objects.filter(period__book=period.book,period__is_closed=True,status='confirmed').filter(
        Q(period__year__lt=period.year) | Q(period__year=period.year,period__month__lt=period.month)
    ).order_by('-period__year','-period__month').first()
    return prior.snapshot['closing'] if prior else []


def processing_deliveries(period, facts):
    """客户成品不计存货。只有整张工卡完工与已入账加工交付相符时结转本厂成本。"""
    from .models import VoucherGenerationLog

    groups = defaultdict(list)
    for f in facts:
        if f.get('stage') == 'product' and f.get('job'):
            groups[f['job']].append(f)
    candidates = {job: rows for job, rows in groups.items()
                  if any(f.get('owner') == 'customer' and f['kind'] == 'complete' for f in rows)}
    if not candidates:
        return
    sources = VoucherGenerationLog.objects.filter(
        voucher__period=period, voucher__status='posted', voucher__voided_at=None, is_active=True,
        rule__code='delivery', source_values__finance_trade='processing',
        source_line_pk__in=[f['document_id'] for rows in candidates.values() for f in rows if f.get('document_id')
                            and f['kind'] == 'sale'])
    confirmed = {(line, job): pk for line, job, pk in sources.values_list(
        'source_line_pk', 'source_values__project_code', 'pk')}
    for job, rows in candidates.items():
        sold = [f for f in rows if f['kind'] == 'sale']
        if (not sold or len({f.get('document_id') for f in sold}) != len(sold)
                or any(f['owner'] != 'customer' or f['kind'] not in ('complete', 'sale')
                           or not f.get('material') or not f.get('unit') or number(f['quantity']) <= 0
                           or f.get('unstable') and not f.get('evidence') for f in rows)
                or len({(f['material'], f['unit'], f.get('color')) for f in rows}) != 1
                or sum(number(f['quantity']) for f in sold) != sum(
                    number(f['quantity']) for f in rows if f['kind'] == 'complete')
                or any((f.get('document_id'), job) not in confirmed for f in sold)):
            continue
        for f in sold:
            f['processing'] = confirmed[f['document_id'], job]


def input_rows(period, mode):
    from .models import FinanceInvoice
    rows = list(StockSource.objects.filter(period=period,active=True).order_by('day','key'))
    allocs = defaultdict(list)
    for a in FinanceInvoiceAllocation.objects.filter(stock_source__period=period,invoice__invoice_date__lte=period.ends,
            invoice__status=FinanceInvoice.Status.CONFIRMED).select_related('invoice').order_by('id'):
        allocs[a.stock_source_id].append([a.pk, str(a.quantity),str(a.net),str(a.tax),a.invoice.partner_id])
    facts = []
    for s in rows:
        f = {**s.facts, **s.inputs, 'key':s.key, 'source':s.pk,'day':s.day.isoformat(),'version':s.version}
        f['invoices'] = allocs[s.pk]
        if f.get('job_shares'):
            for i, (job, amount) in enumerate(sorted(f.pop('job_shares').items()), 1):
                if number(amount):
                    facts.append(dict(f, key=f"{s.key}:{i}", job=job, amount=amount))
            continue
        stage, code = f.get('stage'), f.get('material')
        f.setdefault('owner','unknown')
        default = mode.settings.get('methods',{}).get(stage,'batch' if stage in ('gray','semi') else 'monthly')
        method = mode.settings.get('material_methods',{}).get(stage,{}).get(code, default)
        if f.get('assignment'):
            facts.append(f)
            continue
        f['method'] = method
        f['range'] = mode.settings.get('warehouses',{}).get(f.get('warehouse'), 'shared')
        f['color_cost'] = stage in mode.settings.get('color_stages',[])
        facts.append(f)
    processing_deliveries(period, facts)
    events = list(DispatchEvent.objects.filter(period=period,active=True).order_by('id').values(
        'id','source_id','kind','day','quantity','original_id','event','evidence'))
    adjustments = list(InventoryAdjustment.objects.filter(period=period).select_related('original','invoice').order_by('id'))
    opening = previous_closing(period)
    data = ['inventory-v2',facts,events,opening,mode.pk,mode.settings,mode.control_level,[
        [a.pk,str(a.amount),a.distribution,a.original_id,a.targets,a.reason,a.reference,
         [a.invoice_id,a.invoice.status,a.invoice.partner_id,str(a.invoice.net),str(a.invoice.tax)] if a.invoice_id else None]
        for a in adjustments]]
    return facts, events, opening, adjustments, digest(data)


def verify_ledgers(period, mode):
    recorded = {(name,pk,facts['direction']): (day,facts) for name,pk,day,facts in
        StockSource.objects.filter(period=period,active=True).exclude(ledger='').values_list(
            'ledger','ledger_pk','day','facts')}
    from itertools import chain
    for s in chain(ledger_rows(period,mode),incoming_dispatch(period),production_expenses(period)):
        old = recorded.pop((s.ledger,s.ledger_pk,s.facts['direction']),None)
        if old and old[1].get('unstable'):
            s.facts['unstable']=True
        if old!=(s.day,s.facts):
            raise ValidationError('库存明细新增或变更，请核对库存截止及来源覆盖。')
    if recorded:
        raise ValidationError('库存明细被删除或失效，请重新核算。')
