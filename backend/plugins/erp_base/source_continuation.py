"""明确接续业务的来源和办理事实，与旧字段分开存储。"""
from .business import locked, persist, record, snapshot
from .source_context import SourceDocumentContext
from .source_outwork_close import facts

CONTEXT_ENTRY = 'explicit_business_continuation'

# 新单据的创建/审批事实由本次办理产生，不能从历史单据复制。
NEW_DOCUMENT_FIELDS = ['SheetSeries', 'SheetNo', 'SheetDate', 'SheetStatus', 'RightStatus',
    'StepNo', 'PrintTimes', 'Revisions', 'Creater', 'CreateDate', 'Modifyer', 'ModifyDate',
    'Approver', 'ApproveDate']


def copy_new(source, model, excluded=()):
    from .source_sample_flow import copy_values
    from .source_services import managed_fields
    values = copy_values(source, model, [*NEW_DOCUMENT_FIELDS, *excluded])
    return {key: value for key, value in values.items() if key not in managed_fields(model)}


def save_effect(item, key, value, actor, reason):
    context, _ = SourceDocumentContext.objects.get_or_create(entity=item._meta.label, object_id=item.pk,
        defaults={'entry_name': CONTEXT_ENTRY, 'dept_belong_id': item.dept_belong_id})
    context = locked(context)
    before = snapshot(context)
    context.effects[key] = facts(value)
    persist(context, actor)
    record(context, key, before, actor, reason)
    return context


def action_defaults(item, action, request):
    """只在打开办理窗口时读取本行已用数量，不把建议量变成出入库限制。"""
    from rest_framework.exceptions import PermissionDenied
    from .reports import Reader
    from .source_execution_state import active
    from .source_phase3_operations import model
    from .source_business_updates import matching
    from .source_order_card_api import target_create
    from .source_order_pricing import current

    table = item.SOURCE_TABLE
    reader = Reader(request)
    if action == 'open_first_card' and table == 'OrderColor':
        unit = {'KG':1, '公斤':1, '千克':1, 'T':2, '吨':2, '米':3, 'M':3, '条':4}.get((item.old_unit or '').strip().upper())
        values = {'unit': unit, 'yarn': (current(item) or {}).get('yarn_category'), 'reason': '按原订单开卡'}
        if item.old_production_id:
            try:
                target_create(request, 'JobProcess')
                routes = reader.source(model('p_FieldValid'), ['old_code','old_field_type'])
                ids = list(active(matching(routes, FieldType='Production', Code=item.old_production_id))
                           .values_list('pk',flat=True)[:2])
                if len(ids) == 1:
                    values['route'] = ids[0]
            except PermissionDenied:
                pass
        return values
    parent = getattr(item, 'source_parent_1', None)
    fields = dict(weight='old_weight_qty', length='old_length_qty', rolls='old_rolls', net_weight='old_net_kg')
    effect = 'product_dispatch_origin'
    if action == 'dispatch_product' and table == 'ProdIn':
        head, line = model('ProdOut'), model('ProdOutDetail')
        from .source_order_pricing import order_for_product
        _, terms = order_for_product(item, item.old_customer_id)
        price = terms.get('price') if terms.get('status')=='priced' else item.old_price
        values = dict(purpose='customer_delivery', receiver=item.old_customer_id, warehouse=item.old_ware_house_id,
                      sheet_kind=22, price=price, reason='按原入库行发货')
    elif action == 'receive_return' and table == 'ProdOutDetail' and parent:
        head = line = model('ProdIn')
        values = dict(customer=parent.old_customer_id, warehouse=parent.old_ware_house_id, unit=item.old_stock_unit,
                      sheet_kind=11, reason='按原交付行实退')
    elif action == 'return_purchase' and table in ('StuffInDetail','ArticleInDetail','CookInDetail') and parent:
        head, line = type(parent), type(item)
        effect = 'purchase_return_origin'
        fields = {'quantity': 'old_qty' if table == 'StuffInDetail' else 'old_in_qty'}
        values = dict(warehouse=parent.old_ware_house_id, supplier=parent.old_supplier_id, reason='按原采购入库行退回')
    else:
        return {}
    contexts = SourceDocumentContext.objects.filter(entity=head._meta.label, **{
        f'effects__{effect}__entity': item._meta.label, f'effects__{effect}__source__id': item.pk})
    contexts = contexts.filter(object_id__in=active(head.objects.all()).values('pk'))
    ids = contexts.values_list('object_id' if head is line else f'effects__{effect}__line_id', flat=True)
    used = list(active(line.objects.filter(pk__in=list(ids))).values(*fields.values()))
    for key, field in fields.items():
        initial = getattr(item, field)
        if initial is not None and all(r[field] is not None for r in used):
            values[key] = max(0, initial - sum(abs(r[field]) for r in used))
    return values


def origin(item):
    return {'entity': item._meta.label, 'source': snapshot(item)}


def view_effects(item):
    context = SourceDocumentContext.objects.filter(entity=item._meta.label, object_id=item.pk).first()
    return {} if context is None else {key: value for key, value in context.effects.items()
        if key in ['recipe_reference_origin','first_card_origin','first_card_order','route_adoption','route_origin','work_plan_progress','loading_source','job_warehouse_source',
                   'quote_adjustment_origin','quote_transfer_origin','purchase_product_origin','field_copy_origin','department_purchase_origin','care_plan_article_origin','transfer_retained','factory_quality', 'delivery_confirmation', 'card_adoption', 'material_return_origin',
                   'product_dispatch_origin', 'package_receipt_origin', 'order_transfer_origin', 'combined_process_sync', 'package_gray_origin', 'combine_link_origin',
                   'automatic_combine','gray_consumed','gray_operation','gray_lineage','combine_link_reversal',
                   'quality_rebuild','quality_rebuild_origin','quality_replaced','history_gray_recovery','history_gray_origin','progress_maintenance',
                   'execution_chain','chain_cancelled','chain_container','chain_compensation','execution_source',
                   'package_replacement','package_retained','package_pairing','package_label_sync',
                   'work_archive','work_archived','work_archive_copy',
                   'sample_variant','sample_schedule_origin','trial_work','trial_retained','trial_origin',
                   'shift_work','shift_retained','shift_origin','shift_master_sync','shift_trigger_check',
                   'calendar_generation','calendar_retained','calendar_origin',
                   'equipment_operation','equipment_retained','equipment_origin',
                   'cross_card_issue','cross_card_transfer','purchase_origin','purchase_return_origin',
                   'outwork_origin','outwork_dispatch_origin','outwork_receipt_origin','outwork_return_origin','outwork_closure']}
