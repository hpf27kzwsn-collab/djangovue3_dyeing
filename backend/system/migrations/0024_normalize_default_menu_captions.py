from django.db import migrations


# Freeze the old default captions and their replacements for existing menus.
CAPTIONS = {
    'erp_base.SourceDyeHEmployee': (
        ('old_charg_station_id', '负责工位', ('ChargStationID',)),
        ('old_introducer_dept', '介绍人部门', ('IntroducerDept',)),
        ('old_introducer_pos', '介绍人岗位', ('IntroducerPos',)),
        ('old_introducer_relation', '与介绍人关系', ('IntroducerRelation',)),
    ),
    'erp_base.SourceDyePArticle': (
        ('old_article_id', '辅料编码', ('机物料代码',)),
        ('old_modifyer', '修改人', ('Modifyer',)),
    ),
    'erp_base.SourceDyePCustLinker': (
        ('old_email', '电子邮箱', ('Email',)),
        ('old_mobile', '手机号码', ('手机',)),
        ('old_name', '联系人姓名', ('名称',)),
        ('old_office_tel', '办公电话', ('办公室电话',)),
    ),
    'erp_base.SourceDyePCustomer': (
        ('old_customer_id', '往来单位编码', ('客户编码',)),
        ('old_email', '电子邮箱', ('Email',)),
        ('old_name_c', '往来单位全称', ('中文名称',)),
        ('old_tel', '单位电话', ('电话',)),
    ),
    'erp_base.SourceDyePProcess': (
        ('old_is_allowed_to_back', '允许回刷', ('IsAllowedToBack',)),
        ('old_max_work_length', '最大长度', ('MaxWorkLength',)),
        ('old_max_work_weight', '最大重量', ('MaxWorkWeight',)),
        ('old_min_work_length', '最小长度', ('MinWorkLength',)),
        ('old_min_work_vats', '最小缸数', ('MinWorkVats',)),
        ('old_min_work_weight', '最小重量', ('MinWorkWeight',)),
        ('old_sort_number', '排序', ('SortNumber',)),
    ),
    'erp_base.SourceDyePStuff': (
        ('old_last_price', '上批次单价', ('LastPrice',)),
        ('old_stuff_id', '染化料编码', ('染化料代码',)),
    ),
    'erp_production.SourceDyeJobProcess': (
        ('old_modify_date', '修改时间', ('ModifyDate',)),
        ('old_modifyer', '修改人', ('Modifyer',)),
        ('old_process_id', '工序编码', ('工序',)),
        ('old_process_no', '工序顺序', ('序号（第1列）', '序号 [ProcessNo]', '序号')),
        ('old_sheet_series', '单据流水号', ('表单流水',)),
        ('old_station_id', '工位编码', ('站别',)),
        ('old_team_name', '班组名称', ('TeamName',)),
        ('old_wpworker', '刷卡人', ('WPWorker',)),
    ),
    'erp_production.SourceDyeJobSheet': (
        ('old_customer_id', '客户编码', ('客户',)),
        ('old_is_prod_in_finished', '入库标记', ('IsProdInFinished',)),
        ('old_machine_id', '机台编码', ('机台',)),
        ('old_order_sheet_no', '染整订单号', ('订单号（第2列）', '订单号 [OrderSheetNo]', '订单号')),
        ('old_ori_order_series', '原订单流水号', ('订单号（第1列）', '订单号 [OriOrderSeries]', '订单号')),
        ('old_sheet_series', '单据流水号', ('表单流水',)),
    ),
    'erp_production.SourceDyeJobSheetOther': (
        ('old_color_num', '色号', ('ColorNum',)),
        ('old_customer_id', '客户编码', ('CustomerID',)),
        ('old_detail_no', '明细号', ('DetailNo',)),
        ('old_grade', '等级', ('Grade',)),
        ('old_label_id', '标签', ('LabelID',)),
        ('old_remarks', '备注', ('Remarks',)),
        ('old_right_status', '审核状态', ('RightStatus',)),
        ('old_weight_qty', '重量', ('WeightQty',)),
        ('old_yavgdots', '整缸百码扣分', ('YAvgdots',)),
    ),
    'erp_production.SourceDyeJobShiftEmp': (
        ('old_post', '岗位', ('Post',)),
    ),
    'erp_production.SourceDyeStuffWeight': (
        ('old_machine_no', '机台编码', ('机台',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_ware_house_id', '仓库编码', ('仓库名称',)),
    ),
    'erp_production.SourceDyeStuffWeightDetail': (
        ('old_detail_note', '明细备注', ('DetailNote',)),
        ('old_lot_no', '批号', ('LotNo',)),
        ('old_need_qty', '应称量', ('NeedQty',)),
        ('old_phase_no', '称料阶段', ('PhaseNo',)),
        ('old_real_qty', '实称量', ('RealQty',)),
        ('old_sheet_series', '单据流水号', ('SheetSeries',)),
        ('old_stuff_id', '染化料编码', ('StuffID',)),
        ('old_weight_unit', '称量单位', ('WeightUnit',)),
    ),
    'erp_production.SourceDyeTightTubePlan': (
        ('old_customer_id', '客户编码', ('客户',)),
        ('old_sheet_no', '紧筒排产单号', ('制单单号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_production.SourceDyeTightTubePlanDetail': (
        ('old_ltsheet_no', '紧筒排产号', ('排产号',)),
        ('old_machine_id', '机台编码', ('机台',)),
    ),
    'erp_production.SourceDyeWProcess': (
        ('old_job_sheet_no', '工卡号', ('缸号',)),
        ('old_machine_id', '机台编码', ('机台',)),
        ('old_process_id', '工序编码', ('工序',)),
        ('old_right_status', '审核状态', ('RightStatus',)),
        ('old_wprocess_no', '报工流水号', ('刷卡号',)),
    ),
    'erp_purchase.SourceDyeArticlePurMain': (
        ('old_sheet_no', '采购订单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_purchase.SourceDyePurApplyDetail': (
        ('old_detail_no', '采购申请明细号', ('表单明细号（子表）',)),
        ('old_qty', '申请数量', ('数量',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_purchase.SourceDyePurApplyMain': (
        ('old_sheet_no', '采购申请单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_supplier_id', '供应商编码', ('供应商代码',)),
    ),
    'erp_purchase.SourceDyePurDetail': (
        ('old_article_id', '辅料编码', ('物料编码',)),
        ('old_detail_no', '采购明细号', ('表单明细号（子表）',)),
        ('old_price', '采购单价', ('价格',)),
        ('old_qty', '采购数量', ('数量',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_purchase.SourceDyePurMain': (
        ('old_sheet_no', '采购订单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_supplier_id', '供应商编码', ('供应商',)),
    ),
    'erp_purchase.SourceDyeStuffPurMain': (
        ('old_sheet_no', '采购订单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_quality.SourceDyeWDefect': (
        ('old_customer_id', '客户编码', ('客户代码',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_sales.SourceDyeFixedPrice': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
        ('old_customer_id', '客户编码', ('客户',)),
        ('old_sheet_no', '报价单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_sales.SourceDyeFixedPriceDetail': (
        ('old_detail_no', '报价明细号', ('表单明细号（子表）',)),
        ('old_price_unit', '计价单位', ('单位',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_start_date', '生效日期', ('StartDate',)),
    ),
    'erp_sales.SourceDyeOrderColor': (
        ('old_final_dlv_date', '约定交货日期', ('协议交货日期',)),
        ('old_order_qty', '订单数量', ('成品数量',)),
        ('old_out_qty', '订单补数', ('OutQty',)),
        ('old_price', '染整单价', ('染整价格',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_sales.SourceDyeOrderMain': (
        ('old_customer_id', '客户编码', ('客户代码',)),
        ('old_sheet_no', '染整订单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_sales.SourceDyeQuote': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
    ),
    'erp_sampling.SourceDyeDyeLabColor': (
        ('old_color_no', '打样明细号', ('颜色明细号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_width', '幅宽', ('门幅',)),
    ),
    'erp_sampling.SourceDyeDyeLabMain': (
        ('old_customer_id', '客户编码', ('客户名称',)),
        ('old_sheet_date', '打样单日期', ('单据日期（第1列）', '单据日期 [SheetDate]', '单据日期')),
        ('old_sheet_no', '打样单号', ('任务单号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_sheet_status', '单据状态', ('单据日期（第2列）', '单据日期 [SheetStatus]', '单据日期')),
    ),
    'erp_warehouse.SourceDyeArticleIn': (
        ('old_deliverynum', '入仓单号', ('deliverynum',)),
        ('old_sheet_no', '入库单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_supplier_id', '供应商编码', ('供应商代码',)),
        ('old_ware_house_id', '仓库编码', ('仓库代码',)),
    ),
    'erp_warehouse.SourceDyeArticleInDetail': (
        ('old_article_id', '辅料编码', ('物料编码',)),
        ('old_detail_no', '入库明细号', ('表单明细号（子表）',)),
        ('old_fact_dlv_no', '外部送货单号', ('送货单号',)),
        ('old_ori_detail_no', '原入库明细号', ('OriDetailNo',)),
        ('old_pack_unit', '包装单位', ('PackUnit',)),
        ('old_pur_detail_no', '采购明细号', ('采购单明细号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_warehouse.SourceDyeArticleStockBook': (
        ('old_article_id', '辅料编码', ('机物料编码', 'ArticleID')),
        ('old_business_unit_id', '经营单位编码', ('BusinessUnitID',)),
        ('old_stock_flag', '原库存标志', ('库存标志', 'StockFlag')),
        ('old_storage_unit_ids', '库位编码', ('StorageUnitIDs',)),
        ('old_supplier_id', '供应商编码', ('SupplierID',)),
        ('old_ware_house_id', '仓库编码', ('WareHouseID',)),
    ),
    'erp_warehouse.SourceDyeGrayIn': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
        ('old_fact_dlv_no', '外部送货单号', ('送货单号',)),
        ('old_sheet_no', '入库单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_supplier_id', '供应商编码', ('供应商代码',)),
        ('old_ware_house_id', '仓库编码', ('仓库代码',)),
    ),
    'erp_warehouse.SourceDyeGrayInDetail': (
        ('old_length_qty', '入库长度', ('长度',)),
        ('old_pur_detail_no', '采购明细号', ('采购单明细号',)),
        ('old_purchase_orders', '原采购明细号', ('采购单号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_weight_qty', '入库重量', ('重量',)),
    ),
    'erp_warehouse.SourceDyeGrayMaterial': (
        ('old_customer_id', '客户编码', ('客户',)),
        ('old_sheet_no', '提料单号', ('表单号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_warehouse.SourceDyeGrayOut': (
        ('old_cargador1', '搬运工1', ('Cargador1',)),
        ('old_cargador2', '搬运工2', ('Cargador2',)),
        ('old_cargador3', '搬运工3', ('Cargador3',)),
        ('old_cargador4', '搬运工4', ('Cargador4',)),
        ('old_cargador5', '搬运工5', ('Cargador5',)),
    ),
    'erp_warehouse.SourceDyeGrayStockAdjust': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
    ),
    'erp_warehouse.SourceDyeGrayStockBook': (
        ('old_business_unit_id', '经营单位编码', ('BusinessUnitID',)),
        ('old_check_no', '订单明细号', ('CheckNo',)),
        ('old_color_id', '颜色编码', ('ColorID',)),
        ('old_customer_id', '客户编码', ('CustomerID',)),
        ('old_gray_id', '坯料编码', ('GrayID',)),
        ('old_lot_no', '批号', ('LotNo',)),
        ('old_rece_sheet_no', '收料单号', ('ReceSheetNo',)),
        ('old_spec', '规格', ('Spec',)),
        ('old_stock_flag', '原库存标志', ('库存标志', 'StockFlag')),
        ('old_storage_unit_ids', '库位编码', ('StorageUnitIDs',)),
        ('old_supplier_id', '供应商编码', ('SupplierID',)),
        ('old_ware_house_id', '仓库编码', ('WareHouseID',)),
    ),
    'erp_warehouse.SourceDyeGrayStockCheck': (
        ('old_adjust_qty', '调整数量', ('AdjustQty',)),
        ('old_create_date', '创建时间', ('CreateDate',)),
        ('old_creater', '创建人', ('Creater',)),
        ('old_modify_date', '修改时间', ('ModifyDate',)),
        ('old_modifyer', '修改人', ('Modifyer',)),
        ('old_paper_qty', '账面数量', ('PaperQty',)),
        ('old_sheet_date', '单据日期', ('SheetDate',)),
        ('old_sheet_no', '盘点单号', ('SheetNo',)),
        ('old_sheet_series', '单据流水号', ('SheetSeries',)),
        ('old_stock_unit', '库存单位', ('StockUnit',)),
    ),
    'erp_warehouse.SourceDyeProdIn': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
    ),
    'erp_warehouse.SourceDyeProdInRecord': (
        ('old_gray_qty', '坯料重量', ('GrayQty',)),
    ),
    'erp_warehouse.SourceDyeProdLoading': (
        ('old_sheet_no', '装箱单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_warehouse.SourceDyeProdLoadingDetail': (
        ('old_color_num', '色号', ('ColorNum',)),
        ('old_length_qty', '长度', ('LengthQty',)),
        ('old_lot_no', '批号', ('LotNo',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_spec', '规格', ('Spec',)),
        ('old_weight_qty', '重量', ('WeightQty',)),
    ),
    'erp_warehouse.SourceDyeProdOut': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
        ('old_customer_id', '客户编码', ('客户代码',)),
        ('old_sheet_no', '出库单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_warehouse.SourceDyeProdOutDetail': (
        ('old_cust_color_num', '客户色号', ('CustColorNum',)),
        ('old_detail_no', '出库明细号', ('表单明细号（子表）',)),
        ('old_in_sheet_no', '入库单号', ('出库引用的入库单号', 'InSheetNo')),
        ('old_jobattes5', '手感编号', ('Jobattes5',)),
        ('old_order_sheet_no', '染整订单号', ('本厂订单号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
    ),
    'erp_warehouse.SourceDyeProdOutPriceProcess': (
        ('old_detail_no', '出库计价明细号', ('DetailNo',)),
        ('old_price', '工序单价', ('Price',)),
        ('old_process_id', '工序编码', ('ProcessID',)),
        ('old_remarks', '备注', ('Remarks',)),
        ('old_sheet_series', '单据流水号', ('SheetSeries',)),
    ),
    'erp_warehouse.SourceDyeProdStockBook': (
        ('old_business_unit_id', '经营单位编码', ('BusinessUnitID',)),
        ('old_check_no', '订单明细号', ('CheckNo',)),
        ('old_color_id', '颜色编码', ('ColorID',)),
        ('old_customer_id', '客户编码', ('CustomerID',)),
        ('old_lot_no', '批号', ('LotNo',)),
        ('old_prod_id', '本厂规格', ('ProdID',)),
        ('old_spec', '规格', ('Spec',)),
        ('old_stock_flag', '原库存标志', ('库存标志', 'StockFlag')),
        ('old_storage_unit_ids', '库位编码', ('StorageUnitIDs',)),
        ('old_ware_house_id', '仓库编码', ('WareHouseID',)),
    ),
    'erp_warehouse.SourceDyeSemiIn': (
        ('old_create_date', '创建时间', ('CreateDate',)),
        ('old_creater', '创建人', ('Creater',)),
        ('old_modify_date', '修改时间', ('ModifyDate',)),
        ('old_modifyer', '修改人', ('Modifyer',)),
        ('old_remarks', '备注', ('Remarks',)),
        ('old_right_status', '审核状态', ('RightStatus',)),
    ),
    'erp_warehouse.SourceDyeSemiStockAdjust': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
    ),
    'erp_warehouse.SourceDyeSemiStockBook': (
        ('old_business_unit_id', '经营单位编码', ('BusinessUnitID',)),
        ('old_check_no', '订单明细号', ('CheckNo',)),
        ('old_color_id', '颜色编码', ('ColorID',)),
        ('old_customer_id', '客户编码', ('CustomerID',)),
        ('old_lot_no', '批号', ('LotNo',)),
        ('old_prod_id', '本厂规格', ('ProdID',)),
        ('old_rece_sheet_no', '收料单号', ('ReceSheetNo',)),
        ('old_spec', '规格', ('Spec',)),
        ('old_stock_flag', '原库存标志', ('库存标志', 'StockFlag')),
        ('old_stock_unit', '库存单位编码', ('StockUnit',)),
        ('old_storage_unit_ids', '库位编码', ('库位编码（第2列）', 'StorageUnitIDs')),
        ('old_supplier_id', '供应商编码', ('SupplierID',)),
        ('old_ware_house_id', '仓库编码', ('WareHouseID',)),
    ),
    'erp_warehouse.SourceDyeStuffAllot': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
    ),
    'erp_warehouse.SourceDyeStuffAllotDetail': (
        ('old_in_detail_no', '入库明细号', ('InDetailNo',)),
    ),
    'erp_warehouse.SourceDyeStuffIn': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
        ('old_reason', '入仓单号', ('Reason',)),
        ('old_sheet_no', '入库单号', ('表单编号',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_supplier_id', '供应商编码', ('供应商',)),
        ('old_ware_house_id', '仓库编码', ('仓库',)),
    ),
    'erp_warehouse.SourceDyeStuffInDetail': (
        ('old_detail_no', '入库明细号', ('表单明细号（子表）',)),
        ('old_pur_detail_no', '采购明细号', ('采购单明细号',)),
        ('old_qty', '入库数量', ('数量',)),
        ('old_sheet_series', '单据流水号', ('表单流水号',)),
        ('old_stuff_id', '染化料编码', ('染化料代码',)),
        ('old_stuff_name', '染化料名称', ('StuffName',)),
    ),
    'erp_warehouse.SourceDyeStuffOut': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
    ),
    'erp_warehouse.SourceDyeStuffOutDetail': (
        ('old_in_detail_no', '入库明细号', ('原入库明细号', 'InDetailNo')),
    ),
    'erp_warehouse.SourceDyeStuffStockAdjust': (
        ('old_approve_date', '审核时间', ('ApproveDate',)),
        ('old_approver', '审核人', ('Approver',)),
    ),
    'erp_warehouse.SourceDyeStuffStockBook': (
        ('old_lot_no', '批号', ('LotNo',)),
        ('old_stock_flag', '原库存标志', ('库存标志', 'StockFlag')),
        ('old_storage_unit_ids', '库位编码', ('StorageUnitIDs',)),
        ('old_stuff_id', '染化料编码', ('StuffID',)),
        ('old_supplier_id', '供应商编码', ('SupplierID',)),
        ('old_ware_house_id', '仓库编码', ('WareHouseID',)),
    ),
}


def normalize_default_menu_captions(apps, schema_editor):
    menu_fields = apps.get_model('system', 'MenuField').objects.using(schema_editor.connection.alias)
    defaults = menu_fields.filter(creator_id__isnull=True, modifier_id__isnull=True)
    for model, captions in CAPTIONS.items():
        entity = model.lower().replace('.', '_')
        fields = defaults.filter(model=model, menu__component_name=entity)
        for field, title, old_titles in captions:
            fields.filter(field_name=field, title__in=old_titles).update(title=title)


class Migration(migrations.Migration):
    dependencies = [('system', '0023_page_field_display')]

    operations = [
        migrations.RunPython(normalize_default_menu_captions, migrations.RunPython.noop),
    ]
