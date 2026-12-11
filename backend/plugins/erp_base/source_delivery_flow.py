"""外协退回、加工厂质量处置、包装入库及实际交付的明确单据接续。"""
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from .business import locked
from .source_calculations import store_value, field_values, decimal
from .source_stock_services import raw
from .source_continuation import save_effect, origin, copy_new as copy_values
from .source_business_updates import matching
from .source_execution_state import active, require_available
from .source_context import SourceDocumentContext


def rows(name):
    return apps.get_model('erp_warehouse.SourceDye' + name).objects.all()


def amounts(model, weight, length, rolls):
    return dict(store_value(model(), key, value) for key, value in [('WeightQty', weight), ('LengthQty', length), ('Rolls', rolls)])


def sum_known(values):
    return sum(values) if values and None not in values else None


def full_movement(actual, source):
    stated = [(decimal(value), decimal(original)) for value, original in zip(actual, source) if value is not None]
    return any(original is not None and original != 0 for _, original in stated) and all(value == original for value, original in stated)


def stock_location(receipt, records):
    locations = {raw(record, 'StorageUnitID') or raw(receipt, 'StorageUnitID') or None for record in records}
    if len(locations) > 1:
        raise ValidationError({'records': '本次选择了不同库位的细码，请按实际库位分别出库。'})
    return next(iter(locations), raw(receipt, 'StorageUnitID'))


@transaction.atomic
def return_material(item, actor, weight, length, rolls, warehouse, unit, sheet_kind, at, reason, customer):
    from . import source_services as services
    item = locked(item)
    require_available(item)
    gray = item.SOURCE_TABLE == 'GrayOutDetail'
    table, entry = ('GrayIn', 'GrayInWork') if gray else ('SemiIn', 'SemiInBack')
    head_model, detail_model = rows(table).model, rows(table+'Detail').model
    head = services.write(head_model, {'_entry': entry, 'old_sheet_date': at, 'old_sheet_kind': sheet_kind,
        'old_ware_house_id': warehouse, 'old_stock_unit': unit, 'old_remarks': reason,
        'old_customer_id': customer}, actor=actor, apply_effects=False)
    values = copy_values(item, detail_model, ['SheetSeries','ReceSheetNo','Rolls','WeightQty','LengthQty','Amount'])
    values.update(source_parent_1=head, **amounts(detail_model, weight, length, rolls))
    values.update(field_values(detail_model(**values)))
    detail = services.write(detail_model, values, actor=actor, apply_effects=False)
    save_effect(head, 'material_return_origin', {**origin(item), 'detail_id': detail.pk, 'at': at, 'reason': reason}, actor, reason)
    services.finish([head], actor)
    from .source_outwork_followup import movement
    movement(item,head,actor,'material_return',at,reason)
    return head


@transaction.atomic
def factory_quality(item, actor, factory, result, inspection, at, reason):
    item = locked(item)
    require_available(item)
    inspection = None if inspection is None else locked(inspection)
    value = {'factory': factory, 'result': result, 'at': at, 'reason': reason,
        'receipt': origin(item), 'inspection': None if inspection is None else origin(inspection)}
    save_effect(item, 'factory_quality', value, actor, reason)
    from .source_outwork_followup import movement
    movement(item,item,actor,'factory_quality',at,reason)
    return item


@transaction.atomic
def receive_package(item, actor, weight, length, rolls, warehouse, unit, sheet_kind, at, reason, net_weight=None):
    from . import source_services as services
    services.lock_job_for_write(type(item))
    item = locked(item)
    require_available(item)
    if net_weight is None and full_movement((weight, length, rolls), (raw(item, 'Kg'), raw(item, 'Meter'), raw(item, 'Rolls'))):
        net_weight = raw(item, 'NetKg')
    head_model, line_model = rows('ProdIn').model, rows('ProdInRecord').model
    values = copy_values(item, head_model, ['SheetSeries','SheetNo','SheetDate','SheetKind','StockUnit','Rolls','WeightQty','LengthQty','NetKg','Price','Amount','Total'])
    values.update(_entry='ProdIn', old_sheet_date=at, old_sheet_kind=sheet_kind, old_stock_unit=unit,
        old_ware_house_id=warehouse, old_remarks=reason, **amounts(head_model, weight, length, rolls))
    values.update([store_value(head_model(), 'NetKg', net_weight)])
    head = services.write(head_model, values, actor=actor, apply_effects=False)
    values = copy_values(item, line_model, ['SheetSeries','RollNo','BarCode','WeightQty','LengthQty','NetKg','InRolls'])
    values.update(source_parent_1=head, old_prod_bar_code=raw(item,'BarCode'))
    values.update(store_value(line_model(),key,value) for key,value in [
        ('WeightQty',weight),('LengthQty',length),('InRolls',rolls),('NetKg',net_weight)])
    line = services.write(line_model, values, actor=actor, apply_effects=False)
    save_effect(head, 'package_receipt_origin', {**origin(item), 'record_id': line.pk, 'at': at, 'reason': reason,
        'requested_amounts':{'weight':weight,'length':length,'rolls':rolls}}, actor, reason)
    services.finish([head], actor)
    return head


@transaction.atomic
def dispatch_product(item, actor, weight, length, rolls, warehouse, sheet_kind, at, purpose, receiver, price, records, reason, net_weight=None):
    from . import source_services as services
    services.lock_job_for_write(type(item))
    item = locked(item)
    require_available(item)
    head_model, line_model = rows('ProdOut').model, rows('ProdOutDetail').model
    # 已选入库细码的原归属是实际交付关系；同码其他记录不自动带入。
    selected_records = [locked(record) for record in sorted({r.pk:r for r in records}.values(), key=lambda row: row.pk)]
    for selected in selected_records:
        require_available(selected)
        if selected.source_parent_1_id not in [None,item.pk] or not matching(
                rows('ProdInRecord').filter(pk=selected.pk), SheetSeries=item.old_sheet_series).exists():
            raise ValidationError({'records': '选择的入库细码须属于本次来源入库单；异来源请分别办理。'})
    location = stock_location(item, selected_records) if warehouse == raw(item, 'WareHouseID') else None
    if net_weight is None:
        if selected_records:
            quantities = [sum_known([decimal(raw(record, field)) for record in selected_records])
                          for field in ('WeightQty', 'LengthQty', 'InRolls')]
            if full_movement((weight, length, rolls), quantities):
                net_weight = sum_known([decimal(raw(record, 'NetKg')) for record in selected_records])
        elif full_movement((weight, length, rolls), (raw(item, 'WeightQty'), raw(item, 'LengthQty'), raw(item, 'Rolls'))):
            net_weight = raw(item, 'NetKg')
    values = copy_values(item, head_model, ['SheetSeries','SheetNo','SheetDate','SheetKind','WareHouseID','FactID'])
    values.update(_entry='ProdOut',old_sheet_date=at,old_sheet_kind=sheet_kind,old_ware_house_id=warehouse,old_remarks=reason)
    values['old_fact_id' if purpose=='factory_return' else 'old_customer_id'] = receiver
    head = services.write(head_model, values, actor=actor, apply_effects=False)
    values = copy_values(item, line_model, ['SheetSeries','DetailNo','Rolls','WeightQty','LengthQty','Price','Amount','Total'])
    values.update(source_parent_1=head, old_in_sheet_no=raw(item,'SheetNo'),
        **amounts(line_model,weight,length,rolls))
    values.update([store_value(line_model(),'Price',price), store_value(line_model(), 'NetKg', net_weight)])
    values.update(field_values(line_model(**values)))
    line = services.write(line_model, values, actor=actor, apply_effects=False)
    adopted = []
    model = rows('ProdOutRecord').model
    for selected in selected_records:
        data = copy_values(selected, model, ['SheetSeries','DetailNo','OutDetailNo'])
        data.update(source_parent_1=line, old_rolls=raw(selected,'InRolls'), old_storage_unit_id=location)
        target = services.write(model, data, actor=actor, apply_effects=False)
        adopted.append({'source': origin(selected), 'target_id': target.pk})
    save_effect(head,'product_dispatch_origin',{**origin(item),'purpose':purpose,'receiver':receiver,
        'at':at,'reason':reason,'line_id':line.pk,'records':adopted,'adopted_price':raw(line,'Price'),
        'requested_price':price,'original_price':raw(item,'Price'),'storage_unit':location},actor,reason)
    services.finish([head],actor)
    from .source_outwork_followup import movement
    movement(item,head,actor,purpose,at,reason)
    return head


@transaction.atomic
def confirm_delivery(item, actor, result, receiver, at, reason):
    item = locked(item)
    require_available(item)
    save_effect(item,'delivery_confirmation',{'result':result,'receiver':receiver,'at':at,'reason':reason,
        'document':origin(item)},actor,reason)
    if result == 'delivered':
        from plugins.erp_finance.automatic import after_business
        after_business([item], actor)
    return item


@transaction.atomic
def receive_delivery_return(item, actor, weight, length, rolls, warehouse, unit, sheet_kind, at, reason, customer, records=(), net_weight=None):
    from . import source_services as services
    services.lock_job_for_write(type(item))
    item = locked(item)
    require_available(item)
    requested_net_weight = net_weight
    model, record_model = rows('ProdIn').model, rows('ProdInRecord').model
    dispatch = item.source_parent_1
    dispatch_context = SourceDocumentContext.objects.filter(
        entity=rows('ProdOut').model._meta.label, object_id=item.source_parent_1_id
    ).values_list('effects', flat=True).first() or {}
    dispatched = dispatch_context.get('product_dispatch_origin', {})
    originals = {record['target_id']:record['source']['source'] for record in dispatched.get('records', [])}
    returned_contexts = SourceDocumentContext.objects.filter(entity=model._meta.label,
        effects__product_dispatch_origin__purpose='delivery_return', effects__product_dispatch_origin__source__id=item.pk)
    active_returns = active(rows('ProdIn')).filter(pk__in=returned_contexts.values('object_id')).values('pk')
    used = {pk for effect in returned_contexts.filter(object_id__in=active_returns).values_list('effects__product_dispatch_origin', flat=True)
            for pk in effect.get('returned_records', [])}
    selected = [locked(record) for record in sorted({r.pk:r for r in records}.values(), key=lambda row: row.pk)]
    for record in selected:
        require_available(record)
        if record.source_parent_1_id != item.pk or record.pk in used:
            raise ValidationError({'records': '退回细码须属于本次出库明细，且尚未在有效退回单中办理。'})
    if selected:
        quantities = [sum_known([decimal(raw(record, field)) for record in selected]) for field in ('WeightQty','LengthQty','Rolls')]
        if any(value is not None and original is not None and value != original for value, original in zip((weight,length,rolls),quantities)):
            raise ValidationError({'records':'填写的实退数量与所选整箱细码不一致。拆箱实退请按实际数量录入。'})
        weight, length, rolls = [original if value is None else value for value, original in zip((weight,length,rolls),quantities)]
        if net_weight is None:
            net_weight = sum_known([decimal(originals.get(record.pk, {}).get('old_net_kg')) for record in selected])
    elif net_weight is None and full_movement((weight,length,rolls), (raw(item,'WeightQty'),raw(item,'LengthQty'),raw(item,'Rolls'))):
        net_weight = raw(item,'NetKg')
    location = dispatched.get('storage_unit') if dispatch is not None and raw(dispatch,'WareHouseID') == warehouse else None
    values = copy_values(item,model,['SheetSeries','SheetNo','SheetDate','SheetKind','Rolls','WeightQty','LengthQty','Amount','Total'])
    values.update(_entry='ProdIn',old_sheet_date=at,old_sheet_kind=sheet_kind,old_stock_unit=unit,
        old_ware_house_id=warehouse,old_remarks=reason,old_prod_out_sheet_series=raw(item,'SheetSeries'),old_customer_id=customer,
        old_storage_unit_id=location, **amounts(model,weight,length,rolls))
    values.update([store_value(model(), 'NetKg', net_weight)])
    target=services.write(model,values,actor=actor,apply_effects=False)
    for record in selected:
        original = originals.get(record.pk, {})
        data = copy_values(record, record_model, ['OutDetailNo','SheetSeries','BarCode','StorageUnitID'])
        data.update(source_parent_1=target, old_out_detail_no=raw(item,'DetailNo'), old_storage_unit_id=location,
                    old_prod_bar_code=original.get('old_prod_bar_code'), old_check_no=raw(item,'CheckNo'),
                    old_in_rolls=raw(record,'Rolls'))
        recorded_net = requested_net_weight if len(selected) == 1 and requested_net_weight is not None else original.get('old_net_kg')
        data.update([store_value(record_model(),'NetKg',recorded_net)])
        services.write(record_model,data,actor=actor,apply_effects=False)
    save_effect(target,'product_dispatch_origin',{**origin(item),'purpose':'delivery_return','at':at,'reason':reason,
                'returned_records':[record.pk for record in selected], 'requested_net_weight':requested_net_weight},actor,reason)
    services.finish([target],actor)
    from .source_outwork_followup import movement
    movement(item,target,actor,'delivery_return',at,reason)
    return target
