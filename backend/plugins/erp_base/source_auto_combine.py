"""原称料/排程合卡选路、工序同步与剩余染程步骤判断。"""
from collections import defaultdict
from datetime import timedelta
import re
from django.apps import apps
from django.db import transaction
from django.db.models.functions import RTrim, Upper
from .business import locked
from .source_stock_services import raw
from .source_business_updates import matching, update_rows
from .source_continuation import save_effect, origin
from .source_job_flow import sync_combined_process
from .source_quality_flow import refresh_current_process


def rows(name,module='erp_production'):
    from .source_execution_state import active
    return active(apps.get_model(module+'.SourceDye'+name).objects.all())


def equal(left,right):
    return left is not None and right is not None and left.rstrip(' ').upper()==right.rstrip(' ').upper()


def choose_route(item, plan_have_time, as_of, query=rows):
    result={'report':'原自动合卡选路','rows':[],'sources':[],'notes':[], 'targets':[],'jobs':[],'step_processes':[]}
    jobs=matching(query('JobSheet','erp_production'),SheetSeries=raw(item,'SheetSeries')).order_by('pk')
    for job in jobs:
        from .source_card_reverse import require_current_plan
        require_current_plan(job)
        result['jobs'].append(job.pk)
        number=raw(job,'SheetNo');process=raw(item,'ProcessID');chosen=None;mode='schedule';candidates=[];process_id=None
        if any(equal(process,code) for code in ['G-06','G-07']):
            candidates=list(matching(query('StuffWeight','erp_production'),JobSheetNo=number,ProcessID=process).order_by('pk'))
            chosen=candidates[0] if candidates else None
            if chosen is not None:process_id=raw(chosen,'ProcessID')
            tokens=[] if chosen is None else (raw(chosen,'CombineSheetNos') or '').split('|')
            if not any(tokens):
                reverse_query=query('StuffWeight','erp_production')
                reverse_query=reverse_query.none() if number is None else reverse_query.filter(old_combine_sheet_nos__icontains=number)
                reverse=[row for row in reverse_query.order_by('pk')
                         if any(equal(token,number) for token in (raw(row,'CombineSheetNos') or '').split('|'))]
                candidates=reverse
                chosen=reverse[0] if reverse else None
                if chosen is not None:
                    process_id=raw(chosen,'ProcessID')
                    tokens=[token for token in (raw(chosen,'CombineSheetNos') or '').split('|') if not equal(token,number)]
                    tokens.append(raw(chosen,'JobSheetNo') or '')
            if chosen is not None and any(tokens) and raw(chosen,'ProcessID') not in [None,'']:
                mode='stuff';process_id=raw(chosen,'ProcessID')
        if mode=='schedule':
            candidates=[]
            schedules=matching(query('ProcessSchedule','erp_production'),JobSheetNo=number)
            schedules=schedules.none() if raw(item,'ProcessNo') is None else schedules.filter(old_process_no=raw(item,'ProcessNo'))
            for plan in schedules.order_by('pk'):
                if raw(plan,'CombineSheetNos') in [None,'']:continue
                definitions=list(matching(query('PProcess','erp_base'),ProcessID=raw(plan,'ProcessID')).order_by('pk'))
                delays=[raw(row,'DelayHours') for row in definitions] if definitions else [None]
                if not plan_have_time or any(raw(plan,'StartTime') is not None and raw(plan,'StartTime')>=as_of-timedelta(hours=0 if delay is None else float(delay)) for delay in delays):
                    candidates.append(plan)
            chosen=candidates[-1] if candidates else None
            tokens=[] if chosen is None else (raw(chosen,'CombineSheetNos') or '').split('|')
        result['step_processes'].append({'job_id':job.pk,'process_id':process_id})
        result['sources'].append({'job':origin(job),'mode':mode,'selected':None if chosen is None else origin(chosen),
            'candidate_ids':[row.pk for row in candidates]})
        for token in tokens:
            if token=='':continue
            entry={'source_job':number,'mode':mode,'token':token,'target_id':None,'candidate_ids':[],'issue':None}
            if mode=='schedule':
                parts=token.split(':',1)
                if len(parts)!=2 or re.fullmatch(r'\s*[+-]?[0-9]+\s*',parts[1]) is None:
                    entry['issue']='原卡号:工序号文本不能转换，原片段保留';result['rows'].append(entry);continue
                target_number,ordinal=parts[0],int(parts[1])
                if not -2147483648<=ordinal<=2147483647:
                    entry['issue']='原工序号超出SQL int范围，原片段保留';result['rows'].append(entry);continue
            else:
                target_number,ordinal=token,None
            targets=[]
            for target_job in matching(query('JobSheet','erp_production'),SheetNo=target_number).order_by('pk'):
                from .source_context import SourceDocumentContext
                if SourceDocumentContext.objects.filter(entity=target_job._meta.label,object_id=target_job.pk,effects__card_adoption__state='reversed').exists():
                    result['rows'].append({**entry,'job_id':target_job.pk,'issue':'此新拆合计划已撤回，原行仍保留'});continue
                process_query=matching(query('JobProcess','erp_production'),SheetSeries=raw(target_job,'SheetSeries'))
                process_query=matching(process_query,ProcessID=process_id) if mode=='stuff' else process_query.filter(old_process_no=ordinal)
                targets.extend(process_query.order_by('pk'))
            entry['candidate_ids']=[row.pk for row in targets]
            selected=targets[:1] if mode=='stuff' else targets
            if not selected:entry['issue']='原目标工卡或工序未匹配'
            for target in selected:
                if mode=='stuff' and (raw(target,'ProcessNo') is None or raw(target,'ProcessNo')<=0):
                    entry['issue']='原称料分支要求工序号大于0';continue
                result['targets'].append(target.pk)
                entry['target_id']=target.pk
            result['rows'].append(entry)
    if not result['jobs']:
        result['notes'].append('来源工序缺少当前工卡表头，原工序保留，可继续使用明确目标同步。')
    result['supplemental_rows']=[{'source_job_id':source['job']['source']['id'],'mode':source['mode'],
        'selected_source_id':None if source['selected'] is None else source['selected']['source']['id'],
        'candidate_ids':source['candidate_ids']} for source in result['sources']]
    result['notes'].append('无序TOP 1按记录ID最小、无序标量末值按记录ID最大明确选择；全部候选ID及未匹配片段保留。')
    return result


def step_groups(query, field, codes):
    from .source_progress_maintenance import key
    groups = defaultdict(list)
    codes = {key(code) for code in codes} - {None}
    for row in query.annotate(link_code=Upper(RTrim(field))).filter(link_code__in=codes).order_by('pk'):
        groups[row.link_code].append(row)
    return groups


def remaining_steps(job,process_id,process_no,actor,query=rows):
    from .source_progress_maintenance import key
    number=raw(job,'SheetNo');expected=[]
    weights=matching(query('StuffWeight','erp_production'),JobSheetNo=number,ProcessID=process_id)
    weights=[row for row in weights.order_by('pk') if (raw(row,'SheetStatus') or 0) not in [8,9,10]
        and (raw(row,'SheetKind') or 0) in [0,2] and (raw(row,'RecipeType') or 0) in [0,2]]
    phases=step_groups(query('StuffWeightPhase','erp_production'),'old_sheet_series',
        (raw(row,'SheetSeries') for row in weights)) if weights else {}
    curves=step_groups(query('PDyeCurve','erp_base'),'old_phase_id',
        (raw(row,'PhaseID') for group in phases.values() for row in group)) if phases else {}
    steps=step_groups(query('PDyeCurveDetail','erp_base'),'old_curve_id',
        (raw(row,'CurveID') for group in curves.values() for row in group)) if curves else {}
    finished=set()
    if steps:
        done=matching(query('WProcessStep','erp_production'),JobSheetNo=number,ProcessID=process_id)
        finished={(key(dye),key(program)) for dye,program in done.exclude(old_dye_process_id__isnull=True)
            .exclude(old_program_id__isnull=True).values_list('old_dye_process_id','old_program_id')}
    for weight in weights:
        for phase in phases.get(key(raw(weight,'SheetSeries')), ()):
            for curve in curves.get(key(raw(phase,'PhaseID')), ()):
                for step in steps.get(key(raw(curve,'CurveID')), ()):
                    if (key(raw(step,'DyeProcessID')),key(raw(step,'CurveID'))) not in finished:
                        expected.append({'weight_id':weight.pk,'phase_id':phase.pk,'curve_id':curve.pk,'step_id':step.pk})
    if not expected:
        targets=matching(query('JobProcess','erp_production'),SheetSeries=raw(job,'SheetSeries'),ProcessID=process_id).filter(old_process_no=process_no)
        update_rows(targets,{'Status':'1'},actor,'remaining_steps_finished','原DPJobStep_UPDATE剩余步骤为0')
    return expected


@transaction.atomic
def automatic_sync(item,actor,machine,time_way,plan_have_time,as_of,at,reason,query=rows,completion_status=None,process_variable=None):
    from .source_services import lock_job_for_write
    lock_job_for_write(type(item))
    item=locked(item)
    result=choose_route(item,plan_have_time,as_of,query)
    targets=list(query('JobProcess','erp_production').filter(pk__in=result['targets']).order_by('pk'))
    sync_combined_process(item,actor,targets,machine,time_way,at,reason)
    result['remaining_steps']=[]
    for step in result['step_processes']:
        job=locked(query('JobSheet','erp_production').get(pk=step['job_id']))
        missing=remaining_steps(job,step['process_id'],raw(item,'ProcessNo'),actor,query)
        refresh_current_process(job,actor)
        result['remaining_steps'].append({'job_id':job.pk,'process_id':step['process_id'],'missing':missing})
    from .source_progress_maintenance import key, maintain
    target_series = {key(raw(target, 'SheetSeries')) for target in targets} - {None}
    target_jobs = query('JobSheet', 'erp_production').alias(series=Upper(RTrim('old_sheet_series'))).filter(
        series__in=target_series).values_list('pk', flat=True)
    progress=maintain(actor,True,at,reason,query,job_ids={*result['jobs'], *target_jobs})
    result['progress']={'examined_count':len(progress['rows']),'changed_count':progress['changed_count'],
        'rows':progress['rows'],'issues':progress['supplemental_rows']}
    result['at']=at;result['reason']=reason
    from .source_dye_rebuild import rebuild
    quality=rebuild(item,actor,completion_status,at,reason,query,process_variable=process_variable)
    result['quality_rebuild']=quality
    result['result_rows']=quality['rows']
    result['notes'].extend(['已更新本次合卡涉及的工卡进度。',*quality['notes']])
    save_effect(item,'automatic_combine',result,actor,reason)
    return result
