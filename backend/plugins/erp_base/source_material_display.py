"""单据物料名称的只读投影，按明确的档案及业务字段取数。"""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from types import SimpleNamespace

from django.apps import apps
from django.db.models.functions import RTrim, Upper

from core.permissions import ApiPermission, field_access, scoped_queryset
from .source_context import document_context
from .source_entry_services import entry_for


ARCHIVES = {
    'gray': ('SourceDyePGray', 'old_gray_id', 'old_name_c'),
    'stuff': ('SourceDyePStuff', 'old_stuff_id', 'old_name'),
    'article': ('SourceDyePArticle', 'old_article_id', 'old_name'),
    'cook': ('SourceDyePCook', 'old_cook_id', 'old_name'),
}
STOCK_ARCHIVES = {'stuff': 'stuff', 'article': 'article', 'gray': 'gray',
                  'semi': 'gray', 'product': 'gray'}

# 同一原字段在不同单据可以是代码、别名或附加说明。
CODE_GROUPS = (
    ('gray', 'old_gray_id', '''
        GrayInDetail GrayOutDetail GrayStock GrayStockBook GrayStockAdjustDetail GrayStorageAdjustDetail
        GrayStockCheck GrayBalanceDetail GrayStockSpecUpDetail JobAssign OrderAssign OrderAssign2
        CusBasicsPriceDetail PTSampleRegistDetail PrintColorSeparate ODMInDetail ODMOutDetail PurDetail
        ColorChangeRisk
    '''),
    ('gray', 'old_prod_id', '''
        SemiInDetail SemiOutDetail SemiStock SemiStockBook SemiStockAdjustDetail SemiAxisBook SemiAxisRemain
        ProdIn ProdOutDetail ProdLoadingDetail ProdStock ProdStockBook ProdStockAdjustDetail
        ProdStorageAdjustDetail ProdStockCheckDetail SemiStockSpecUpDetail RecordYield OutPlanDetail
        StuffWeight PStuffWeight StuffWeightJobSheetNo DyeRecipe PrintRecipe DyeDipsRecord DyeLabColor
        ColorCard DyeColor DyeReprint PrintingTest PrintLabMain FixedPriceDetail QuoteDetail PriceAdjustDetail
        OrderMain OrderColor OrderInfo CusAddPriceDetail ZDAddPriceDetail QuoteItemPrice FeelOfferDetail
        ClothGetMoneyDetail GetClothNoticeDetail JobSheet JobCombineOrder JobInWareEdit JobOutWareEdit
        JobSheetReceive JobSheetRegister GetJobSheetReceive JobSheetOther GrayMaterial GrayMaterialDetail
        CarryMaterial CarryMaterialDetail TightTube TightTubeDetail TightTubePlan TightTubePlanDetail
        OutWorkApplyDetail SemiOutWorkApplyDetail WDefect FARDetail DefectiveInDetail DefectiveOutDetail
        QualityRegister QualityAccident QualityDeduction ProdTest ProcessCraft StandCraft dyeCheckout
        ColoringCheck compensatedetail JingShaRegister JingShaRegisterDetail AddDyeWProcessStep
        GrayInDetail ColorChangeRisk GrayPostionUp SemiPostionUp
    '''),
    ('gray', 'old_fabric_id', 'PurApplyDetail SampleInDetail SampleOutDetail SampleStockBook'),
    ('gray', 'old_from_gray_id', 'GrayStockAllot'),
    ('gray', 'old_to_gray_id', 'GrayStockAllot'),
    ('gray', 'old_from_fabric_id', 'ProdStockAllot'),
    ('gray', 'old_to_fabric_id', 'ProdStockAllot'),
    ('gray', 'old_upgray_id', 'GrayStockSpecUpDetail'),
    ('gray', 'old_upprod_id', 'SemiStockSpecUpDetail'),
    ('gray', 'old_new_prod_id', 'JobSheet'),
    ('stuff', 'old_stuff_id', '''
        StuffInDetail StuffOutDetail DyeStuffOutDetail StuffOutApplyDetail StuffStock StuffStockBook
        StuffStockAdjustDetail StuffAllotDetail StuffChange StuffWeightDetail PStuffWeightDetail
        StuffWeightPrint DyeRecipeDetail DyeDipsRecordDetail PrintRecipeDetail StuffDeptApplyDetail
        PurApplyDetail PurDetail StuffPurDetail MaterialPriceAdjustDetail WashTheTankDye
    '''),
    ('stuff', 'old_ori_stuff_id', 'StuffChange'),
    ('stuff', 'old_dye_stuff_code', 'PrintingTestStuff'),
    ('article', 'old_article_id', '''
        ArticleInDetail ArticleOutDetail ArticleOutApplyDetail ArticleDeptApplyDetail ArticleStock ArticleStockBook
        ArticleStockAdjustDetail PurApplyDetail PurDetail ArticlePurDetail MachineCarePlanDetail
        MachineFaultArticleInfo MaterialPriceAdjustDetail
    '''),
    ('cook', 'old_cook_id', 'CookInDetail OtherInDetail'),
)

PARENTS = {
    'GrayInRecord': ('gray', 'erp_warehouse.SourceDyeGrayInDetail', 'old_gray_id'),
    'SemiInRecord': ('gray', 'erp_warehouse.SourceDyeSemiInDetail', 'old_prod_id'),
    'ProdInRecord': ('gray', 'erp_warehouse.SourceDyeProdIn', 'old_prod_id'),
    'ProdOutRecord': ('gray', 'erp_warehouse.SourceDyeProdOutDetail', 'old_prod_id'),
    'DefectiveOutRecord': ('gray', 'erp_quality.SourceDyeDefectiveOutDetail', 'old_prod_id'),
}
CUSTOMER_SPECS = {
    'OrderColor': ('old_cust_fabric_name', 'erp_sales.SourceDyeOrderMain'),
    'JobSheet': ('old_cust_self_product', None),
}
ORIGIN_LABELS = {'document_text': '原单', 'upstream_document_text': '上游单据', 'master_current': '当前档案'}
ORIGINS = {
    'material_customer_name': '客户品名来源',
    'material_supplier_name': '供应商规格来源',
}
SUPPLIER_RECEIPTS = {
    'GrayInDetail': 'erp_warehouse.SourceDyeGrayIn',
    'SemiInDetail': 'erp_warehouse.SourceDyeSemiIn',
}
ROW_FIELDS = defaultdict(list)


@dataclass(frozen=True)
class DisplayField:
    key: str
    title: str
    source: str
    inline: bool = False


def name_title(archive):
    return {'gray': '本厂规格名称', 'stuff': '染化料品名', 'article': '机物料品名',
            'cook': '用品名称'}[archive]


CODE_TITLES = {
    'old_from_gray_id': '来源本厂规格名称', 'old_to_gray_id': '目标本厂规格名称',
    'old_from_fabric_id': '来源本厂规格名称', 'old_to_fabric_id': '目标本厂规格名称',
    'old_upgray_id': '调整后规格名称', 'old_upprod_id': '调整后规格名称',
    'old_new_prod_id': '成品规格名称', 'old_ori_stuff_id': '原染化料品名',
}
for archive, code, tables in CODE_GROUPS:
    for table in tables.split():
        ROW_FIELDS[table].append((archive, code))


@lru_cache(maxsize=None)
def fields_for(model):
    from .source_lot_references import LOT_RECEIPT_TABLES

    table = model.SOURCE_TABLE
    definitions = [DisplayField(code + '__display_name',
                                '关联产品规格名称' if (table, code) == ('GrayInDetail', 'old_prod_id')
                                else CODE_TITLES.get(code, name_title(archive)), code, True)
                   for archive, code in ROW_FIELDS.get(table, ())]
    first_gray = next((code for archive, code in ROW_FIELDS.get(table, ()) if archive == 'gray'), None)
    if first_gray:
        title = ('来源父系规格' if table in ('GrayStockAllot', 'ProdStockAllot') else
                 '原规格父系' if table in ('GrayStockSpecUpDetail', 'SemiStockSpecUpDetail') else '父系规格')
        definitions.append(DisplayField('material_father_name', title, first_gray))
    if table in PARENTS:
        definitions.append(DisplayField('material_parent_prod_name', '所属本厂规格名称', 'source_parent_1'))
    if table in CUSTOMER_SPECS:
        definitions.append(DisplayField('material_customer_name', '客户品名', 'old_prod_id'))
    if table in SUPPLIER_RECEIPTS:
        definitions.append(DisplayField('material_supplier_name', '供应商规格', 'source_parent_1'))
    if table in LOT_RECEIPT_TABLES:
        definitions.append(DisplayField('receipt_supplier_lot_no', '供应商批号', 'old_rece_sheet_no'))
    if table == 'RecordYield':
        definitions.extend([
            DisplayField('package_material_source', '逐件用料来源', 'old_job_sheet_no'),
            DisplayField('job_material_lots', '工卡领用单', 'old_job_sheet_no'),
        ])
    return definitions


def requested_fields(request):
    explicit = request.query_params.get('_fields')
    if explicit:
        return explicit.split(',')
    return () if request.query_params.get('query') else None


def visible_fields(model, access, names):
    from .source_lot_references import can_read_supplier_lot

    return [field for field in fields_for(model)
            if access.get(field.source, {'is_query': True})['is_query']
            and (field.key != 'receipt_supplier_lot_no' or can_read_supplier_lot(names, model))]


def append_metadata(fields, model, access, names):
    by_key = {field['key']: field for field in fields if field['is_query']}
    for definition in visible_fields(model, access, names):
        if definition.inline:
            if definition.source in by_key:
                by_key[definition.source]['material_display'] = definition.key
            continue
        fields.append({'key': definition.key, 'title': definition.title, 'kind': 'text',
                       'readonly': True, 'required': False, 'is_query': True,
                       'is_create': False, 'is_update': False, 'options': [], 'material_name': True,
                       'material_dependency': definition.source,
                       'material_origin': definition.key + '_origin' if definition.key in ORIGINS else None,
                       'column': {'sortable': False}})


def normalize(value):
    return (value or '').rstrip(' ').upper()


def unique(values):
    return next(iter(values)) if len(values) == 1 else None


def purchase_family(item, access):
    entry = entry_for(item)
    if entry in ('PurDetail', 'PurDetailList'):
        return 'gray'
    if entry in ('ArticlePurDetail', 'qry_ArticlePurApplyQuery'):
        return 'article'
    if entry in ('StuffPurDetail', 'qry_StuffPurApplyQuery'):
        return 'stuff'
    parents = [(f'source_parent_{index}', family) for index, family in enumerate(('article', 'gray', 'stuff'), 1)
               if getattr(item, f'source_parent_{index}_id')]
    if len(parents) == 1:
        field, family = parents[0]
        if access.get(field, {'is_query': True})['is_query']:
            return family
    return None


class MaterialNames:
    def __init__(self, request):
        self.user = request.user
        self.access = {}
        self.scopes = {}

    def permissions(self, model):
        if model not in self.access:
            self.access[model] = field_access(self.user, model)
        return self.access[model]

    def allowed(self, model, field):
        return self.user.is_superuser or self.permissions(model).get(field, {}).get('is_query', False)

    def source_scope(self, model):
        if model not in self.scopes:
            scope = SimpleNamespace(user=self.user, method='GET',
                                    path='/api/system/' + model._meta.label_lower.replace('.', '_') + '/')
            self.scopes[model] = (scoped_queryset(model.objects.all(), scope)
                                  if ApiPermission().has_permission(scope, None) else None)
        return self.scopes[model]

    def can_read_source(self, model, columns):
        return all(self.allowed(model, field) for field in columns) and self.source_scope(model) is not None

    def source(self, label, columns):
        model = apps.get_model(label)
        return self.source_scope(model) if self.can_read_source(model, columns) else model.objects.none()

    def archive(self, family, values, *extras):
        values = {code for value in values if (code := normalize(value))}
        if not values:
            return {}
        model_name, code, name = ARCHIVES[family]
        label = 'erp_base.' + model_name
        model = apps.get_model(label)
        columns = [column for column in (name, *extras) if self.allowed(model, column)]
        if not columns:
            return {}
        matches = defaultdict(lambda: defaultdict(set))
        query = self.source(label, [code, *columns]).order_by().annotate(normalized_code=Upper(RTrim(code)))
        for row in query.filter(normalized_code__in=values).values_list('normalized_code', *columns):
            for field, value in zip(columns, row[1:]):
                if value and value.strip():
                    matches[row[0]][field].add(value.rstrip(' '))
        result = {}
        for number, fields in matches.items():
            if len(fields[name]) > 1:
                continue
            result[number] = {field: unique(values) for field, values in fields.items()}
        return result

    def names(self, family, values):
        master_name = ARCHIVES[family][2]
        return {key: row.get(master_name) for key, row in self.archive(family, values).items()}

    def decorate(self, family, rows, source, output='material_name'):
        names = self.names(family, (row.get(source) for row in rows))
        for row in rows:
            row[output] = names.get(normalize(row.get(source)))

    def documents(self, model, items, requested=None):
        for row in items:
            row._material_display = {}
        if not items:
            return
        requested = None if requested is None else set(requested)
        if requested is not None and not any(
                field.key in requested or field.key + '_origin' in requested for field in fields_for(model)):
            return
        access = self.permissions(model)
        definitions = {field.key: field for field in visible_fields(model, access, self)}
        selected = set(definitions) if requested is None else requested & (
            set(definitions) | {key + '_origin' for key in ORIGINS if key in definitions})
        archives = defaultdict(list)
        pending = []
        table = model.SOURCE_TABLE
        for row in items:
            family = purchase_family(row, access) if table == 'PurDetail' else None
            for archive, code in ROW_FIELDS.get(table, ()):
                name_key = code + '__display_name'
                father = ('material_father_name' in selected and archive == 'gray'
                          and definitions['material_father_name'].source == code)
                if name_key not in selected and not father:
                    continue
                if table == 'PurDetail' and family != archive:
                    continue
                value = getattr(row, code)
                archives[archive].append(value)
                pending.append((row, archive, value, name_key, father))
        if table in PARENTS and 'material_parent_prod_name' in selected:
            archive, parent, code = PARENTS[table]
            parents = dict(self.source(parent, [code]).filter(
                pk__in=[row.source_parent_1_id for row in items]).values_list('pk', code))
            for row in items:
                value = parents.get(row.source_parent_1_id)
                archives[archive].append(value)
                pending.append((row, archive, value, 'material_parent_prod_name', False))
        lookups = {family: self.archive(family, codes, *(
            ['old_father_gray_id'] if family == 'gray' and 'material_father_name' in selected else []))
                   for family, codes in archives.items()}
        for row, archive, value, name_key, father in pending:
            result = lookups[archive].get(normalize(value), {})
            if name_key in selected:
                row._material_display[name_key] = result.get(ARCHIVES[archive][2])
            if father:
                row._material_display['material_father_name'] = result.get('old_father_gray_id')
        if ('material_customer_name' in selected or 'material_customer_name_origin' in selected):
            self.customer_specs(model, items)
        if ('material_supplier_name' in selected or 'material_supplier_name_origin' in selected):
            self.supplier_specs(table, items)
        if 'receipt_supplier_lot_no' in selected:
            from .source_lot_references import LOT_RECEIPT_TABLES, receipt_for_reference, supplier_lot

            lots = {}
            for row in items:
                reference = (row.source_batch_id, row.old_rece_sheet_no)
                if reference not in lots:
                    lots[reference] = supplier_lot(self, receipt_for_reference(self, *reference, tables=LOT_RECEIPT_TABLES[table]))
                row._material_display['receipt_supplier_lot_no'] = lots[reference]
        if table == 'RecordYield' and selected & {'package_material_source', 'job_material_lots'}:
            from .source_lot_references import job_material_lots, package_receipt

            for row in items:
                receipt = package_receipt(self, row)
                if receipt and 'package_material_source' in selected:
                    row._material_display['package_material_source'] = ' / '.join(receipt.values())
                if not receipt and 'job_material_lots' in selected:
                    row._material_display['job_material_lots'] = '、'.join(
                        ' / '.join(lot.values()) for lot in job_material_lots(self, row)
                    )

    def customer_specs(self, model, items):
        raw, parent = CUSTOMER_SPECS[model.SOURCE_TABLE]
        if not self.allowed(model, raw):
            return
        candidates = [row for row in items if not (getattr(row, raw) or '').strip() and row.old_prod_id]
        if model.SOURCE_TABLE == 'JobSheet':
            origins = {}
            for row in candidates:
                context = document_context(row)
                if context and (origin := context.effects.get('first_card_origin')):
                    origins[row.pk] = origin['line']['source']['id']
            if origins:
                lines = self.source('erp_sales.SourceDyeOrderColor', ['old_cust_fabric_name']).filter(pk__in=origins.values())
                names = dict(lines.values_list('pk', 'old_cust_fabric_name'))
                for row in candidates:
                    name = names.get(origins.get(row.pk))
                    if name and name.strip():
                        row._material_display.update(material_customer_name=name,
                                                     material_customer_name_origin='upstream_document_text')
                candidates = [row for row in candidates if 'material_customer_name' not in row._material_display]
        if not candidates:
            return
        if parent:
            if not self.allowed(model, 'source_parent_1'):
                return
            customers = dict(self.source(parent, ['old_customer_id']).filter(
                pk__in=[row.source_parent_1_id for row in candidates]).values_list('pk', 'old_customer_id'))
            pairs = [(row, normalize(customers.get(row.source_parent_1_id))) for row in candidates]
        else:
            if not self.allowed(model, 'old_customer_id'):
                return
            pairs = [(row, normalize(row.old_customer_id)) for row in candidates]
        pairs = [(row, customer) for row, customer in pairs if customer]
        aliases = defaultdict(set)
        fields = ['old_customer_id', 'old_fabric_id', 'old_kind', 'old_cust_fabric_name']
        source = self.source('erp_base.SourceDyePFabricCust', fields).order_by().annotate(
            material_code=Upper(RTrim('old_fabric_id')), customer_code=Upper(RTrim('old_customer_id')))
        matching = source.filter(old_kind='G', material_code__in={normalize(row.old_prod_id) for row, _ in pairs},
                                 customer_code__in={customer for _, customer in pairs})
        for material, customer, value in matching.values_list('material_code', 'customer_code', 'old_cust_fabric_name'):
            if value and value.strip():
                aliases[material, customer].add(value.rstrip(' '))
        for row, customer in pairs:
            value = unique(aliases[normalize(row.old_prod_id), customer])
            if value:
                row._material_display.update(material_customer_name=value, material_customer_name_origin='master_current')

    def supplier_specs(self, table, items):
        from .source_context import SourceDocumentContext

        parents = self.source(SUPPLIER_RECEIPTS[table], []).filter(pk__in=[row.source_parent_1_id for row in items])
        origins = SourceDocumentContext.objects.filter(entity=SUPPLIER_RECEIPTS[table], object_id__in=parents.values('pk'))
        by_line = {}
        for context in origins:
            origin = context.effects.get('purchase_origin', {})
            if origin.get('entity') == 'erp_purchase.SourceDyePurDetail' and origin.get('line_id'):
                by_line[context.object_id, origin['line_id']] = origin['source']['id']
        if not by_line:
            return
        source_fields = ['old_fabric_id', 'source_parent_2']
        purchases = self.source('erp_purchase.SourceDyePurDetail', source_fields).filter(
            pk__in=by_line.values(), source_parent_2__isnull=False)
        names = dict(purchases.values_list('pk', 'old_fabric_id'))
        for row in items:
            value = names.get(by_line.get((row.source_parent_1_id, row.pk)))
            if value:
                row._material_display.update(material_supplier_name=value, material_supplier_name_origin='upstream_document_text')
