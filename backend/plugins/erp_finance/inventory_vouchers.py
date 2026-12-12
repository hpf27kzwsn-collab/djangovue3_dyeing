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
          'complete':'完工入库','sale':'直销成本','dispatch':'发出商品','sign':'签收成本',
          'sale_return':'销售实退','gain':'盘盈','loss':'盘亏','adjust':'成本调整',
          'transfer_out':'跨范围调出','transfer_in':'跨范围调入','pending':'待核实','settle':'暂估到票结算'}
SKIP = {'external','opening','wip_open','expense','dispatch_open'}
DEFAULTS = {'stuff':'140302','article':'140303','gray':'140301','semi':'1405','product':'1405',
            'wip':'500101','overhead':'510101','sales':'640102','dispatch':'1406','tax':'22210101',
            'estimate':'220202','payable':'220201','receivable':'1122','income':'600102','vat':'22210107'}


class Mapping:
    def __init__(self, book, period, mode):
        self.book = book
        self.settings = configuration.effective(book,period.starts)
        self.codes = {**DEFAULTS,**mode.settings.get('accounts',{})}
        self.custom = mode.settings.get('accounts',{})
        self.accounts = {a.code:a for a in Account.objects.filter(book=book,enabled=True,children__isnull=True)}
        self.items = {(i.category.code,i.source_archive,i.code):i for i in
                      AuxItem.objects.filter(category__book=book,enabled=True).select_related('category')}
        self.partners = {}
        self.by_id={a.pk:a for a in self.accounts.values()}
        self.references=(self.settings,dict(book.auxcategory_set.values_list('code','pk')),
                         self.by_id,{i.pk:i for i in self.items.values()})

    def partner(self,f,role='supplier'):
        code = f.get(role)
        if not code:
            raise ValidationError('待绑定供应商' if role=='supplier' else '待绑定客户')
        day = f['day']
        if (role,code,day) not in self.partners:
            self.partners[role,code,day] = resolve_partner(self.book,role,code,day=day)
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
            pk = spec.get('items',{}).get(str(mat.pk)) if mat else None
            pk = pk or spec.get('account')
            if pk:
                account = self.by_id.get(pk)
        elif role in ('wip','overhead') and role not in self.custom:
            key={'stuff':'stuff-cost','article':'article-cost','gray':'fabric-cost'}.get(stage,'overhead')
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
        candidates = {'project':self.items.get(('project','',f.get('job'))),
                      'department':self.items.get(('department','',f.get('department'))),'material':mat}
        if aux:
            candidates[aux.category.code] = aux
        automatic = {'inventory':{'material'}, 'wip':{'project'},'overhead':{'department'},
                     'payable':{'supplier'},'estimate':{'supplier'},'receivable':{'customer'}}
        selected = [item.pk for name,item in candidates.items() if item and (
                    name in dims if dims is not None else name in automatic.get(role,set()) or
                    item.category_id in account.aux_category_ids)]
        if role=='inventory' and stage in ('stuff','article','gray') and not mat:
            raise ValidationError('待绑定物料辅助项目')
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
        elif kind=='adjust':
            partner = self.partner(f) if f.get('supplier') else None
            add(f['role'],'debit',amount)
            add('estimate' if f.get('resolution') and partner else 'variance','credit',amount)
        else:
            production = 'overhead' if f.get('stage')=='article' else 'wip'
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
    return InventoryCostLine.objects.filter(run__period__book=period.book,run__status='confirmed',
        run__period__year__lte=period.year).exclude(run__period__year=period.year,
        run__period__month__gt=period.month).exclude(pk__in=resolved.values('original_id')).exclude(purpose__in=SKIP).exclude(
        basis__internal=True, basis__has_key='internal').exclude(amount=0).exclude(
        pk__in=VoucherGenerationLog.objects.filter(is_active=True,inventory_line__isnull=False).values('inventory_line_id')
    ).select_related('run').defer('run__snapshot','run__closing').order_by('pk')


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
            group['rows'].append(line)
            group['entries'].extend(entries)
        except (ValidationError,ObjectDoesNotExist) as exc:
            missing.append({'line':line.pk,'key':line.key,'message':str(exc)})
    for key,g in list(groups.items()):
        try:
            posting.validated_lines(Voucher(book=period.book,period=period),g['entries'],references=mapping.references)
        except ValidationError as exc:
            missing.extend({'line':r.pk,'key':r.key,'message':str(exc)} for r in g['rows'])
            del groups[key]
    return groups,missing


def public_groups(groups):
    return [dict(key=k,title=g['title'],lines=g['entries'],rows=[r.pk for r in g['rows']],
            debit=sum(l.get('debit',ZERO) for l in g['entries']),
            credit=sum(l.get('credit',ZERO) for l in g['entries'])) for k,g in groups.items()]


def preview(period,mode,run):
    verify(run,mode)
    groups,missing = make_groups(period,mode,run)
    public = public_groups(groups)
    hashes={g['key']:digest(g) for g in public}
    return dict(groups=public,missing=missing,digest=digest([period.pk,run.pk,hashes,missing]))


def draft(period,actor,word,summary,lines):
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
    if not isinstance(selected,list) or not selected or not all(isinstance(v,str) for v in selected):
        raise ValidationError('请选择本次生成的凭证组。')
    token = data.get('digest')
    if not isinstance(token,str) or len(token)!=64:
        raise ValidationError('请重新预览本期成本凭证。')
    prior = VoucherGenerationLog.objects.filter(voucher__period=period,is_active=True,inventory_line__isnull=False,
            source_values__preview=token,source_values__group__in=selected).select_related('voucher')
    done = {log.source_values['group']:str(log.voucher.draft_no) for log in prior}
    if any(log.voucher.voucher_word_id!=data.get('voucher_word') for log in prior):
        raise ValidationError('该次提交已使用其他凭证字。')
    if set(done)==set(selected):
        return {'drafts':done,'failures':[]}
    groups,missing = make_groups(period,mode,run)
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
    failures = []
    for key in dict.fromkeys(selected):
        if key in done:
            continue
        g = groups[key]
        try:
            with transaction.atomic():
                rule,_ = VoucherRule.objects.get_or_create(book=period.book,code='inventory-month',
                                                           defaults={'name':'月末存货成本'})
                if not rule.enabled:
                    raise ValidationError('库存凭证规则未启用')
                v = draft(period,actor,word.pk,g['title'],g['entries'])
                fingerprint = voucher_hash(v)
                for row in g['rows']:
                    partner = g['partner']
                    amounts = [('invoice' if row.purpose=='settle' else 'cost',row.amount)]
                    if row.purpose=='purchase' and number(row.basis.get('net')):
                        amounts = [('invoice',number(row.basis['net'])+number(row.basis['tax'])),
                                   ('estimate',row.amount-number(row.basis['net']))]
                    for role,amount in amounts:
                        if not amount:
                            continue
                        line_rule = (VoucherRule.objects.get(book=period.book,code='invoice',enabled=True)
                                     if role=='invoice' else rule)
                        VoucherGenerationLog.objects.create(voucher=v,rule=line_rule,inventory_line=row,
                            idempotency_key=f'inventory:{period.book_id}:{row.run.period_id}:{digest([row.key,role])}',
                            business_reference=(row.basis.get('detail') or row.key)[:100],allocated_amount=amount,
                            allocated_quantity=(number(row.basis['quantity'])-number(row.basis['billed']) if row.purpose=='settle' else
                                number(row.basis['billed']) if role=='invoice' else
                                row.quantity-number(row.basis['billed']) if role=='estimate' else row.quantity),
                            partner_item=partner,partner=partner.code if partner else '',
                            source_values={'inventory':True,'hash':fingerprint,'preview':token,'group':key,'role':role,
                                'selection':signature,'group_hash':hashes[key]})
                done[key]=str(v.draft_no)
        except (ValidationError,ObjectDoesNotExist) as exc:
            failures.append({'group':key,'message':str(exc)})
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
    v = draft(period,actor,word.pk,'发货签收收入',lines)
    v.voucher_date=event.day
    v.save(update_fields=['voucher_date'])
    VoucherGenerationLog.objects.create(voucher=v,rule=rule,partner_item=customer,partner=customer.code,
        idempotency_key=f'month-sign:{event.pk}',business_reference=event.event[:100],
        allocated_quantity=number(data['billing_quantity']) if data.get('billing_quantity') else event.quantity,
        allocated_amount=net+tax,source_values={'sign_event':event.pk,'hash':voucher_hash(v),
          'cost_weight':str(event.quantity),'invoice_unit':data.get('billing_unit') or f.get('unit'),
          'finance_price':{'net':str(net),'tax':str(tax)}})
    return v.pk


def validate_monthly(voucher):
    logs = list(voucher.generation_rows.filter(is_active=True).select_related('inventory_line__run__period').defer(
        'inventory_line__run__snapshot','inventory_line__run__closing'))
    if not logs or not (logs[0].inventory_line_id or logs[0].source_values.get('sign_event')):
        return False
    fingerprint = voucher_hash(voucher)
    for log in logs:
        if log.source_values.get('hash')!=fingerprint:
            raise ValidationError('凭证分录与生成时不一致。')
        if log.inventory_line_id:
            run=log.inventory_line.run
            if run.status!='confirmed' or run.period.book_id!=voucher.book_id:
                raise ValidationError('库存计价已撤销或不属于当前账套。')
        elif not DispatchEvent.objects.filter(pk=log.source_values.get('sign_event'),active=True,
                                                period=voucher.period).exists():
            raise ValidationError('签收事件已撤销。')
    return True
