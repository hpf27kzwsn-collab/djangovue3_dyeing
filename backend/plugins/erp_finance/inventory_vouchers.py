"""月末成本分配转换为本账套的只读草稿。预览不申请凭证号。"""
from django.core.exceptions import ValidationError, ObjectDoesNotExist
from django.db import transaction

from . import posting, configuration
from .inventory_inputs import number, digest, ZERO, cents
from .inventory_costing import verify
from .models import (Account, AuxItem, Voucher, VoucherWord, VoucherRule, VoucherGenerationLog,
                     InventoryCostLine, DispatchEvent)
from .partners import resolve_partner

TITLES = {'purchase':'采购入库','purchase_return':'采购退货','issue':'生产领用','issue_return':'生产退料',
          'complete':'完工入库','processing':'来料加工成本','sale':'直销成本','dispatch':'发出商品','sign':'签收成本',
          'sale_return':'销售实退','gain':'盘盈','loss':'盘亏','adjust':'成本调整',
          'transfer_out':'跨范围调出','transfer_in':'跨范围调入','pending':'待核实','settle':'暂估到票结算'}
SKIP = {'wip_transfer','external','opening','wip_open','expense','dispatch_open'}
DEFAULTS = {'stuff':'140302','article':'140303','gray':'140301','semi':'1405','product':'1405',
            'wip':'500101','overhead':'510101','sales':'640102','processing':'640101','dispatch':'1406','tax':'22210101',
            'estimate':'220202','payable':'220201','receivable':'1122','income':'600102','vat':'22210107'}


class Mapping:
    def __init__(self, book, period, mode):
        self.book = book
        self.settings = configuration.effective(book,period.starts)
        self.codes = {**DEFAULTS,**mode.settings.get('accounts',{})}
        self.custom = mode.settings.get('accounts',{})
        self.accounts = {a.code:a for a in Account.objects.filter(book=book,enabled=True,children__isnull=True)}
        categories = dict(book.auxcategory_set.values_list('code','pk'))
        needed = {'department'}
        for account in self.accounts.values():
            dims = configuration.dimensions(self.settings, account)
            if dims is not None:
                needed.update(dims)
            else:
                needed.update(k for k, pk in categories.items() if pk in account.aux_category_ids)
        if any(spec.get('items') for spec in self.settings.get('materials', {}).values()):
            needed.add('material')
        items = AuxItem.objects.filter(category__book=book, enabled=True,
            category__code__in=needed & {'material','project','department'}).select_related('category')
        self.items = {(i.category.code,i.source_archive,i.code):i for i in items}
        self.partners = {}
        self.by_id={a.pk:a for a in self.accounts.values()}
        self.item_by_id = {i.pk:i for i in self.items.values()}
        self.references=(self.settings,categories,self.by_id,self.item_by_id)

    def partner(self,f,role='supplier'):
        code = f.get(role)
        if not code:
            raise ValidationError('待绑定供应商' if role=='supplier' else '待绑定客户')
        day = f['day']
        if (role,code,day) not in self.partners:
            partner = resolve_partner(self.book,role,code,day=day)
            self.partners[role,code,day] = partner
            self.item_by_id[partner.pk] = partner
        return self.partners[role,code,day]

    def entry(self, f, role, side, amount, qty=ZERO, aux=None):
        stage = f.get('stage')
        code = self.codes.get(stage if role=='inventory' else role)
        account = self.accounts.get(code)
        archive = stage if stage in ('article','stuff') else 'fabric'
        mat = self.items.get(('material',archive,f.get('material')))
        if role=='inventory' and stage in ('stuff','article','gray') and stage not in self.custom:
            kind = {'gray':'fabric-in','stuff':'stuff-in','article':'article-in'}[stage]
            spec = self.settings.get('materials',{}).get(kind,{})
            pk = configuration.material_account(spec, f.get('material'), mat)
            pk = pk or spec.get('account')
            if pk:
                account = self.by_id.get(pk)
        elif role in ('wip','overhead') and role not in self.custom:
            key={'stuff':'stuff-cost','article':'article-cost','gray':'fabric-cost'}.get(stage,'overhead')
            if stage=='article' and role=='wip': key='stuff-cost'
            pk=self.settings.get('cost',{}).get(key)
            if pk:
                account=self.by_id.get(pk)
        elif role=='inventory' and stage not in self.custom:
            pk=self.settings.get('cost',{}).get('production-transfer')
            if pk:
                account=self.by_id.get(pk)
        if not account:
            raise ValidationError('请配置明细科目 '+str(code or role))
        dims = configuration.dimensions(self.settings,account)
        candidates = {'project':self.items.get(('project','',f.get('project'))),
                      'department':self.items.get(('department','',f.get('department'))),'material':mat}
        if aux:
            candidates[aux.category.code] = aux
        automatic = {'overhead':{'department'},
                     'payable':{'supplier'},'estimate':{'supplier'},'receivable':{'customer'}}
        selected = [item.pk for name,item in candidates.items() if item and (
                    name in dims if dims is not None else name in automatic.get(role,set()) or
                    item.category_id in account.aux_category_ids)]
        if role in ('payable','estimate') and (not aux or aux.pk not in selected):
            raise ValidationError('应付科目需要供应商辅助')
        if qty and account.is_quantity and account.unit!=f.get('unit'):
            raise ValidationError('库存基本单位与科目不一致')
        return {'account':account.pk,'code':account.code,side:amount,'quantity':qty if account.is_quantity else ZERO,
                'aux_items':selected}

    def build(self, row):
        f, kind, qty, amount = row.basis,row.purpose,row.quantity,row.amount
        if amount is None:
            raise ValidationError('金额待补或上游未完成')
        if kind in ('transfer_in','transfer_out') and not f.get('internal'):
            if 'transfer' not in self.codes:
                raise ValidationError('请确认跨范围调拨科目')
        if kind in ('issue','issue_return','complete') and f.get('stage')!='article' and not f.get('job'):
            raise ValidationError('待补工卡')
        lines = []
        partner = None
        def add(role, side, value, quantity=ZERO):
            if value:
                lines.append(self.entry(f,role,side,value,quantity,partner))
        if kind in ('purchase','purchase_return'):
            partner = self.partner(f)
            if any(r[4]!=partner.pk for r in f.get('invoices',[])):
                raise ValidationError('已匹配发票的供应商与当前绑定不一致')
            direction = -1 if kind=='purchase_return' else 1
            add('inventory','debit',amount*direction,qty*direction)
            tax = number(f.get('tax'))
            billed = number(f.get('net'))
            add('tax','debit',tax)
            add('payable','credit',billed+tax)
            add('estimate','credit',amount*direction-billed)
        elif kind=='settle':
            partner=self.partner(f)
            if partner.pk!=f['supplier_id']:
                raise ValidationError('暂估供应商关联已变化')
            add('estimate','debit',number(f['estimated']))
            for target,value in f['distribution'].items():
                if number(value):
                    dest = {**f,**f['targets'][target]['basis']}
                    lines.append(self.entry(dest,target.partition(':')[0],'debit',number(value)))
            add('tax','debit',number(f['tax']))
            add('payable','credit',amount)
        elif kind=='processing':
            add('processing', 'debit', amount)
            add('wip', 'credit', amount)
        elif kind=='adjust':
            partner = self.partner(f) if f.get('supplier') else None
            add(f['role'],'debit',amount)
            add('estimate' if f.get('resolution') and partner else 'variance','credit',amount)
        else:
            production = 'overhead' if f.get('stage')=='article' and not f.get('job') else 'wip'
            pair = {'issue':(production,'inventory'),'issue_return':('inventory',production),
                    'complete':('inventory','wip'),'sale':('sales','inventory'),
                    'dispatch':('dispatch','inventory'),'sign':('sales','dispatch'),
                    'sale_return':('inventory',f.get('return_from','sales')),
                    'gain':('inventory','gain'),'loss':('loss','inventory'),
                    'transfer_in':('inventory','transfer'),'transfer_out':('transfer','inventory')}.get(kind)
            if not pair:
                raise ValidationError('待核实业务性质')
            add(pair[0],'debit',amount,qty)
            add(pair[1],'credit',amount,qty)
        if len(lines)<2 or sum(l.get('debit',ZERO)-l.get('credit',ZERO) for l in lines):
            raise ValidationError('分录金额不平或为零')
        return lines,partner


def pending_lines(period):
    from .models import InventoryAdjustment
    resolved = InventoryAdjustment.objects.filter(original__amount=None,period__book=period.book,
        period__inventorycostrun__status='confirmed',reversal=None,inventoryadjustment=None,
        period__year__lte=period.year).exclude(period__year=period.year,period__month__gt=period.month)
    from collections import defaultdict
    allocated = defaultdict(lambda:ZERO)
    for pk,qty in InventoryCostLine.objects.filter(run__period__book=period.book,run__status='confirmed',
            basis__has_key='assignment',run__period__year__lte=period.year).exclude(
            run__period__year=period.year,run__period__month__gt=period.month).values_list('basis__assignment','quantity'):
        allocated[pk]+=qty
    done=[pk for pk,qty in InventoryCostLine.objects.filter(pk__in=allocated).values_list('pk','quantity') if allocated[pk]>=qty]
    matched = InventoryCostLine.objects.filter(run__period__book=period.book,run__status='confirmed',
        basis__has_key='resolved_source',run__period__year__lte=period.year).exclude(
        run__period__year=period.year,run__period__month__gt=period.month).values_list('basis__resolved_source',flat=True)
    return InventoryCostLine.objects.exclude(source_id__in=[pk for pk in matched if pk]).exclude(pk__in=done).filter(run__period__book=period.book,run__status='confirmed',
        run__period__year__lte=period.year).exclude(run__period__year=period.year,
        run__period__month__gt=period.month).exclude(pk__in=resolved.values('original_id')).exclude(purpose__in=SKIP).exclude(
        basis__internal=True, basis__has_key='internal').exclude(amount=0).exclude(
        pk__in=VoucherGenerationLog.objects.filter(is_active=True,inventory_line__isnull=False).values('inventory_line_id')
    ).select_related('run').defer('run__snapshot','run__closing').order_by('pk')


def combined(entries):
    # 月末库存分录均为本位币，数量单位已在 entry 与科目核对。
    totals={}
    for entry in entries:
        side='debit' if 'debit' in entry else 'credit'
        key=(entry['account'],side,entry[side]<0,tuple(sorted(entry['aux_items'])))
        if key not in totals:
            totals[key]=entry.copy()
        else:
            totals[key][side]+=entry[side]
            totals[key]['quantity']+=entry['quantity']
    return list(totals.values())


def trial_warnings(period, mode, run):
    """只查本次有金额的业务，复用制证映射，提醒不影响计价确认。"""
    mapping = Mapping(period.book,period,mode)
    messages = {}
    lines = run.lines.exclude(purpose__in=SKIP).exclude(amount__isnull=True).exclude(amount=0)
    for line in lines.iterator():
        if line.basis.get('internal'):
            continue
        try:
            mapping.build(line)
        except (ValidationError, ObjectDoesNotExist) as exc:
            for message in set(exc.messages if isinstance(exc, ValidationError) else [str(exc)]):
                counts = messages.setdefault(message, {})
                title = TITLES.get(line.purpose, line.purpose)
                counts[title] = counts.get(title, 0) + 1
    return [f"{message}（{'、'.join(f'{title} {n} 行' for title, n in sorted(counts.items()))}）"
            for message, counts in sorted(messages.items())]


def make_groups(period,mode,run):
    mapping = Mapping(period.book,period,mode)
    groups, missing = {}, []
    for line in pending_lines(period):
        f = line.basis
        try:
            entries,partner = mapping.build(line)
            key = digest([line.purpose,line.run_id,partner.pk if partner else None,f.get('department'),
                          line.group_key, f.get('job')])
            group = groups.setdefault(key,dict(key=key,title=TITLES[line.purpose],rows=[],entries=[],partner=partner))
            if line.purpose == 'settle' or line.purpose == 'purchase' and number(f.get('net')):
                # 合并前记录正式应付。采购的另一条贷方是未到票暂估。
                payable = next(e for e in entries if 'credit' in e)
                group['payable'] = {'finance_accounts': {'credit': payable['account']},
                                    'finance_aux': {'credit': payable['aux_items']}}
            group['rows'].append(line)
            group['entries'].extend(entries)
        except (ValidationError,ObjectDoesNotExist) as exc:
            missing.append({'line':line.pk,'key':line.key,'message':str(exc)})
    for key,g in list(groups.items()):
        try:
            g['entries']=combined(g['entries'])
            g['bundle']=digest([g['title'],g['rows'][0].run_id,g['partner'].pk if g['partner'] else None,
                [(e['account'],'debit' in e,(e.get('debit') or e.get('credit'))<0,sorted(e['aux_items'])) for e in g['entries']]])
            posting.validated_lines(Voucher(book=period.book,period=period,summary=g['title']),
                                                   g['entries'],references=mapping.references)
        except ValidationError as exc:
            missing.extend({'line':r.pk,'key':r.key,'message':str(exc)} for r in g['rows'])
            del groups[key]
    return groups,missing,mapping.references


def public_groups(groups):
    return [dict(key=k,bundle=g['bundle'],title=g['title'],sources=[r.basis.get('detail') or r.key for r in g['rows']],reference=' · '.join(filter(None,[
                g['partner'].name if g['partner'] else '',g['rows'][0].basis.get('series'),
                g['rows'][0].basis.get('job'),g['rows'][0].basis.get('material')])),lines=g['entries'],rows=[r.pk for r in g['rows']],
            debit=sum(l.get('debit',ZERO) for l in g['entries']),
            credit=sum(l.get('credit',ZERO) for l in g['entries'])) for k,g in groups.items()]


def preview(period,mode,run):
    verify(run,mode)
    groups,missing,refs = make_groups(period,mode,run)
    public = public_groups(groups)
    hashes={g['key']:digest(g) for g in public}
    return dict(groups=public,missing=missing,digest=digest([period.pk,run.pk,hashes,missing]))


def draft(period,actor,word,group):
    """生成请求在账套锁内重新校验了全部分录。每组先准备，整批写入。"""
    voucher=Voucher(book=period.book,period=period,voucher_word=word,voucher_date=period.ends,
        summary=group['title'],creator=actor,modifier=actor,dept_belong_id=actor.dept_id,
        attachment_count=0,is_readonly_source=True)
    for line in group['prepared'][0]:
        line.voucher=voucher
    return voucher


def revenue_draft(period,actor,word,summary,lines):
    voucher = posting.save_draft(period.book_id,actor,dict(period=period.pk,voucher_word=word,
        voucher_date=period.ends,summary=summary,attachment_count=0,lines=lines))
    voucher.is_readonly_source=True
    voucher.save(update_fields=['is_readonly_source'])
    return voucher


def voucher_hash(voucher):
    return digest(list(voucher.lines.order_by('line_no').values_list('account_id','debit','credit','quantity','aux_key')))


def generate(period,mode,run,actor,data):
    verify(run,mode)
    selected = data.get('groups')
    categories = data.get('categories')
    excluded = data.get('exclude',[])
    if categories is not None:
        if (not isinstance(categories,list) or not categories or not isinstance(excluded,list) or
                not all(isinstance(v,str) for v in categories+excluded)):
            raise ValidationError('请选择凭证分类。')
    elif not isinstance(selected,list) or not selected or not all(isinstance(v,str) for v in selected):
        raise ValidationError('请选择本次生成的凭证组。')
    token = data.get('digest')
    if not isinstance(token,str) or len(token)!=64:
        raise ValidationError('请重新预览本期成本凭证。')
    prior = VoucherGenerationLog.objects.filter(voucher__period=period,is_active=True,inventory_line__isnull=False,
            source_values__preview=token).select_related('voucher')
    if categories is not None:
        prior = prior.filter(voucher__summary__in=categories).exclude(source_values__group__in=excluded)
        groups,missing,refs = make_groups(period,mode,run)
        excluded=set(excluded)
        selected=[key for key,g in groups.items() if g['title'] in categories and key not in excluded]
        selected.extend(dict.fromkeys(log.source_values['group'] for log in prior))
        if not selected or len(selected)!=data.get('count'):
            raise ValidationError('分类所含凭证组已变化，请重新预览。')
    else:
        prior=prior.filter(source_values__group__in=selected)
    done = {log.source_values['group']:str(log.voucher.draft_no) for log in prior}
    if any(log.voucher.voucher_word_id!=data.get('voucher_word') for log in prior):
        raise ValidationError('该次提交已使用其他凭证字。')
    if set(done)==set(selected):
        return {'drafts':done,'failures':[]}
    if categories is None:
        groups,missing,refs = make_groups(period,mode,run)
    public=public_groups(groups)
    requested=set(selected)-done.keys()
    if requested-groups.keys():
        raise ValidationError('部分来源已变化，请重新预览。')
    # 部分成功后重试，只可继续处理同一批请求内内容完全相同的剩余组。
    signature=digest(sorted(set(selected)))
    hashes={g['key']:digest(g) for g in public}
    for log in prior:
        old=log.source_values
        if old.get('selection')!=signature:
            raise ValidationError('续办凭证组已变化，请重新预览。')
        hashes[old['group']]=old['group_hash']
    if token!=digest([period.pk,run.pk,hashes,missing]):
        raise ValidationError('预览内容变化，请重新预览。')
    word = VoucherWord.objects.filter(book=period.book,pk=data.get('voucher_word')).first()
    if not word:
        raise ValidationError('请选择本账套凭证字。')
    failures, prepared = [], {}
    rule,_ = VoucherRule.objects.get_or_create(book=period.book,code='inventory-month',
                                               defaults={'name':'月末存货成本'})
    if not rule.enabled:
        raise ValidationError('库存凭证规则未启用')
    invoice_rule=VoucherRule.objects.filter(book=period.book,code='invoice',enabled=True).first()
    posting.check_date(period,period.ends)
    bundles={}
    for key in dict.fromkeys(selected):
        if key in done:
            continue
        g=groups[key]
        bundle=bundles.setdefault(g['bundle'],dict(title=g['title'],rows=[],entries=[],keys=[]))
        bundle['rows'].extend(g['rows'])
        bundle['entries'].extend(g['entries'])
        bundle['keys'].append(key)
    for key,g in bundles.items():
        try:
            g['entries']=combined(g['entries'])
            g['prepared']=posting.validated_lines(Voucher(book=period.book,period=period,summary=g['title']),
                                                   g['entries'],references=refs)
            if not invoice_rule and any(r.purpose=='settle' or r.purpose=='purchase' and
                    number(r.basis.get('net')) for r in g['rows']):
                raise ValidationError('发票凭证规则未启用')
            prepared[key]=draft(period,actor,word,g)
        except (ValidationError,ObjectDoesNotExist) as exc:
            failures.extend({'group':k,'message':str(exc)} for k in g['keys'])
    Voucher.objects.bulk_create(list(prepared.values()),batch_size=300)
    lines,items=[],[]
    for key in prepared:
        validated,aux=bundles[key]['prepared']
        lines.extend(validated)
        items.extend(aux)
    posting.insert_lines(lines,items)
    from collections import defaultdict
    from .models import VoucherLine
    values=defaultdict(list)
    for pk,*entry in VoucherLine.objects.filter(voucher_id__in=[v.pk for v in prepared.values()]).order_by(
            'voucher_id','line_no').values_list('voucher_id','account_id','debit','credit','quantity','aux_key'):
        values[pk].append(entry)
    logs=[]
    for key,v in ((k,v) for b,v in prepared.items() for k in bundles[b]['keys']):
        g=groups[key]
        fingerprint=digest(values[v.pk])
        for row in g['rows']:
            partner = g['partner']
            amounts = [('invoice' if row.purpose=='settle' else 'cost',row.amount)]
            if row.purpose=='purchase' and number(row.basis.get('net')):
                amounts = [('invoice',number(row.basis['net'])+number(row.basis['tax'])),
                           ('estimate',row.amount-number(row.basis['net']))]
            for role,amount in amounts:
                if not amount:
                    continue
                line_rule = invoice_rule if role=='invoice' else rule
                logs.append(VoucherGenerationLog(voucher=v,rule=line_rule,inventory_line=row,
                    idempotency_key=f'inventory:{period.book_id}:{row.run.period_id}:{digest([row.key,role])}',
                    source_number=(row.basis.get('series') or '')[:80],
                    business_reference=(row.basis.get('detail') or row.key)[:100],allocated_amount=amount,
                    allocated_quantity=(number(row.basis['quantity'])-number(row.basis['billed']) if row.purpose=='settle' else
                        number(row.basis['billed']) if role=='invoice' else
                        row.quantity-number(row.basis['billed']) if role=='estimate' else row.quantity),
                    partner_item=partner,partner=partner.code if partner else '',
                    source_values={'inventory':True,'hash':fingerprint,'preview':token,'group':key,'role':role,
                        'selection':signature,'group_hash':hashes[key],
                        **(g['payable'] if role=='invoice' else {})}))
        done[key]=str(v.draft_no)
    VoucherGenerationLog.objects.bulk_create(logs,batch_size=500)
    return {'drafts':done,'failures':failures}


def signed_revenue(period,actor,event,f,data):
    from .inventory_mode import resolve_mode
    mapping = Mapping(period.book,period,resolve_mode(period.book,period.starts))
    customer = mapping.partner({**f,'day':event.day},'customer')
    net,tax = number(data['net']),number(data.get('tax'))
    if net<=0 or tax<0 or cents(net)!=net or cents(tax)!=tax:
        raise ValidationError('请核实签收收入和税额。')
    word = VoucherWord.objects.filter(book=period.book,pk=data.get('voucher_word')).first()
    rule = VoucherRule.objects.filter(book=period.book,code='delivery',enabled=True).first()
    if not rule or not word:
        raise ValidationError('请配置收入规则与凭证字。')
    lines = [mapping.entry(f,'receivable','debit',net+tax,aux=customer),
             mapping.entry(f,'income','credit',net,aux=customer)]
    if tax:
        lines.append(mapping.entry(f,'vat','credit',tax,aux=customer))
    v = revenue_draft(period,actor,word.pk,'发货签收收入',lines)
    v.voucher_date=event.day
    v.save(update_fields=['voucher_date'])
    VoucherGenerationLog.objects.create(voucher=v,rule=rule,partner_item=customer,partner=customer.code,
        idempotency_key=f'month-sign:{event.pk}',business_reference=event.event[:100],
        allocated_quantity=number(data['billing_quantity']) if data.get('billing_quantity') else event.quantity,
        allocated_amount=net+tax,source_values={'sign_event':event.pk,'hash':voucher_hash(v),
          'cost_weight':str(event.quantity),'invoice_unit':data.get('billing_unit') or f.get('unit'),
          'material_code':f.get('material'),
          'finance_accounts':{'debit':lines[0]['account'],'income':lines[1]['account'],
                              **({'tax':lines[2]['account']} if tax else {})},
          'finance_aux':{'debit':lines[0]['aux_items'],'income':lines[1]['aux_items']},
          'finance_price':{'net':str(net),'tax':str(tax)}})
    return v.pk


def monthly_logs(rows):
    return rows.select_related('inventory_line__run__period').defer(
        'inventory_line__run__snapshot','inventory_line__run__closing')


def validate_monthly(voucher, logs=None, signatures=None):
    if logs is None:
        logs=list(monthly_logs(voucher.generation_rows.filter(is_active=True)))
    if not any(log.inventory_line_id or log.source_values.get('sign_event') for log in logs):
        return False
    fingerprint=digest([(line.account_id,line.debit,line.credit,line.quantity,line.aux_key)
                        for line in voucher.lines.all()])
    for log in logs:
        if log.source_values.get('hash')!=fingerprint:
            raise ValidationError('凭证分录与生成时不一致。')
        if log.inventory_line_id:
            run=log.inventory_line.run
            if run.status!='confirmed' or run.period.starts>voucher.period.starts or run.period.book_id!=voucher.book_id:
                raise ValidationError('库存计价已撤销或不属于当前账套。')
        elif signatures is not None:
            if (log.source_values.get('sign_event'),voucher.pk) not in signatures:
                raise ValidationError('签收事件已撤销或与收入凭证不一致。')
        elif not DispatchEvent.objects.filter(pk=log.source_values.get('sign_event'),active=True,
                                                period=voucher.period,period__book_id=voucher.book_id,
                                                evidence__revenue=voucher.pk,kind='sign').exists():
            raise ValidationError('签收事件已撤销。')
    return True
