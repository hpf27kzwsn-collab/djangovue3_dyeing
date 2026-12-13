"""月末核算。计算只依赖冻结的收发和费用依据，不读取本月的材料凭证余额。"""
from collections import defaultdict
from decimal import localcontext
from graphlib import TopologicalSorter
from django.core.exceptions import ValidationError
from django.db.models import Max
from django.utils import timezone

from .inventory_inputs import ZERO, number, cents, digest, input_rows, sync, ensure_editable
from .models import InventoryCostRun, InventoryCostLine, DispatchEvent


def cost_group(f):
    dims = [f.get(k) for k in ('stage','material','range','unit','owner')]
    if f.get('color_cost'):
        dims.append(f.get('color'))
    if f.get('method')=='batch':
        dims.append(f.get('lot') or '?' + f['key'])
    if f.get('method')=='lot':
        dims.append(f.get('pool') or f['key'])
    return digest(dims)


def resolve_lots(facts, opening):
    """指定批次按账套内入库行定位。出库自身的明细号不能充当原收料号。"""
    index = defaultdict(list)
    free = {}
    def identity(f):
        return tuple(f.get(k) for k in ('stage','material','unit','owner','range')) + (
            f.get('color') if f.get('color_cost') else None,)
    def add(f, key, qty):
        for alias in {key, f.get('key'), f.get('detail'), f.get('receipt'), f.get('origin')} - {None,''}:
            index[identity(f),alias].append((key,f))
        free[key] = qty
    for entry in opening:
        f=entry['dimensions']
        if f.get('method')=='lot' and not entry.get('unallocated') and not entry.get('job'):
            add(f, f.get('pool') or entry['group'], number(entry['quantity']))
    for f in facts:
        if f.get('method')=='lot' and f['kind'] in ('purchase','opening','complete','gain','transfer_in'):
            f['pool']=f"source:{f['source']}:{f.get('version',1)}" if isinstance(f.get('source'),int) else f['key']
            add(f,f['pool'],number(f['quantity']))
    for f in facts:
        if f.get('method')!='lot' or f.get('pool') or f['kind'] not in (
                'purchase_return','sale_return','issue_return','sale','issue','dispatch','loss','transfer_out'):
            continue
        choices=[key for key,src in index.get((identity(f),f.get('origin')),())
                 if not f.get('lot') or not src.get('lot') or f['lot']==src['lot']]
        qty=number(f['quantity'])
        if len(choices)!=1 or (f['kind'] not in ('sale_return','issue_return') and free[choices[0]]<qty):
            f['unmatched']='原批未指明、重复或可用量不足'
            continue
        f['pool']=choices[0]
        free[f['pool']] += qty if f['kind'] in ('sale_return','issue_return') else -qty

def money(value):
    return None if value is None else str(cents(value))


def calculate(facts, opening=(), adjustments=(), prior_costs=None):
    """一个图节点是一组可供存货或一张工卡。没有依据的金额沿依赖传递 null。"""
    facts=[dict(f) for f in facts]
    resolve_lots(facts, opening)
    assigned = defaultdict(lambda:ZERO)
    for f in facts:
        if f.get('assignment'):
            if f.get('unmatched') or not f.get('pool'):
                raise ValidationError('补配原批不可用或余量不足，请核实原批或撤回本次补配。')
            assigned[f['original_group']] += number(f['quantity'])
    prior_costs = prior_costs or {}
    customer_jobs = {}
    pools, jobs, result, closing, warnings = defaultdict(list), defaultdict(list), [], [], []
    moved, amounts, produced, prior = {}, {}, {}, {}
    coverage = set()
    graph = TopologicalSorter()

    def warn(f, text):
        warnings.append({'source':f.get('source'), 'key':f['key'], 'message':text})

    def emit(f, kind, qty, value, group=None, suffix='', **extra):
        k = f['key']
        coverage.add(k)
        basis = {**f, **extra}
        result.append(dict(key=k+suffix, purpose=kind, source_id=f.get('source'), group_key=group or cost_group(f),
                           quantity=number(qty), amount=None if value is None else cents(value), basis=basis))
        if not suffix:
            amounts[k] = value

    resolved = {adj.original.key for adj in adjustments if adj.original.amount is None and not adj.reversal_id}
    resolved -= {adj.original.key for adj in adjustments if adj.reversal_id}
    for entry in opening:
        if entry.get('unallocated') and entry['group'] in assigned:
            left = number(entry['quantity'])+assigned[entry['group']]
            if left==0:
                resolved.update(entry['unknown'])
    for entry in opening:
        if entry.get('unallocated'):
            qty=number(entry['quantity'])
            if entry['group'] in assigned:
                qty+=assigned.pop(entry['group'])
                if qty>0:
                    raise ValidationError('补配数量超过上期待分配量。')
                if not qty:
                    continue
                entry={**entry,'quantity':str(qty)}
            closing.append(entry)
            warn(entry['dimensions'],'上期未分配量待补')
            continue
        f = {**entry['dimensions'], 'key':'prior:'+entry['group'], 'quantity':entry['quantity'],
             'amount':entry['amount'], 'unknown':entry.get('unknown',[]), 'known':entry.get('known'),
             'kind':'wip_open' if entry.get('job') else 'opening'}
        if resolved and f['unknown']:
            f['unknown']=[key for key in f['unknown'] if key not in resolved]
            if not f['unknown']:
                f['amount']=f['known']
        if entry.get('job'):
            jobs[entry['job']].append(f)
        else:
            prior[entry['group']] = f
            pools[entry['group']].append(f)
            for transfer in entry.get('transit',[]):
                if transfer['key'] not in resolved:
                    moved.setdefault(transfer['transfer'],[]).append((entry['group'],{**transfer,'carry':True}))

    if assigned:
        raise ValidationError('上期结存未找到所选待分配量。')

    for adj in adjustments:
        original = adj.original
        if adj.invoice_id:
            settlement = {**original.basis,'key':f'settle:{adj.pk}','kind':'settle','source':None,
                'invoice':adj.invoice_id,'supplier_id':adj.invoice.partner_id,'tax':str(adj.invoice.tax),
                'net':str(adj.invoice.net),'distribution':adj.distribution,'targets':adj.targets,
                'reference':adj.reference,'original_line':original.pk}
            emit(settlement,'settle',0,adj.invoice.net+adj.invoice.tax,original.group_key)
        for target, value in adj.distribution.items():
            role = target.partition(':')[0]
            dest = adj.targets[target]
            f = {**original.basis, **dest['basis'], 'key':f'adj:{adj.pk}:{target}', 'kind':'adjust', 'role':role,
                 'internal':bool(adj.invoice_id), 'resolution':original.amount is None,
                 'amount':str(value),'quantity':'0','reason':adj.reason,'reference':adj.reference,
                 'original_line':original.pk, 'source':None}
            if role=='inventory':
                pools[dest['group']].append(f)
            elif role=='wip' and f.get('job'):
                jobs[f['job']].append(f)
            else:
                emit(f,'adjust',0,number(value),dest['group'])

    for f in facts:
        kind, job, qty = f['kind'], f.get('job'), number(f.get('quantity'))
        if kind=='wip_transfer':
            jobs[job].append(f)
            jobs[f['target']].append(f)
            graph.add('job:'+f['target'],'job:'+job)
            continue
        if kind=='dispatch_open':
            emit(f,kind,qty,number(f['amount'],True))
            continue
        if kind=='expense' and not job:
            warn(f,'已过账生产费用缺少工卡分配依据')
            emit(f,'expense',0,number(f['amount']))
            continue
        if kind in ('expense','wip_open') and job:
            jobs[job].append(f)
            continue
        if f.get('processing') and job:
            jobs[job].append(dict(f, kind='processing'))
            continue
        if f.get('owner')=='customer' or kind=='external':
            if kind=='complete' and f.get('stage')=='product' and job:
                customer_jobs[job] = f
            emit(f,'external',qty,None)
            continue
        if (f.get('unmatched') or kind=='pending' or f.get('owner')!='own' or not f.get('material') or not f.get('unit') or
                (f.get('unstable') and not f.get('evidence')) or not qty and kind!='opening'):
            warn(f,f.get('problem') or f.get('unmatched') or '资料、收发性质、单位、稳定来源或货权待核实')
            group=digest(['unallocated',f['key'],f.get('day'),f.get('source')])
            signed = -qty if kind in ('purchase_return','issue','sale','dispatch','transfer_out','loss') or (
                kind=='pending' and f.get('direction')=='Out') else qty
            closing.append(dict(group=group,dimensions={k:f.get(k) for k in (
                'stage','material','unit','owner','range','warehouse','lot','method','job','key','source',
                'day','color','color_cost','kind','detail','series','direction')},job='',quantity=str(signed),
                amount=None,known='0',unknown=[f['key']],unallocated=True))
            emit(f,'pending',qty,None,group)
            if kind in ('issue','issue_return') and job:
                jobs[job].append(f)
            continue
        g = cost_group(f)
        if f.get('pool') and f['pool'] in prior:
            g = f['pool']
        pools[g].append(f)
        if f.get('method')=='batch' and not f.get('lot'):
            warn(f,'空批号单独待核')
        if kind in ('issue','issue_return') and job:
            jobs[job].append(f)
            graph.add('job:'+job,g)
        if kind=='complete' and job:
            jobs[job].append(f)
            graph.add(g,'job:'+job)
        if kind.startswith('transfer_'):
            if f.get('transfer'):
                moved.setdefault(f['transfer'],[]).append((g,f))
            else:
                f['transfer_error']=True
    transit = defaultdict(list)
    for transfer, parts in moved.items():
        if (len(parts)!=2 or {r['kind'] for g,r in parts}!={'transfer_in','transfer_out'}
                or len({(r['stage'],r['material'],r['unit'],r['owner'],number(r['quantity'])) for g,r in parts})!=1
                or all(r.get('carry') for _,r in parts)):
            for g, f in parts:
                if f.get('carry'):
                    transit[g].append(f)
                else:
                    f['transfer_error'] = True
            continue
        src,dest = sorted(parts,key=lambda t:t[1]['kind'],reverse=True)
        for g,part in parts:
            if not part.get('carry'):
                continue
            # 上期数量已生效。只重构这一对的计价基础，不产生第二笔仓库流水。
            base=prior[g]
            base['unknown']=[k for k in base['unknown'] if k!=part['key']]
            if not base['unknown']:
                base['amount']=base['known']
            part.update(key='carry:'+digest([g,part['key']]),resolved_source=part.get('source'),source=None)
            if part['kind']=='transfer_out':
                value=number(part.get('reserved'),True)
                if value is not None:
                    base['known']=money(number(base['known'])-value)
                    if not base['unknown']:
                        base['amount']=base['known']
                else:
                    base['amount']=None
                    base['unknown'].append(part['key'])
                    warn(part,'上期调出成本待核')
                emit(part,'transfer_out',part['quantity'],value,g,internal=g==dest[0])
                dest[1]['from_key']=part['key']
            else:
                base['quantity']=str(number(base['quantity'])-number(part['quantity']))
                pools[g].append(part)
        if src[1].get('carry'):
            if src[0]==dest[0]:
                dest[1]['same_scope_receipt']=True
            continue
        dest[1]['from_key'] = src[1]['key']
        if src[0]!=dest[0]:
            graph.add(dest[0],src[0])
        else:
            src[1]['internal'] = dest[1]['internal'] = True

    def close(g,f,q,a,known,unknown,job='',**totals):
        dims = {k:f.get(k) for k in ('stage','material','unit','range','lot','color','method','owner',
                'warehouse','origin','job','color_cost','detail','receipt','pool','series')}
        closing.append(dict(group=g, dimensions=dims, job=job, quantity=str(q), amount=money(a),
                            known=money(known),unknown=sorted(set(unknown)), **totals))
        if q<0 or (a is not None and a<0):
            warn(f, '负在制' if job else f"{f.get('material') or ''} 负库存或负结存金额，结余 {q} {f.get('unit') or ''}，金额 {money(a) if a is not None else '待定'}")
        if not job and q==0 and a:
            warn(f,'零数量有金额，请核实成本去向')

    def process_job(job,rows):
        available = ZERO
        unknown = []
        completions, transfers = [], []
        for f in rows:
            if f['kind']=='wip_transfer' and f['job']==job:
                transfers.append(f)
                continue
            if f['kind'] in ('complete', 'processing'):
                completions.append(f)
                continue
            if f['kind'] in ('issue','issue_return','wip_transfer'):
                val = amounts.get(f['key'])
            else:
                val = number(f.get('amount'),True)
                if f.get('source') or f['kind']=='adjust':
                    emit(f,f['kind'],0,val)
            if val is None:
                unknown.extend(f.get('unknown') or [f['key']])
                available += number(f.get('known'))
            else:
                available += -val if f['kind']=='issue_return' else val
        base = available
        moved_qty = moved_value = ZERO
        for f in transfers:
            qty,total = number(f['quantity']),number(f.get('total'))-number(f.get('carried_qty'))
            value = None
            if f.get('reversal'):
                value = number(f.get('amount'), True)
            elif not unknown and total and moved_qty+qty<=total and base>=0:
                moved_qty += qty
                value = cents(base*moved_qty/total)-moved_value
                moved_value += value
            if value is None:
                unknown.append(f['key'])
                warn(f,'在制交接缺可靠重量或成本依据')
            else:
                available -= value
            emit(f,'wip_transfer',qty,value,digest(['job',job]),internal=True)
        weights = [number(f.get('weight',f['quantity'])) for f in completions]
        total = sum(weights,ZERO)
        allocated = cum = ZERO
        explicit = any(f.get('completion_amount') is not None for f in completions)
        if explicit and any(f.get('completion_amount') is None for f in completions):
            unknown.append('job:'+job)
        if not explicit and len({f.get('unit') for f in completions})>1 and not all(
                f.get('weight') for f in completions):
            unknown.append('job:'+job)
        for f,w in zip(completions,weights):
            cum += w
            value = None
            if not unknown and total>0:
                value = (number(f['completion_amount']) if explicit else cents(available*cum/total)-allocated)
                if value<0:
                    value = None
            if value is not None:
                allocated += value
            else:
                unknown.append(f['key'])
            if f['kind'] == 'processing':
                emit(f, 'processing', number(f['quantity']), value, digest(['job', job]))
            else:
                produced[f['key']] = value
        if job in customer_jobs and available != allocated:
            warn(customer_jobs[job], '来料加工完工与已过账交付未核清，成本保留在制')
        close(digest(['job',job]),{**rows[0],'job':job},ZERO,None if unknown else available-allocated,
              available-allocated,unknown,job=job,available=money(base),handoff=money(base-available),transferred=money(allocated))

    def process_group(g,rows):
        q = a = d = spent = priced = allocated = ZERO
        unknown, outgoing = [], []
        for f in rows:
            kind, qty = f['kind'],number(f.get('quantity'))
            if f.get('same_return') or (kind!='adjust' and f.get('internal')) or kind in ('issue','sale','dispatch','transfer_out','loss') or (
                    kind=='issue_return' and not f.get('prior_line')):
                outgoing.append(f)
                continue
            value = number(f.get('amount'),True)
            if kind=='complete':
                value = produced.get(f['key'])
            if kind=='transfer_in':
                value = amounts.get(f.get('from_key'))
            if kind in ('sale_return','issue_return','purchase_return') and f.get('prior_line'):
                value = prior_costs.get(f['key'])
            if kind=='purchase':
                if value is None and f.get('estimate') is not None:
                    value = cents(number(f['estimate'])*qty)
                billed = sum((number(r[1]) for r in f['invoices']),ZERO)
                net = sum((number(r[2]) for r in f['invoices']),ZERO)
                rest = qty-billed
                if rest<0:
                    raise ValidationError('已到票数量超过入库量。')
                estimate = (ZERO if not rest else cents(value*rest/qty) if value is not None else None)
                f.update(billed=str(billed), net=money(net), estimated=money(estimate),
                         tax=money(sum((number(r[3]) for r in f['invoices']),ZERO)))
                value = None if estimate is None else estimate+net
            if f.get('transfer_error'):
                if f.get('transfer'):
                    transit[g].append(f)
                warn(f,'调拨两端未配对')
            elif value is None and f.get('estimate') is not None and kind!='transfer_in':
                value = cents(number(f['estimate'])*qty)
            if value is None:
                unknown.extend(f.get('unknown') or [f['key']])
                a += number(f.get('known',f.get('net')))
                warn(f,'入库或上游成本待补')
            else:
                a += -value if kind=='purchase_return' else value
            q += -qty if kind=='purchase_return' else qty
            if f.get('source') or kind=='adjust' or f.get('carry'):
                emit(f,kind,qty,value,g,**({'internal':True} if f.get('same_scope_receipt') else {}))
        price = a/q if not unknown and q>0 and a>=0 else None
        if q<=0 and outgoing:
            warn(rows[0],'可供量非正，请核对暂估依据')
        if a<0 and q>0:
            warn(rows[0],'可供数量为正但金额为负，禁止负单价')
        for f in sorted(outgoing,key=lambda r:bool(r.get('same_return') or r['kind']=='issue_return')):
            qty = number(f['quantity'])
            sign = -1 if f['kind']=='issue_return' or f.get('same_return') else 1
            value = None
            if f.get('internal'):
                value = cents(price*qty) if price is not None else None
            else:
                d += qty*sign
                if f.get('transfer_error'):
                    if f.get('transfer'):
                        transit[g].append({**f,'reserved':money(price*qty) if price is not None else None})
                    warn(f,'调拨两端未配对')
                elif f.get('sale_key'):
                    original=amounts.get(f['sale_key'])
                    if original is not None:
                        total=number(f['sale_quantity'])
                        returned=number(f['returned'])
                        value=cents(original*returned/total)-cents(original*(returned-qty)/total)
                elif price is not None:
                    priced += qty*sign
                    value = (cents(a*priced/q)-allocated)*sign
                    allocated += value*sign
                elif f.get('estimate') is not None:
                    value = cents(number(f['estimate'])*qty)
                if value is None:
                    unknown.append(f['key'])
                    warn(f,'无可用单价或调拨未配对')
                else:
                    spent += value*sign
            emit(f,f['kind'],qty,value,g)
        principal = next((r for r in rows if r['kind'] in ('purchase','opening','gain','complete','transfer_in')),rows[0])
        close(g,principal,q-d,None if unknown else a-spent,a-spent,unknown,
              available_quantity=str(q),available=money(a),price=str(price) if price is not None else None,
              issued_quantity=str(d),issued=money(spent),**({'transit':transit[g]} if transit.get(g) else {}))

    for node in [*pools,*('job:'+job for job in jobs)]:
        graph.add(node)
    from graphlib import CycleError
    try:
        graph.prepare()
    except CycleError:
        pass
    while graph.is_active():
        for node in graph.get_ready():
            if node.startswith('job:'):
                process_job(node[4:], jobs[node[4:]])
            else:
                process_group(node,pools[node])
            graph.done(node)
    # 循环依赖不能丢失实物余额。冻结该范围金额，其他节点已正常计算。
    done_groups = {entry['group'] for entry in closing}
    for g, rows in pools.items():
        if g in done_groups:
            continue
        balance = sum((number(f.get('quantity'))*(-1 if f['kind'] in (
            'purchase_return','issue','sale','dispatch','transfer_out','loss') else 1) for f in rows), ZERO)
        close(g,rows[0],balance,None,sum((number(f.get('known') or f.get('amount')) for f in rows
            if f['kind']=='opening'),ZERO),[f['key'] for f in rows])
    for job, rows in jobs.items():
        g = digest(['job',job])
        if g not in done_groups:
            close(g,{**rows[0],'job':job},ZERO,None,sum((number(f.get('amount')) for f in rows
                  if f['kind'] in ('wip_open','expense')),ZERO),[f['key'] for f in rows],job=job)
    for f in facts:
        if f['key'] not in coverage:
            warn(f,'工卡循环、缺工卡或关联未完成，待核实')
            emit(f,'pending',f.get('quantity'),None)
    if {f['key'] for f in facts} != {r['key'] for r in result if r['source_id']}:
        raise ValidationError('来源覆盖校验失败。')
    return result, closing, warnings


def return_costs(period, facts):
    ids = {f['prior_line'] for f in facts if f.get('prior_line')}
    if not ids:
        return {}
    lines = {line.pk:line for line in InventoryCostLine.objects.filter(pk__in=ids,run__status='confirmed',
             run__period__book=period.book,run__period__is_closed=True)}
    taken = defaultdict(lambda:ZERO)
    for row in InventoryCostLine.objects.filter(run__period__book=period.book, run__status='confirmed',
            run__period__is_closed=True,basis__prior_line__in=list(ids)):
        taken[row.basis['prior_line']] += row.quantity
    costs = {}
    for f in facts:
        if not f.get('prior_line'):
            continue
        line = lines.get(f['prior_line'])
        qty = number(f['quantity'])
        if (not line or line.run.period.ends>=period.starts or not line.quantity or
                (line.purpose,f['kind']) not in {('issue','issue_return'),('sale','sale_return'),('purchase','purchase_return')}
                or any(line.basis.get(k)!=f.get(k) for k in ('material','stage','unit'))
                or taken[line.pk]+qty > line.quantity):
            raise ValidationError('跨期退回来源、单位或剩余数量不符。')
        if line.basis.get('pool') and f.get('method')=='lot':
            f['origin']=line.basis['pool']
        if line.amount is not None:
            costs[f['key']] = (cents(line.amount*(taken[line.pk]+qty)/line.quantity)
                               -cents(line.amount*taken[line.pk]/line.quantity))
        taken[line.pk] += qty
    return costs


def direct_returns(facts, events):
    by_id, by_no = defaultdict(list), defaultdict(list)
    for f in facts:
        if f['kind']=='sale':
            if f.get('document_id'):
                by_id[f['document_id']].append(f)
            by_no[f.get('series'),f.get('detail')].append(f)
    handled={int(e['evidence']['return_source']) for e in events if e['kind']!='sign'}
    used=defaultdict(lambda:ZERO)
    for f in facts:
        if (f['kind']!='sale_return' or f.get('owner')!='own' or f.get('prior_line')
                or f['source'] in handled):
            continue
        matches=by_id[f['from_id']] if f.get('from_id') else (
            by_no[f['from_series'],f['from_detail']] if f.get('from_series') and f.get('from_detail') else [])
        sale=matches[0] if len(matches)==1 else None
        priced=f.get('amount') is not None or f.get('estimate') is not None
        if not sale or any(f.get(k)!=sale.get(k) for k in ('customer','stage','owner','unit','material','range','method')) or (
                f.get('color_cost') and f.get('color')!=sale.get('color')):
            if not priced:
                f['unmatched']='实退未唯一匹配原销售，请核实原交付或跨期成本行'
            continue
        key=sale['key']
        qty=number(f['quantity'])
        if used[key]+qty>number(sale['quantity']):
            f['unmatched']='实退超过原交付剩余数量'
            continue
        used[key]+=qty
        if not priced:
            f.update(same_return=True,sale_key=key,returned=str(used[key]),sale_quantity=sale['quantity'],
                     return_from='sales',lot=sale.get('lot'),origin=sale.get('origin'))


def prepare_returns(period,events,facts):
    direct_returns(facts,events)
    if not events:
        return
    ids = {e['source_id'] for e in events}
    current = {f['source']:f for f in facts}
    prior = {r.source_id:r for r in InventoryCostLine.objects.filter(source_id__in=ids,purpose__in=['dispatch','dispatch_open'],
        run__status='confirmed',run__period__book=period.book,run__period__is_closed=True)}
    signed = {r.basis['event']:r for r in InventoryCostLine.objects.filter(source_id__in=ids,purpose='sign',
        run__status='confirmed',run__period__book=period.book,run__period__is_closed=True)}
    consumed = defaultdict(lambda:ZERO)
    def bucket(kind,source,original):
        return ('sold',original) if kind=='sold' else ('dispatch',source)
    for item in DispatchEvent.objects.filter(source_id__in=ids,period__is_closed=True,active=True):
        consumed[bucket(item.kind,item.source_id,item.original_id)] += item.quantity
    for e in events:
        kind,source,original = e['kind'],e['source_id'],e['original_id']
        key = bucket(kind,source,original)
        before = consumed[key]
        consumed[key] += e['quantity']
        if kind=='sign':
            continue
        r = current.get(int(e['evidence']['return_source']))
        if not r or r['kind']!='sale_return' or r.get('prior_line') or r.get('owner')!='own':
            raise ValidationError('销售退回来源缺失或已分配。')
        r.update(return_from='dispatch' if kind=='return' else 'sales',event=e['id'])
        if source in current and current[source]['kind']=='dispatch_open':
            opening=current[source]
            unit_price=number(opening['amount'])/number(opening['quantity'])
            r['amount']=money(cents(unit_price*consumed[key])-cents(unit_price*before))
        elif source in current:
            if current[source].get('method')=='lot':
                r['origin']=current[source].get('origin')
            if cost_group({**current[source],'method':'monthly'})!=cost_group({**r,'method':'monthly'}) or current[source].get('lot')!=r.get('lot') and r.get('lot') and r.get('method')!='monthly':
                raise ValidationError('本期退回须与原发出核算范围一致。')
            r['same_return']=True
        else:
            line = signed.get(original) if kind=='sold' and original in signed else prior.get(source)
            if not line or not line.quantity:
                raise ValidationError('跨期实退缺原发出成本。')
            if line.basis.get('pool'):
                r['origin']=line.basis['pool']
            r['amount']=None if line.amount is None else money(
                cents(line.amount*consumed[key]/line.quantity)-cents(line.amount*before/line.quantity))


def apply_dispatch(period,events,lines,warnings):
    if not events:
        return
    lookup = {row['source_id']:row for row in lines if row['purpose'] in ('dispatch','dispatch_open')}
    ids = {e['source_id'] for e in events}
    for line in InventoryCostLine.objects.filter(source_id__in=ids, purpose__in=['dispatch','dispatch_open'],run__status='confirmed',
                                                   run__period__book=period.book,run__period__is_closed=True):
        lookup[line.source_id] = dict(quantity=line.quantity,amount=line.amount,basis=line.basis,group_key=line.group_key)
    prior = defaultdict(lambda:ZERO)
    for event in DispatchEvent.objects.filter(source_id__in=ids,period__is_closed=True,active=True).exclude(kind='sold'):
        prior[event.source_id] += event.quantity
    for e in events:
        src = lookup.get(e['source_id'])
        if not src or not src['quantity']:
            raise ValidationError('签收事件缺少有效原发出，请先核对原发货期间。')
        qty = e['quantity']
        before = prior[e['source_id']]
        value = None
        if src['amount'] is not None:
            value = cents(src['amount']*(before+qty)/src['quantity'])-cents(src['amount']*before/src['quantity'])
        if e['kind']!='sold':
            prior[e['source_id']] += qty
        if e['kind']=='sign':
            lines.append(dict(key='sign:'+str(e['id']), purpose='sign',quantity=qty,amount=value,
                         source_id=e['source_id'],group_key=src['group_key'],basis={**src['basis'],'event':e['id']}))
        if value is None:
            warnings.append({'key':'event:'+str(e['id']),'message':'原发出成本未定'})


def run_hash(run):
    # 与 digest([snapshot, list(lines)]) 使用相同的规范 JSON，分批扫描避免再构造整月明细副本。
    from hashlib import sha256
    from json import dumps
    def encode(value):
        return dumps(value,default=str,sort_keys=True,separators=(',',':')).encode()
    h=sha256(b'[')
    h.update(encode(run.snapshot))
    h.update(b',[')
    stream=run.lines.order_by('key').values_list('key','group_key','purpose','quantity','amount','source_id','basis')
    for index,row in enumerate(stream.iterator(chunk_size=1000)):
        if index:
            h.update(b',')
        h.update(encode(row))
    h.update(b']]')
    return h.hexdigest()


def trial(period, mode, actor):
    ensure_editable(period)
    from .models import AccountingPeriod
    from django.db.models import Q
    earlier = AccountingPeriod.objects.filter(book=period.book,is_closed=False).filter(
        Q(year__lt=period.year)|Q(year=period.year,month__lt=period.month))
    if any(p.starts>=mode.start for p in earlier):
        raise ValidationError('请先封存上期库存结存。')
    if not period.inventory_closed:
        raise ValidationError('请先办理库存截止。')
    sync(period,mode)
    facts,events,opening,adjustments,fingerprint = input_rows(period,mode)
    with localcontext() as ctx:
        ctx.prec = 54
        prepare_returns(period,events,facts)
        lines,closing,warnings = calculate(facts,opening,adjustments,return_costs(period,facts))
        apply_dispatch(period,events,lines,warnings)
    version = (InventoryCostRun.objects.filter(period=period).aggregate(v=Max('version'))['v'] or 0)+1
    snapshot = dict(inputs=fingerprint,closing=closing,warnings=warnings,coverage=len(facts),mode=mode.pk,
                    settings=mode.settings)
    run = InventoryCostRun.objects.create(period=period,version=version,snapshot=snapshot,creator=actor)
    for start in range(0,len(lines),400):
        InventoryCostLine.objects.bulk_create([InventoryCostLine(run=run,**row) for row in lines[start:start+400]])
    del lines, facts
    run.fingerprint = run_hash(run)
    run.save(update_fields=['fingerprint'])
    return run


def verify(run,mode):
    from .inventory_inputs import verify_ledgers
    verify_ledgers(run.period,mode)
    if (not run.period.inventory_closed or run.fingerprint!=run_hash(run)
            or run.snapshot['inputs']!=input_rows(run.period,mode)[-1]):
        raise ValidationError('本期成本、政策或来源变化，请重新核算。')


def confirm(run,mode,actor,expected):
    ensure_editable(run.period)
    if (run.status!='trial' or run.fingerprint!=expected or
            InventoryCostRun.objects.filter(period=run.period,version__gt=run.version).exists()):
        raise ValidationError('请选择当前版本试算。')
    verify(run,mode)
    run.status='confirmed'
    run.confirmed_by=actor
    run.confirmed_at=timezone.now()
    run.save(update_fields=['status','confirmed_by','confirmed_at'])
    return run
