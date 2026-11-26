"""明确的本地业务查询来源；原行、空值及重复来源分别展示。"""
from functools import partial
from decimal import Decimal
from django.apps import apps
from django.db.models import Count, Q, Sum
from django.db.models.functions import RTrim, Upper
from rest_framework.exceptions import PermissionDenied

SOURCES = {
    'orders': ('订单明细与交付累计', 'erp_sales.SourceDyeOrderColor',
        'CheckNo SheetSeries ProdID ColorNum OrderQty Unit Price Amount SumProdQty SumProdRolls SumDlvQty SumDlvRolls DlvDate', 'DlvDate', None),
    'production': ('工卡实际报工', 'erp_production.SourceDyeWProcess',
        'WProcessNo JobSheetNo ProcessNo ProcessID MachineID EmpID StartTime EndTime CurrKg CurrRolls CurrMeter Status', 'StartTime', 'Status'),
    'materials': ('称料计划与实称明细', 'erp_production.SourceDyeStuffWeightDetail',
        'SheetSeries PhaseNo StuffNo StuffID WeightUnit NeedQty RealQty OutTime Status', 'OutTime', 'Status'),
    'quality': ('质量检验与处置', 'erp_quality.SourceDyeWDefect',
        'SheetNo SheetDate JobSheetNo WProcessNo ProcessID DefectQty DefectLengthQty Result Status Remarks', 'SheetDate', 'Status'),
    'packages': ('包装细码与实称', 'erp_warehouse.SourceDyeRecordYield',
        'Guid BarCode JobSheetNo CheckNo ProdID Unit Kg NetKg Meter Rolls GradeID Status PackTime', 'PackTime', 'Status'),
    'prices': ('染整报价与客户确认价', 'erp_sales.SourceDyeFixedPriceDetail',
        'DetailNo SheetSeries ProdID YarnCategory CusPrice Price Pricesum PriceUnit ProcessPrice FenTouPrice MinAmount IsConfirmed', None, None),
    'sampling': ('打样记录与确认版本', 'erp_sampling.SourceDyeDyeDipsRecord',
        'SheetNo SheetDate ColorNo ColorVersion ConfirmVersion CustomerID ProdID EmpID CheckerID ApproveDate RightStatus', 'SheetDate', 'RightStatus'),
    'purchases': ('采购明细与交期', 'erp_purchase.SourceDyePurDetail',
        'DetailNo SheetSeries ApplySheetNo GrayID ArticleID StuffID Qty Rolls Price Amount DlvDate', 'DlvDate', None),
    'schedules': ('机台排程与进度', 'erp_production.SourceDyeProcessSchedule',
        'ID JobSheetNo ProcessNo ProcessID MachineID PlanDate StartTime FinishTime PlanWeightQty PlanRolls Status', 'PlanDate', 'Status'),
    'rework': ('返修及质量责任来源', 'erp_quality.SourceDyeWDefect',
        'WDefectNo SheetNo JobSheetNo WProcessNo Kind DefectDept DefectProcessID DefectEmpID DefectQty DefectLengthQty Result Status Remarks', 'SheetDate', 'Status'),
    'lineage': ('工卡投坯与批次来源', 'erp_production.SourceDyeJobGrayRecord',
        'SheetSeries ReceSheetNo RollNo GrayBarCode BarCode AssignedNo GUnit Rolls WeightQty LengthQty Kg Status', None, 'Status'),
}


def order_movements(reader, order_model, items, results):
    from .source_context import SourceDocumentContext
    from .source_execution_state import active

    keys = {item.old_check_no.rstrip(' ').upper() for item in items if item.old_check_no and item.old_check_no.strip(' ')}
    if not keys:
        return

    def by_code(query):
        return query.order_by().annotate(order_code=Upper(RTrim('old_check_no'))).filter(order_code__in=keys)

    # 同号原行分别显示，不能把一笔无法区分归属的收发计入多行。
    duplicates = set(by_code(order_model.objects.all()).values('order_code').annotate(n=Count('pk'))
                     .filter(n__gt=1).values_list('order_code', flat=True))
    keys -= duplicates
    if not keys:
        return

    inbound = apps.get_model('erp_warehouse.SourceDyeProdIn')
    out = apps.get_model('erp_warehouse.SourceDyeProdOut')
    detail = apps.get_model('erp_warehouse.SourceDyeProdOutDetail')
    quantities = {'weight':'old_weight_qty','length':'old_length_qty','rolls':'old_rolls'}
    returned = Q(old_prod_out_sheet_series__isnull=False) & ~Q(old_prod_out_sheet_series='')
    try:
        receipt_rows = reader.source(inbound, ['old_check_no','old_sheet_kind','old_prod_out_sheet_series', *quantities.values()])
        dispatch_heads = reader.source(out, ['id'])
        dispatch_rows = reader.source(detail, ['old_check_no','old_price','old_amount', *quantities.values()])
    except PermissionDenied:
        # 销售人员仍可查看有权限的订单字段，仓储收发累计只向有来源权限的角色展示。
        return
    receipts = by_code(active(receipt_rows)).exclude(old_sheet_kind=10)
    factory_returns = SourceDocumentContext.objects.filter(entity=out._meta.label,
        effects__product_dispatch_origin__purpose='factory_return').values('object_id')
    heads = active(dispatch_heads).exclude(pk__in=factory_returns)
    shipment = by_code(active(dispatch_rows)).filter(source_parent_1__in=heads)
    sums = {key:Sum(field) for key,field in quantities.items()}
    made = {row['order_code']:row for row in receipts.exclude(returned).values('order_code').annotate(**sums)}
    sent = {row['order_code']:row for row in shipment.values('order_code').annotate(**sums,
        amount=Sum('old_amount', filter=Q(old_price__isnull=False)))}
    back = {row['order_code']:row for row in receipts.filter(returned).values('order_code').annotate(**sums)}

    units = {'KG':'weight','KGS':'weight','公斤':'weight','千克':'weight','M':'length','米':'length',
             '粒':'rolls','条':'rolls','筒':'rolls'}
    for item,result in zip(items,results):
        code = (item.old_check_no or '').rstrip(' ').upper()
        unit = units.get((item.old_unit or '').strip().upper())
        for prefix, aggregates in [('SumProd', made), ('SumDlv', sent)]:
            for suffix, measure in [('Qty', unit), ('Rolls', 'rolls')]:
                if measure is None:
                    continue
                value = aggregates.get(code, {}).get(measure)
                returned_qty = back.get(code, {}).get(measure) if prefix == 'SumDlv' else None
                if value is not None or returned_qty is not None:
                    result[prefix+suffix] = str((value or 0) - (returned_qty or 0))
        if code in sent and sent[code]['amount'] is not None:
            result['DispatchAmount'] = str(sent[code]['amount'])


def records(reader, filters, key):
    from .reports import page
    title, label, original_fields, date, status = SOURCES[key]
    model = apps.get_model(label)
    names = original_fields.split()
    columns = [model.SOURCE_FIELDS[name] for name in names]
    needed = [*columns, *[model.SOURCE_FIELDS[name] for name in [date,status] if name is not None]]
    query = reader.source(model, needed)
    if key == 'packages' and 'barcode' in filters:
        query = query.filter(old_bar_code=filters['barcode'])
    count, items = page(query, filters, model.SOURCE_FIELDS[date] if date else None,
                        model.SOURCE_FIELDS[status] if status else None)
    results = [{'id':item.pk, **{old:str(getattr(item, model.SOURCE_FIELDS[old])) if isinstance(getattr(item, model.SOURCE_FIELDS[old]),Decimal) else getattr(item, model.SOURCE_FIELDS[old]) for old in names}} for item in items]
    if key == 'orders':
        order_movements(reader, model, items, results)
    return count, results


def stock(reader, filters):
    from .source_inventory_queries import FAMILIES, balances
    offset = (filters['page']-1)*filters['page_size']
    total = 0; result = []
    for family in FAMILIES:
        count, _ = balances(reader, {**filters,'page':1,'page_size':0}, family)
        if offset < total+count and len(result) < filters['page_size']:
            _, rows = balances(reader, {**filters,'_offset':max(offset-total,0),
                'page_size':filters['page_size']-len(result)}, family)
            table, title, material, quantities = FAMILIES[family]
            for row in rows:
                result.append({'family':title,'material':row[material], **row})
        total += count
    return total, result


def definitions():
    reports = {}; functions = {}
    for key, (title,label,fields,date,status) in SOURCES.items():
        model = apps.get_model(label)
        reports[key] = {'title':title,'uses_units':False,'columns':[
            ('id','记录ID'), *[(old,str(model._meta.get_field(model.SOURCE_FIELDS[old]).verbose_name)) for old in fields.split()]]}
        if key == 'production':
            reports[key]['columns'] = [(old,{'WProcessNo':'报工流水号','JobSheetNo':'工卡号'}.get(old,label))
                                       for old,label in reports[key]['columns']]
        if key == 'orders':
            reports[key]['columns'].append(('DispatchAmount', '已计价出库金额'))
        functions[key] = partial(records, key=key)
    reports['stock'] = {'title':'各仓类实际库存收发汇总','uses_units':False,
        'columns':[('family','仓类'),('material','物料编码'),('WareHouseID','仓库编码'),
                   ('LotNo','批号'),('StorageUnitIDs','库位编码'),('CustomerID','客户编码'),
                   ('ColorID','色号编码'),('CheckNo','订单明细号'),('StockUnit','库存单位编码'),('row_count','流水条数'),
                   ('Qty_net','净数量'),('WeightQty_net','重量结余'),('NetKg_net','净重结余（kg）'),
                   ('LengthQty_net','净长度'),('Rolls_net','净粒数')]}
    functions['stock'] = stock
    return reports, functions
