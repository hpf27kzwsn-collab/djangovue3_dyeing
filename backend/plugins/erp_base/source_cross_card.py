"""跨卡再加工和实际退领；明确采用原单据，不把计划拆合变成虚构库存。"""
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from .business import locked
from .source_calculations import store_value, product
from .source_continuation import copy_new, origin, save_effect
from .source_stock_services import raw
from .source_business_updates import matching, update_rows
from .source_execution_state import require_available, active


def rows(name, module='erp_warehouse'):
    return apps.get_model(module+'.SourceDye'+name).objects.all()


def handoff_period(at):
    from plugins.erp_finance.models import AccountingPeriod
    from plugins.erp_finance.inventory_mode import day_of, choose, modes
    from plugins.erp_finance.inventory_inputs import ensure_editable
    day=day_of(at)
    mode=choose(modes(),day)
    period=mode and AccountingPeriod.objects.select_for_update().filter(
        book=mode.book,year=day.year,month=day.month,inventory_closed=False).first()
    if not period:
        raise ValidationError({'wip_weight':'请在启用月末计价且未截止的业务期间办理在制交接。'})
    ensure_editable(period)
    return period,day


def handoff(source,target,weight,total,at,reason,actor):
    from plugins.erp_finance.models import StockSource
    from plugins.erp_finance.inventory_inputs import number
    period,day=handoff_period(at)
    for job in (source,target):
        if not job.old_sheet_no or matching(type(job).objects.all(),SheetNo=job.old_sheet_no).exclude(pk=job.pk).exists():
            raise ValidationError({'wip_weight':'工卡号缺失或重复，无法确认实际交接。'})
    # 已锁来源卡。原份额沿用首次确认的同质在制重量，不用计划重量替代。
    from django.db.models import Q
    transfers=StockSource.objects.filter(period__book=period.book,active=True,
        facts__kind='wip_transfer').filter(Q(facts__from_id=source.pk) |
            Q(facts__to_id=source.pk, facts__has_key='reversal')).order_by('pk')
    used=prior=0
    for when, row in transfers.values_list('day','facts'):
        if row.get('reversal'):
            if row['to_id']==source.pk:
                used-=number(row['quantity'])
                prior-=number(row['quantity'])
            continue
        if row.get('total'):
            if total and number(row['total'])!=total:
                raise ValidationError({'wip_total':'原在制重量与已确认交接不一致。'})
            total=number(row['total'])
        used+=number(row['quantity'])
        if when<period.starts:
            prior+=number(row['quantity'])
    if weight<=0 or (total is not None and used+weight>total):
        raise ValidationError({'wip_weight':'交接重量应大于零且不超过原卡剩余在制。'})
    return StockSource.objects.create(period=period,day=day,creator=actor,key=f'wip:{source.pk}:{target.pk}',
        facts=dict(kind='wip_transfer',job=source.old_sheet_no,target=target.old_sheet_no,from_id=source.pk,
            to_id=target.pk,quantity=str(weight),unit='kg',total=str(total) if total else None,
            carried_qty=str(prior),evidence=reason,internal=True,owner='own'))


def undo_handoff(pk,at,reason,actor):
    from plugins.erp_finance.models import StockSource, InventoryCostLine
    period,day=handoff_period(at)
    original=StockSource.objects.select_for_update().get(pk=pk,active=True,period__book=period.book)
    if original.day>day:
        raise ValidationError('撤回日期早于交接。')
    if original.period==period:
        original.active=False
        original.version+=1
        original.save(update_fields=['active','version'])
        return
    line=InventoryCostLine.objects.filter(run__period__is_closed=True,run__status='confirmed',
        source=original,purpose='wip_transfer').first()
    if not line:
        raise ValidationError('请先在原开放期撤回交接。')
    f=original.facts
    StockSource.objects.create(period=period,day=day,key=f'wip-return:{pk}',creator=actor,
        facts={**f,'reversal':pk,'job':f['target'],'target':f['job'],'from_id':f['to_id'],'to_id':f['from_id'],
               'evidence':reason,'amount':str(line.amount) if line.amount is not None else None})


@transaction.atomic
def reprocess(job, actor, review, quantity, rolls, unit, sheet_kind, job_kind, processes, at, reason, wip_weight=None, wip_total=None,
              order_lines=(), request_id=None):
    from .source_job_flow import create_card, source_root, rows as production
    from . import source_services as services
    job, = services.lock_cards([job])
    require_available(job)
    if request_id:
        from .source_context import SourceDocumentContext
        previous=SourceDocumentContext.objects.filter(entity=job._meta.label,
            effects__card_adoption__request=str(request_id)).first()
        if previous:
            saved=previous.effects['card_adoption']
            if saved['source']['source']['id']!=job.pk or saved.get('operator')!=actor.pk:
                raise ValidationError('返修请求与原卡不符。')
            return type(job).objects.get(pk=previous.object_id)
    if review is not None:
        review=locked(review);require_available(review)
        number = raw(review, 'JobSheetNo')
        if number and number.rstrip().upper() != (raw(job,'SheetNo') or '').rstrip().upper():
            raise ValidationError({'job':'所选工卡与评审单原工卡号不一致。'})
    expected = {10:'02',40:'03'}.get(sheet_kind)
    if expected and job_kind and job_kind != expected:
        raise ValidationError({'sheet_kind':'返修或重染与工卡类别不一致。'})
    job_kind = expected or job_kind
    for process in processes:
        process = locked(process)
        belongs = (process.source_parent_1_id == job.pk if process.source_parent_1_id else
                   bool(job.old_sheet_series and process.old_sheet_series == job.old_sheet_series))
        if not belongs:
            raise ValidationError({'processes':'采用的工序必须来自所选来源工卡。'})
    root=source_root(job)
    target,adopted=create_card(job,actor,quantity,rolls,unit,at,reason,processes,root=root)
    members = active(production('JobCombineOrder')).filter(source_parent_1=job)
    if job.old_sheet_series and production('JobSheet').filter(old_sheet_series=job.old_sheet_series).count()==1:
        members = members | active(production('JobCombineOrder')).filter(
            source_parent_1__isnull=True,old_sheet_series=job.old_sheet_series)
    if order_lines:
        members=members.filter(pk__in=order_lines)
        if members.count()!=len(order_lines):
            raise ValidationError({'order_lines':'只能选原卡参与本次返修的订单明细。'})
    links=[]
    for row in members.order_by('pk'):
        # 仅关联原订单，保留有依据的零值和未知，不会占用新订单份额。
        data=copy_new(row,type(row),['CombineQty','LastQty'])
        link=services.write(type(row),dict(data,source_parent_1=target,old_combine_qty=0 if row.old_combine_qty==0 else None),
                            actor=actor,apply_effects=False)
        links.append({'source_id':row.pk,'target_id':link.pk,'quantity':row.old_combine_qty})
    # 原LossStr指向评审单SheetNo；空号/同号多单仍由完整原记录ID补充追溯。
    update_rows(type(target).objects.filter(pk=target.pk),{
        'LossStr':None if review is None else raw(review,'SheetNo'),
        'SheetKind':sheet_kind,'JobKindID':job_kind},actor,'reprocess_plan',reason)
    target.refresh_from_db()
    movement = handoff(job,target,wip_weight,wip_total,at,reason,actor) if wip_weight else None
    save_effect(target,'card_adoption',{'operator':actor.pk,'request':str(request_id) if request_id else None,
        'handoff':movement.pk if movement else None,'kind':'reprocess','source':origin(job),'root':root,'orders':links,
        'review':None if review is None else origin(review),'processes':adopted,'unit':unit,
        'quantity_deducted':False,'at':at,'reason':reason},actor,reason)
    services.finish([target],actor)
    return target


@transaction.atomic
def issue_receipt(item, actor, target, weight, length, rolls, warehouse, unit, sheet_kind, at, reason, issue_number=None):
    from . import source_services as services
    from .source_card_reverse import require_current_plan
    target, = services.lock_cards([target])
    item=locked(item)
    require_available(item);require_current_plan(target)
    gray=item.SOURCE_TABLE=='GrayInDetail'
    table='GrayOut' if gray else 'SemiOut'
    head_model,line_model=rows(table).model,rows(table+'Detail').model
    header={'_entry':table+'Job','old_sheet_date':at,'old_sheet_kind':sheet_kind,
        'old_ware_house_id':warehouse,'old_stock_unit':unit,'old_remarks':reason}
    head=services.write(head_model,header,actor=actor,apply_effects=False)
    values=copy_new(item,line_model,['SheetSeries','AssignedNo','DetailNo','Rolls','LengthQty','WeightQty','Amount'])
    values.update(source_parent_1=head,old_job_sheet_no=raw(target,'SheetNo'))
    if issue_number:
        values[line_model.SOURCE_FIELDS['AssignedNo' if gray else 'DetailNo']] = issue_number
    if gray:values['old_job_sheet_series']=raw(target,'SheetSeries')
    values.update(store_value(line_model(),key,value) for key,value in [('WeightQty',weight),('LengthQty',length),
        ('Rolls',rolls),('Amount',product(raw(item,'Price'),weight))])
    line=services.write(line_model,values,actor=actor,apply_effects=False)
    save_effect(head,'cross_card_issue',{'source':origin(item),'target':origin(target),
        'line_id':line.pk,'at':at,'reason':reason},actor,reason)
    # 显式工卡记录优先于同号其他工卡；原单据码完整保留。
    save_effect(line,'execution_source',{'job_id':target.pk,'job':origin(target),'source':origin(item),
        'at':at,'reason':reason},actor,reason)
    save_effect(head,'execution_source',{'job_id':target.pk,'job':origin(target),'source':origin(item),
        'at':at,'reason':reason},actor,reason)
    services.finish([head],actor)
    return head


@transaction.atomic
def transfer_issue(item, actor, source_job, target, weight, length, rolls, warehouse, unit,
                   return_kind, issue_kind, customer, at, reason, issue_number=None):
    from .source_delivery_flow import return_material
    from .source_card_reverse import require_current_plan
    from .source_services import lock_cards
    source_job,target=lock_cards([source_job,target])
    from plugins.erp_finance.models import StockSource
    if StockSource.objects.filter(active=True,facts__kind='wip_transfer',facts__from_id=source_job.pk,
                                  facts__to_id=target.pk).exists():
        raise ValidationError('两卡已办理在制交接，请核实原交接，避免重复退领。')
    item=locked(item)
    for row in [item,source_job]:require_available(row)
    require_current_plan(target)
    returned=return_material(item,actor,weight=weight,length=length,rolls=rolls,warehouse=warehouse,
        unit=unit,sheet_kind=return_kind,customer=customer,at=at,reason=reason)
    incoming=rows(returned.SOURCE_TABLE+'Detail').get(source_parent_1=returned)
    issued=issue_receipt(incoming,actor,target,weight,length,rolls,warehouse,unit,issue_kind,at,reason,issue_number)
    save_effect(returned,'execution_source',{'job_id':source_job.pk,'job':origin(source_job),
        'source':origin(item),'at':at,'reason':reason},actor,reason)
    save_effect(incoming,'execution_source',{'job_id':source_job.pk,'job':origin(source_job),
        'source':origin(item),'at':at,'reason':reason},actor,reason)
    save_effect(issued,'cross_card_transfer',{'state':'applied','source':origin(item),
        'source_job':origin(source_job),'target':origin(target),'return':origin(returned),
        'return_line_id':incoming.pk,'at':at,'reason':reason},actor,reason)
    return issued


def dependents(job, query):
    """跨卡实物退领建立的后续卡依赖；下游已撤销后可继续上游。"""
    from .source_context import SourceDocumentContext
    found={}
    for context in SourceDocumentContext.objects.filter(effects__cross_card_transfer__source_job__source__id=job.pk):
        value=context.effects['cross_card_transfer']
        head_model=apps.get_model(context.entity)
        if not active(query(head_model.SOURCE_TABLE,head_model._meta.app_label)).filter(pk=context.object_id).exists():continue
        target_id=value['target']['source']['id']
        if target_id==job.pk:continue
        target=query('JobSheet','erp_production').filter(pk=target_id).first()
        if target is not None:found[target.pk]=target
    return list(found.values())


def reprocess_links(job, query):
    from .source_context import SourceDocumentContext
    result=[]
    for context in SourceDocumentContext.objects.filter(entity=job._meta.label,
            effects__card_adoption__source__source__id=job.pk):
        value=context.effects['card_adoption']
        if value['kind'] not in ['split','reprocess'] or value.get('state')=='reversed':continue
        result.extend(query('JobSheet','erp_production').filter(pk=context.object_id))
    # 合卡的非首张来源不一定出现在OriSourceJobNo，逐条成员原ID建立依赖。
    for context in SourceDocumentContext.objects.filter(entity=job._meta.label,
            effects__card_adoption__members__contains=[{'source':{'entity':job._meta.label,'source':{'id':job.pk}}}]):
        if context.effects['card_adoption'].get('state')!='reversed':
            result.extend(query('JobSheet','erp_production').filter(pk=context.object_id))
    return result


def require_upstream_available(job, query):
    """恢复下游前，上游计划和实际退料必须处于可用状态。"""
    from .source_context import SourceDocumentContext
    from .source_card_reverse import require_current_plan
    from django.shortcuts import get_object_or_404
    upstream=set()
    context=SourceDocumentContext.objects.filter(entity=job._meta.label,object_id=job.pk).first()
    adoption={} if context is None else context.effects.get('card_adoption',{})
    if adoption.get('kind') in ['split','reprocess']:upstream.add(adoption['source']['source']['id'])
    elif adoption.get('kind')=='merge':upstream.update(row['source']['source']['id'] for row in adoption['members'])
    for context in SourceDocumentContext.objects.filter(effects__cross_card_transfer__target__source__id=job.pk):
        upstream.add(context.effects['cross_card_transfer']['source_job']['source']['id'])
    for pk in upstream-{job.pk}:
        require_current_plan(get_object_or_404(query('JobSheet','erp_production'),pk=pk))
