from system.catalog import ENTITIES


DISPATCH = 'erp_warehouse_sourcedyeprodout'
GRAY_RECEIPT = 'erp_warehouse_sourcedyegrayin'
SEMI_RECEIPT = 'erp_warehouse_sourcedyesemiin'
STUFF_RECEIPT = 'erp_warehouse_sourcedyestuffin'
ARTICLE_RECEIPT = 'erp_warehouse_sourcedyearticlein'
QUOTE = 'erp_sales_sourcedyefixedprice'
RECEIPT_DOCUMENTS = {GRAY_RECEIPT, SEMI_RECEIPT, STUFF_RECEIPT, ARTICLE_RECEIPT}
COMPANY_DOCUMENTS = RECEIPT_DOCUMENTS | {
    DISPATCH, 'erp_warehouse_sourcedyeprodloading', 'erp_purchase_sourcedyepurmain', QUOTE,
    'erp_sales_sourcedyeordermain',
}
COMPACT_DOCUMENTS = COMPANY_DOCUMENTS | {
    'erp_warehouse_sourcedyeprodoutdetail', 'erp_warehouse_sourcedyegraymaterial',
    'erp_production_sourcedyejobsheet', 'erp_production_sourcedyestuffweight', 'erp_production_sourcedyetighttubeplan',
    'erp_quality_sourcedyewdefect',
}
LOT_WIDTH_DOCUMENTS = {
    'erp_warehouse_sourcedyegrayout', 'erp_warehouse_sourcedyesemiout', 'erp_warehouse_sourcedyecarrymaterial',
}
PURCHASE_ORDER = 'erp_purchase_sourcedyepurmain'
PURCHASE_ORDER_NUMBER = 'PurchaseOrderNo'
RECEIPT_UNIT = 'ReceiptUnit'
SUPPLIER_LOT = 'supplier_lot_no'
FIXED_UNITS = {'NetKg': 'kg', 'WeightQty': 'kg', 'LengthQty': 'm'}
RECEIPT_HEADER_REFERENCES = {
    'SupplierName': ('SupplierID', '供应商全称', 'erp_base_sourcedyepcustomer', 'old_customer_id', 'old_name_c'),
    'WarehouseName': ('WareHouseID', '仓库名称', 'erp_base_sourcedyepwarehouse', 'old_ware_house_id', 'old_name'),
}
PUBLIC_FIELDS = {
    DISPATCH: {'head': ('SheetNo', 'SheetDate', 'CustomerCode'),
               'columns': ('FabricID', 'ColorNum', 'LotNo', 'NetKg', 'Rolls', 'OutPacks')},
    QUOTE: {'head': ('SheetNo', 'SheetDate', 'CustomerID'),
            'columns': ('ProdID', 'Spec', 'CustColorNum', 'Price', 'PriceUnit')},
}
REPORT_OUTPUTS = {
    'orders': True, 'purchases': False, 'stock': False, 'source_stock_stuff': False,
    'source_stock_article': False, 'source_stock_gray': False, 'source_stock_semi': False,
    'source_stock_product': False, 'packages': False,
}


def source_fields(entity, names):
    model = ENTITIES[entity]
    titles = {SUPPLIER_LOT: '供应商批号'}
    if model.SOURCE_TABLE in ('ProdOutDetail', 'ProdLoadingDetail'):
        titles['LotNo'] = '成品批号'
    return [(key, titles[key] if key in titles else
             str(model._meta.get_field(model.SOURCE_FIELDS.get(key, key)).verbose_name)) for key in names.split()]


def document(entry, title, head, detail=None, columns='', *, parent='source_parent_1', totals=(),
             printing=True, qr=None, row_qr=None, fixed_units=()):
    spec = {'title': title, 'head': source_fields(entry, head), 'printing': printing, 'qr': qr}
    if detail:
        labels = [(key, f'{label}（{FIXED_UNITS[key]}）' if key in fixed_units else label)
                  for key, label in source_fields(detail, columns)]
        spec.update(detail=detail, columns=labels, parent=parent, total=totals)
        if row_qr:
            spec['row_qr'] = ENTITIES[detail].SOURCE_FIELDS[row_qr]
    return entry, spec


DOCUMENTS = dict([
    # 仓储
    document(DISPATCH, '成品送货单', 'SheetNo SheetDate CustomerCode DlvAddress receipt_contact_name receipt_mobile Remarks Creater',
             'erp_warehouse_sourcedyeprodoutdetail',
             'ContractNo OrderSheetNo ProdID FabricID ColorID ColorNum JobSheetNo LotNo NetKg Rolls OutPacks Remarks',
             totals=('NetKg', 'Rolls', 'OutPacks'), fixed_units=('NetKg',)),
    document(GRAY_RECEIPT, '坯布入库单', 'SheetNo SheetDate FactDlvNo SupplierID WareHouseID Remarks',
             'erp_warehouse_sourcedyegrayindetail',
             'ReceSheetNo PurchaseOrders GrayID Spec LotNo supplier_lot_no Packs Rolls WeightQty LengthQty Remarks',
             totals=('Packs', 'Rolls', 'WeightQty', 'LengthQty'), fixed_units=('WeightQty', 'LengthQty')),
    document(SEMI_RECEIPT, '半成品入库单', 'SheetNo SheetDate SupplierID WareHouseID Remarks',
             'erp_warehouse_sourcedyesemiindetail',
             'ReceSheetNo PurchaseOrders ProdID Spec LotNo supplier_lot_no Packs Rolls WeightQty LengthQty Remarks',
             totals=('Packs', 'Rolls', 'WeightQty', 'LengthQty'), fixed_units=('WeightQty', 'LengthQty')),
    document(STUFF_RECEIPT, '染化料入库单', 'SheetNo SheetDate Reason SupplierID WareHouseID Remarks',
             'erp_warehouse_sourcedyestuffindetail', 'PurDetailNo StuffID StuffName LotNo supplier_lot_no Qty PackQty PackUnit Remarks',
             totals=('Qty', 'PackQty')),
    document(ARTICLE_RECEIPT, '辅料入库单', 'SheetNo SheetDate deliverynum SupplierID WareHouseID Remarks',
             'erp_warehouse_sourcedyearticleindetail', 'FactDlvNo PurDetailNo ArticleID Spec InQty PackQty PackUnit Remarks',
             totals=('InQty', 'PackQty')),
    document('erp_warehouse_sourcedyegrayout', '坯料出库单', 'SheetNo SheetDate CustomerID WareHouseID FactID Remarks',
             'erp_warehouse_sourcedyegrayoutdetail',
             'AssignedNo ReceSheetNo GrayID Spec JobSheetNo LotNo supplier_lot_no Rolls WeightQty LengthQty Remarks',
             totals=('Rolls', 'WeightQty', 'LengthQty'), fixed_units=('WeightQty', 'LengthQty')),
    document('erp_warehouse_sourcedyesemiout', '半成品出库单', 'SheetNo SheetDate CustomerID WareHouseID Remarks',
             'erp_warehouse_sourcedyesemioutdetail',
             'DetailNo ReceSheetNo ProdID Spec JobSheetNo LotNo supplier_lot_no Rolls WeightQty LengthQty Remarks',
             totals=('Rolls', 'WeightQty', 'LengthQty'), fixed_units=('WeightQty', 'LengthQty')),
    document('erp_warehouse_sourcedyeprodloading', '成品装箱单', 'SheetNo SheetDate CustomerCode DlvAddress CarNo Remarks',
             'erp_warehouse_sourcedyeprodloadingdetail',
             'LineNumber ProdID Spec LotNo ColorNum JobSheetNo Rolls WeightQty LengthQty Remarks',
             totals=('Rolls', 'WeightQty', 'LengthQty'), fixed_units=('WeightQty', 'LengthQty')),
    document('erp_warehouse_sourcedyeprodoutdetail', '成品出库细码',
             'DetailNo JobSheetNo ProdID FabricID ColorNum LotNo Remarks',
             'erp_warehouse_sourcedyeprodoutrecord', 'RollNo BarCode Rolls WeightQty LengthQty StorageUnitID',
             totals=('Rolls', 'WeightQty', 'LengthQty'), fixed_units=('WeightQty', 'LengthQty')),
    # 生产
    document('erp_production_sourcedyejobsheet', '生产工卡',
             'SheetNo SheetDate CustomerID ProdID Spec LotNo ColorNum CustColorNum MachineID PreVatQty StockUnit DlvDate',
             'erp_production_sourcedyejobprocess', 'ProcessNo ProcessID StationID', qr='BarCode'),
    document('erp_warehouse_sourcedyegraymaterial', '坯料提料单', 'SheetNo SheetDate CustomerID ProdID Remarks',
             'erp_warehouse_sourcedyegraymaterialdetail', 'JobSheetNo ProdID ColorNum LotNo OrderQty Qty Rolls Remarks'),
    document('erp_warehouse_sourcedyecarrymaterial', '半成品提料单', 'SheetNo SheetDate CustomerID ProdID Remarks',
             'erp_warehouse_sourcedyecarrymaterialdetail',
             'ReceSheetNo JobSheetNo ProdID ColorNum LotNo supplier_lot_no Rolls WeightQty',
             totals=('Rolls', 'WeightQty'), fixed_units=('WeightQty',)),
    document('erp_production_sourcedyestuffweight', '染化料称料单',
             'SheetNo SheetDate JobSheetNo MachineNo RecipeSheetNo ColorNum WareHouseID Remarks',
             'erp_production_sourcedyestuffweightdetail', 'PhaseNo StuffID LotNo WeightUnit NeedQty RealQty DetailNote',
             parent='series', qr='SheetNo'),
    document('erp_production_sourcedyetighttubeplan', '紧筒排产单', 'SheetNo SheetDate CustomerID ProdID Remarks',
             'erp_production_sourcedyetighttubeplandetail', 'LTSheetNo MachineID ColorNum LotNo Rolls',
             parent='series', row_qr='LTSheetNo'),
    # 采购和销售
    document('erp_purchase_sourcedyepurmain', '采购订单', 'SheetNo SheetDate SupplierID ContractNo DlvDate Remarks',
             'erp_purchase_sourcedyepurdetail',
             'DetailNo Spec GrayID ArticleName StuffName Qty ArticleUnit StuffUnit Price PriceUnit Amount DlvDate Remarks',
             parent='source_parent_2', totals=('Amount',)),
    document('erp_purchase_sourcedyepurapplymain', '采购申请', 'SheetNo SheetDate Applicant SupplierID DeptID Remarks',
             'erp_purchase_sourcedyepurapplydetail', 'Spec ArticleName StuffName Qty ArticleUnit StuffUnit Price Amount GrayDlvDate Remarks',
             printing=False),
    document(QUOTE, '染整报价单', 'SheetNo SheetDate CustomerID Linker Remarks',
             'erp_sales_sourcedyefixedpricedetail', 'ProdID Spec CustColorNum Price PriceUnit StartDate Remarks'),
    document('erp_sales_sourcedyeordermain', '染整订单', 'SheetNo SheetDate CustomerID ContractNo Linker Remarks',
             'erp_sales_sourcedyeordercolor', 'CheckNo ProdID Spec ColorNum OrderQty Unit Price Amount FinalDlvDate DlvDate Remarks'),
    # 质量和打样
    document('erp_quality_sourcedyewdefect', '质量评审单',
             'SheetNo SheetDate JobSheetNo CustomerID ProdID ColorNum Defects DefectRolls DefectQty Result Remarks'),
    document('erp_sampling_sourcedyedyelabmain', '打样单', 'SheetNo SheetDate CustomerID OrderSheetNo DlvSampleDate Remarks',
             'erp_sampling_sourcedyedyelabcolor', 'ColorNo ProdID Spec ColorNum CustColorNum JobSheetNo Remarks'),
])

DOCUMENTS[GRAY_RECEIPT]['columns'].insert(1, (PURCHASE_ORDER_NUMBER, source_fields(PURCHASE_ORDER, 'SheetNo')[0][1]))
for entry in RECEIPT_DOCUMENTS:
    DOCUMENTS[entry]['head'].extend((key, reference[1]) for key, reference in RECEIPT_HEADER_REFERENCES.items())
for entry in (STUFF_RECEIPT, ARTICLE_RECEIPT):
    columns = DOCUMENTS[entry]['columns']
    packing = next(index for index, (key, _) in enumerate(columns) if key == 'PackQty')
    columns.insert(packing, (RECEIPT_UNIT, '入库单位'))
