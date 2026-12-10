from system.catalog import ENTITIES


DISPATCH = 'erp_warehouse_sourcedyeprodout'
GRAY_RECEIPT = 'erp_warehouse_sourcedyegrayin'
PURCHASE_ORDER = 'erp_purchase_sourcedyepurmain'
PURCHASE_ORDER_NUMBER = 'PurchaseOrderNo'
PUBLIC_FIELDS = {
    DISPATCH: {'head': ('SheetNo', 'SheetDate', 'CustomerCode'),
               'columns': ('FabricID', 'ColorNum', 'NetKg', 'Rolls', 'OutPacks')},
    'erp_sales_sourcedyefixedprice': {'head': ('SheetNo', 'SheetDate', 'CustomerID', 'CurrencyID'),
                                    'columns': ('ProdID', 'Spec', 'CustColorNum', 'Price', 'PriceUnit')},
}
REPORT_OUTPUTS = {
    'orders': True, 'purchases': False, 'stock': False, 'source_stock_stuff': False,
    'source_stock_article': False, 'source_stock_gray': False, 'source_stock_semi': False,
    'source_stock_product': False, 'packages': False,
}


def source_fields(entity, names):
    model = ENTITIES[entity]
    return [(key, str(model._meta.get_field(model.SOURCE_FIELDS[key]).verbose_name)) for key in names.split()]


def document(entry, title, head, detail=None, columns='', *, parent='source_parent_1', totals=(),
             printing=True, qr=None, row_qr=None):
    spec = {'title': title, 'head': source_fields(entry, head), 'printing': printing, 'qr': qr}
    if detail:
        spec.update(detail=detail, columns=source_fields(detail, columns), parent=parent, total=totals)
        if row_qr:
            spec['row_qr'] = ENTITIES[detail].SOURCE_FIELDS[row_qr]
    return entry, spec


DOCUMENTS = dict([
    # 仓储
    document(DISPATCH, '成品送货单', 'SheetNo SheetDate CustomerCode DlvAddress Remarks Creater',
             'erp_warehouse_sourcedyeprodoutdetail',
             'ContractNo OrderSheetNo FabricID ColorID ColorNum JobSheetNo NetKg Rolls OutPacks Remarks',
             totals=('NetKg', 'Rolls', 'OutPacks')),
    document(GRAY_RECEIPT, '坯布入库单', 'SheetNo SheetDate FactDlvNo SupplierID WareHouseID Remarks',
             'erp_warehouse_sourcedyegrayindetail',
             'ReceSheetNo PurchaseOrders GrayID Spec LotNo Packs Rolls WeightQty LengthQty Remarks',
             totals=('Packs', 'Rolls', 'WeightQty', 'LengthQty')),
    document('erp_warehouse_sourcedyestuffin', '染化料入库单', 'SheetNo SheetDate Reason SupplierID WareHouseID Remarks',
             'erp_warehouse_sourcedyestuffindetail', 'PurDetailNo StuffID StuffName LotNo Qty PackQty PackUnit Remarks',
             totals=('Qty', 'PackQty')),
    document('erp_warehouse_sourcedyearticlein', '辅料入库单', 'SheetNo SheetDate deliverynum SupplierID WareHouseID Remarks',
             'erp_warehouse_sourcedyearticleindetail', 'FactDlvNo PurDetailNo ArticleID Spec InQty PackQty PackUnit Remarks',
             totals=('InQty', 'PackQty')),
    document('erp_warehouse_sourcedyeprodloading', '成品装箱单', 'SheetNo SheetDate CustomerCode DlvAddress CarNo Remarks',
             'erp_warehouse_sourcedyeprodloadingdetail',
             'LineNumber ProdID Spec LotNo ColorNum JobSheetNo Rolls WeightQty LengthQty Remarks',
             totals=('Rolls', 'WeightQty', 'LengthQty')),
    document('erp_warehouse_sourcedyeprodoutdetail', '成品出库细码',
             'DetailNo JobSheetNo ProdID FabricID ColorNum LotNo Remarks',
             'erp_warehouse_sourcedyeprodoutrecord', 'RollNo BarCode Rolls WeightQty LengthQty StorageUnitID',
             totals=('Rolls', 'WeightQty', 'LengthQty')),
    # 生产
    document('erp_production_sourcedyejobsheet', '生产工卡',
             'SheetNo SheetDate CustomerID ProdID Spec LotNo ColorNum CustColorNum MachineID PreVatQty DlvDate',
             'erp_production_sourcedyejobprocess', 'ProcessNo ProcessID StationID', qr='BarCode'),
    document('erp_warehouse_sourcedyegraymaterial', '提料单', 'SheetNo SheetDate CustomerID ProdID Remarks',
             'erp_warehouse_sourcedyegraymaterialdetail', 'JobSheetNo ProdID ColorNum LotNo OrderQty Qty Rolls Remarks'),
    document('erp_production_sourcedyestuffweight', '染化料称料单',
             'SheetNo SheetDate JobSheetNo MachineNo RecipeSheetNo ColorNum WareHouseID Remarks',
             'erp_production_sourcedyestuffweightdetail', 'PhaseNo StuffID LotNo WeightUnit NeedQty RealQty DetailNote',
             parent='series', qr='SheetNo'),
    document('erp_production_sourcedyetighttubeplan', '紧筒排产单', 'SheetNo SheetDate CustomerID ProdID Remarks',
             'erp_production_sourcedyetighttubeplandetail', 'LTSheetNo MachineID ColorNum Rolls',
             parent='series', row_qr='LTSheetNo'),
    # 采购和销售
    document('erp_purchase_sourcedyepurmain', '采购订单', 'SheetNo SheetDate SupplierID ContractNo DlvDate Remarks',
             'erp_purchase_sourcedyepurdetail',
             'DetailNo Spec GrayID ArticleName StuffName Qty Price PriceUnit Amount DlvDate Remarks',
             parent='source_parent_2', totals=('Amount',)),
    document('erp_purchase_sourcedyepurapplymain', '采购申请', 'SheetNo SheetDate Applicant SupplierID DeptID Remarks',
             'erp_purchase_sourcedyepurapplydetail', 'Spec ArticleName StuffName Qty Price Amount GrayDlvDate Remarks',
             printing=False),
    document('erp_sales_sourcedyefixedprice', '染整报价单', 'SheetNo SheetDate CustomerID CurrencyID Linker Remarks',
             'erp_sales_sourcedyefixedpricedetail', 'ProdID Spec CustColorNum Price PriceUnit StartDate Remarks'),
    document('erp_sales_sourcedyeordermain', '染整订单', 'SheetNo SheetDate CustomerID ContractNo Linker CurrencyID Remarks',
             'erp_sales_sourcedyeordercolor', 'CheckNo ProdID Spec ColorNum OrderQty Price Amount DlvDate Remarks'),
    # 质量和打样
    document('erp_quality_sourcedyewdefect', '质量评审单',
             'SheetNo SheetDate JobSheetNo CustomerID ProdID ColorNum Defects DefectRolls DefectQty Result Remarks'),
    document('erp_sampling_sourcedyedyelabmain', '打样单', 'SheetNo SheetDate CustomerID OrderSheetNo DlvSampleDate Remarks',
             'erp_sampling_sourcedyedyelabcolor', 'ColorNo ProdID Spec ColorNum CustColorNum JobSheetNo Remarks'),
])

DOCUMENTS[GRAY_RECEIPT]['columns'].insert(1, (PURCHASE_ORDER_NUMBER, source_fields(PURCHASE_ORDER, 'SheetNo')[0][1]))
