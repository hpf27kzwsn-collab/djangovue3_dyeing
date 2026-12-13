from copy import deepcopy

from .source_resources import RESOURCE_OPTIONS as SOURCE_RESOURCES
RESOURCE_OPTIONS=dict(SOURCE_RESOURCES)

from plugins.erp_base.foundation_catalog import configure_resources
configure_resources(RESOURCE_OPTIONS, 'erp_warehouse')

from plugins.erp_base.business_navigation import configure_resources as configure_business_navigation
configure_business_navigation(RESOURCE_OPTIONS, 'erp_warehouse')

for name in ('SourceDyeGrayInDetail', 'SourceDyeSemiInDetail', 'SourceDyeStuffInDetail'):
    options = RESOURCE_OPTIONS[name]
    options['crud_fields'].insert(options['crud_fields'].index('old_lot_no') + 1, 'supplier_lot_no')

LEDGER_EXCEL_TITLES = {
    'old_book_no': '库存流水号', 'old_book_kind': '流水类别', 'old_book_date': '流水日期',
    'old_acc_date': '记账日期', 'old_business_unit_id': '经营单位编码',
    'old_business_kind': '业务类别', 'old_customer_id': '客户编码', 'old_supplier_id': '供应商编码',
    'old_fact_id': '加工厂编码', 'old_ware_house_id': '仓库编码', 'old_storage_unit_id': '库位编码',
    'old_storage_unit_ids': '库位编码', 'old_spec': '规格', 'old_lot_no': '批号',
    'old_color_id': '颜色编码', 'old_color_num': '色号', 'old_grade_id': '等级编码',
    'old_saler_group_id': '销售组编码', 'old_saler_id': '业务员编码', 'old_check_no': '订单明细号',
    'old_sheet_no': '表单编号', 'old_detail_no': '表单明细号', 'old_sheet_series': '表单流水号',
    'old_rece_sheet_no': '收料单号', 'old_in_detail_no': '原入库明细号', 'old_in_qty': '入库数量',
    'old_out_qty': '出库数量', 'old_in_rolls': '入库粒数', 'old_out_rolls': '出库粒数',
    'old_in_packs': '入库件数', 'old_out_packs': '出库件数', 'old_in_gray_qty': '入库坯量',
    'old_out_gray_qty': '出库坯量', 'old_in_length_qty': '入库长度', 'old_out_length_qty': '出库长度',
    'old_in_weight_qty': '入库重量', 'old_out_weight_qty': '出库重量', 'old_in_net_kg': '入库净重',
    'old_out_net_kg': '出库净重', 'old_in_money': '入库金额', 'old_out_money': '出库金额',
    'old_price': '流水单价', 'old_remarks': '备注', 'old_prod_id': '本厂规格', 'old_fabric_id': '客户规格',
    'old_gray_id': '坯料编码', 'old_stuff_id': '染化料编码',
    'old_job_sheet_no': '工卡号', 'old_order_no': '订单号', 'old_dept_id': '部门编码',
    'old_stock_unit': '库存单位编码', 'old_sheet_kind': '单据类别',
    'old_semi_kind_id': '半成品类别编码', 'old_gray_kind_id': '坯料类别编码',
}

WAREHOUSE_EXCEL_TITLES = {
    **{f'SourceDye{table}StockBook': LEDGER_EXCEL_TITLES
       for table in ('Article', 'Stuff', 'Gray', 'Semi', 'Prod')},
    'SourceDyeGrayInDetail': {'old_gray_id': '坯料规格', 'old_prod_id': '成品本厂规格'},
    'SourceDyeProdIn': {'old_real_loss': '实际损耗', 'old_loss': '损耗', 'old_adjusted_loss': '调整后损耗'},
    'SourceDyeProdOutDetail': {'old_in_price': '入库批次单价'},
    'SourceDyeSemiInDetail': {'old_in_rolls': '入库粒数', 'old_rolls': '粒数'},
    'SourceDyeStuffOut': {'old_in_detail_no': '原入库明细号'},
    'SourceDyeStuffOutDetail': {'old_stuff_no': '用料序号'},
}

for name, titles in WAREHOUSE_EXCEL_TITLES.items():
    options = RESOURCE_OPTIONS[name]
    fields = dict(options.get('fields', {}))
    for key, title in titles.items():
        if key in options['crud_fields']:
            fields[key] = {**fields.get(key, {}), 'excel_title': title}
    RESOURCE_OPTIONS[name] = {**options, 'fields': fields}

RESOURCE_OPTIONS['SourceDyeStuffStockBook']['viewset'] = 'plugins.erp_warehouse.stock_pagination.StockBookViewSet'

cook = RESOURCE_OPTIONS['SourceDyeCookInDetail']
cook['viewset'] = 'plugins.erp_base.source_api.SourcePurchaseReceiptLineViewSet'
return_action = next(action for action in RESOURCE_OPTIONS['SourceDyeStuffInDetail']['workflow']['actions']
                     if action['key'] == 'return_purchase')
cook['workflow']['actions'].append(deepcopy(return_action))
for name in ('SourceDyeArticleInDetail', 'SourceDyeStuffInDetail', 'SourceDyeCookInDetail'):
    action = next(action for action in RESOURCE_OPTIONS[name]['workflow']['actions'] if action['key'] == 'return_purchase')
    action['inputs'].append({'key': 'pricing_quantity', 'title': '实退原计价数量（跨单位时）', 'kind': 'decimal',
                             'required': False, 'nullable': True, 'options': []})
