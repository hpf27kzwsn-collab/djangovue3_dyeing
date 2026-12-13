"""确认称料事件后自动生成染化料出库。"""
from datetime import datetime
from decimal import Decimal, localcontext

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.functions import Upper, RTrim
from django.utils import timezone

from .business import locked, persist, snapshot, record
from .source_context import SourceDocumentContext
from .source_calculations import decimal, store_value
from .source_provenance import is_historical
from .source_stock_services import raw
from .source_stuff_issue_cost import material_code, value_lines


@transaction.atomic
def issue(item, actor, finished_at, evidence_kind, evidence_reference):
    if item.SOURCE_TABLE != 'StuffWeight':
        raise ValidationError({'source': '本动作适用于原染化料称料单。'})
    from .source_services import finish, lock_document_for_write, lock_job_for_write, write
    lock_job_for_write(type(item))
    item = locked(item)
    from .source_execution_state import require_available
    require_available(item)
    if is_historical(item):
        raise ValidationError({'source': '历史称料与原自动出库已承接；本动作在明确的新接续称料单上办理。'})
    context = SourceDocumentContext.objects.select_for_update().filter(entity=item._meta.label, object_id=item.pk).first()
    if context is None:
        raise ValidationError({'_entry': '请为这张新称料单明确业务类型，再采用对应领料动作。'})
    if 'material_issue' in context.effects:
        return item  # 同一称料单已生成实际领料；重复回传不再次出库。
    cutoff = timezone.make_aware(datetime(2025, 3, 1, 8))
    if finished_at <= cutoff:
        raise ValidationError({'finished_at': '原自动领料规则只处理2025-03-01 08:00之后的事件；早期原单仍完整保留。'})
    out_model = apps.get_model('erp_warehouse.SourceDyeStuffOut')
    if out_model.objects.filter(old_weight_sheet_no=raw(item, 'SheetNo')).exists():
        raise ValidationError({'source': '原称料单号已经有出库单，请采用已有实际出库，不能重复生成。'})
    material_model = apps.get_model('erp_base.SourceDyePStuff')
    outgoing_detail = apps.get_model('erp_warehouse.SourceDyeStuffOutDetail')
    prototype = outgoing_detail()
    detail_model = apps.get_model('erp_production.SourceDyeStuffWeightDetail')
    lines = (detail_model.objects.filter(source_parent_1__source_parent_1=item).select_related('source_parent_1')
             .order_by('old_phase_no', 'old_stuff_no', 'pk'))
    adopted = []
    omitted = []
    from plugins.erp_finance.inventory_mode import resolve_mode
    monthly = resolve_mode(None,finished_at)
    with localcontext() as arithmetic:
        arithmetic.prec = 80
        for line in lines:
            code = raw(line, 'StuffID'); planned = raw(line, 'NeedQty'); measured = raw(line, 'RealQty')
            if monthly and (not code or not measured or measured<=0 or
                            str(raw(line,'WeightUnit') or '').strip().upper() not in ('K','KG','G','克','公斤')):
                omitted.append({'source_id':line.pk,'reason':'物料、实称重量或单位待核实'})
                continue
            if not monthly and (code in [None, ''] or planned is None or planned <= 0):
                omitted.append({'source_id': line.pk, 'reason': '原自动规则要求物料原码非空且计划量大于0'})
                continue
            used_real = measured is not None and measured != 0
            quantity = decimal(measured if used_real else planned)
            weight_unit = raw(line, 'WeightUnit')
            kg = quantity if weight_unit is not None and weight_unit.rstrip(' ').upper() == 'K' else quantity / 1000
            if monthly and weight_unit.strip().upper() in ('KG','公斤'):
                kg=quantity
            if kg <= 0 or kg >= 1000000:
                omitted.append({'source_id': line.pk, 'reason': '原自动写出库明细要求采用公斤量大于0且小于1000000'})
                continue
            matches = list(material_model.objects.alias(code=Upper(RTrim('old_stuff_id')))
                           .filter(code=material_code(code)).order_by('pk')[:2])
            if not matches:
                omitted.append({'source_id': line.pk, 'reason': '原自动写出库明细内连接物料，此原码尚无物料匹配'})
                continue
            if len(matches) > 1:
                if monthly:
                    omitted.append({'source_id':line.pk,'reason':'物料重码，待确认换算档案'})
                    continue
                raise ValidationError({'source': f'物料 {code} 匹配多条档案，请明确对应档案后领料。'})
            factor = raw(matches[0], 'WOF')
            if monthly and (factor is None or factor<=0):
                omitted.append({'source_id':line.pk,'reason':'待补物料换算系数'})
                continue
            factor = Decimal(1) if factor is None else decimal(factor)
            if factor <= 0:
                raise ValidationError({'WOF': f'物料 {code} 的原WOF为{factor:g}，请核实换算系数后领料。'})
            quantity = store_value(prototype, 'Qty', kg / factor)[1]
            if not quantity:
                omitted.append({'source_id': line.pk, 'reason': '换算量低于库存最小计量精度'})
                continue
            adopted.append((line, kg, quantity, 'RealQty' if used_real else 'NeedQty'))
    before = snapshot(context)
    if monthly and omitted:
        from plugins.erp_finance.inventory_mode import pending_scope
        context.effects={**context.effects,'pending_scope':pending_scope(finished_at),'pending_stock':omitted,'pending_weight':{
            'at':finished_at.isoformat(),'kind':evidence_kind,'reference':evidence_reference}}
        persist(context,actor)
        record(context,'pending_weight',before,actor,'称料依据不全，整单待补，补齐后可重新办理')
        return item
    context.effects.pop('pending_scope',None)
    context.effects.pop('pending_weight',None)
    context.effects.pop('pending_stock',None)
    out = write(out_model, {'_entry': 'StuffOut', 'old_sheet_date': finished_at,
        'old_sheet_kind': 21, 'old_remarks': '自动出库', 'old_creater': '自动出库',
        'old_create_date': timezone.now(), 'old_ware_house_id': '13', 'old_dept_id': '08',
        'old_keeper': '自动出库', 'old_weight_sheet_no': raw(item, 'SheetNo'),
        'old_shift_id': '白班' if 8 <= timezone.localtime(finished_at).hour <= 20 else '夜班',
        'old_out_date': finished_at, 'old_job_sheet_no': raw(item, 'JobSheetNo')}, actor=actor, apply_effects=False)
    lock_document_for_write(outgoing_detail, include_model=True)
    valuations = value_lines(raw(out, 'WareHouseID'), finished_at,
                            [(raw(line, 'StuffID'), quantity) for line, _, quantity, _ in adopted])
    sources = []
    for ordinal, ((line, kg, quantity, basis), (price, amount, valuation)) in enumerate(zip(adopted, valuations), 1):
        values = {'DetailNo': raw(out, 'SheetSeries') + '-' + str(ordinal).zfill(2),
            'StuffID': raw(line, 'StuffID'), 'Price': price, 'Qty': quantity, 'Amount': amount,
            'APDetailNo': str(raw(line, 'PhaseNo')), 'PhaseNo': raw(line, 'PhaseNo'),
            'PhaseID': raw(line.source_parent_1, 'PhaseID'), 'StuffNo': raw(line, 'StuffNo')}
        data = dict(store_value(prototype, old, original) for old, original in values.items())
        target = write(outgoing_detail, {'source_parent_1': out, **data}, actor=actor, apply_effects=False)
        sources.append({'source_id': line.pk, 'outgoing_detail_id': target.pk, 'basis': basis,
            'planned': None if raw(line, 'NeedQty') is None else str(raw(line, 'NeedQty')),
            'measured': None if raw(line, 'RealQty') is None else str(raw(line, 'RealQty')),
            'adopted_kg': str(kg), 'valuation': valuation})
    finish([out], actor)
    context.effects = {**context.effects, 'material_issue': {'outgoing_id': out.pk,
        'evidence_kind': evidence_kind, 'evidence_reference': evidence_reference, 'finished_at': finished_at.isoformat(),
        'rows': sources, 'not_generated': omitted}}
    persist(context, actor)
    record(context, 'issue_stuff_weight', before, actor, '确认称料事件、实发数量及同仓发料计价依据')
    return item
