from copy import deepcopy

from .source_resources import RESOURCE_OPTIONS as SOURCE_RESOURCES
RESOURCE_OPTIONS=dict(SOURCE_RESOURCES)

from plugins.erp_base.foundation_catalog import configure_resources
configure_resources(RESOURCE_OPTIONS, 'erp_purchase')

from plugins.erp_base.business_navigation import configure_resources as configure_business_navigation
configure_business_navigation(RESOURCE_OPTIONS, 'erp_purchase')

SUPPLIER = {
    'title': '供应商', 'kind': 'select', 'default': None,
    'remote': {'entity': 'erp_base_sourcedyepcustomer', 'pk': 'old_customer_id', 'label': 'old_short_name',
               'params': {'old_cust_kind_id': '1'},
               'columns': [{'field': 'old_customer_id', 'title': '供应商编码'},
                           {'field': 'old_short_name', 'title': '供应商'}]},
}
UNITS = [{'value': name, 'label': name} for name in ['kg', '吨', 'g', '斤', '米', '件', '箱', '条', '缸', '码']]

RESOURCE_OPTIONS['PurchasePrice'] = {
    'title': '采购价格', 'viewset': 'plugins.erp_purchase.api.PurchasePriceViewSet',
    'serializer': 'plugins.erp_purchase.api.PurchasePriceSerializer',
    'crud_fields': ['supplier_id', 'archive_type', 'archive_id', 'material_name', 'currency', 'quote_unit',
                    'price', 'effective_date', 'last_usable_date'],
    'fields': {'supplier_id': SUPPLIER, 'material_name': {'title': '物料编码及名称'},
               'archive_id': {'title': '物料', 'column': {'show': False}},
               'quote_unit': {'kind': 'autocomplete', 'options': UNITS},
               'last_usable_date': {'title': '最后可用日期', 'kind': 'date', 'excel_kind': 'date'}},
}

for head, supplier_key in [('PurMain', 'old_supplier_id'), ('FabricPurMain', 'old_supplier_id'),
                           ('ArticlePurMain', 'supplier_id'), ('StuffPurMain', 'supplier_id')]:
    config = RESOURCE_OPTIONS['SourceDye' + head]
    config['label_field'] = 'old_sheet_no'
    if supplier_key not in config['crud_fields']:
        config['crud_fields'].insert(config['crud_fields'].index('old_sheet_date') + 1, supplier_key)
    config['crud_fields'] += ['priced_subtotal', 'unpriced_count']
    config['fields'].update({supplier_key: SUPPLIER, 'old_sheet_date': {'default': None, 'required': True},
                             'priced_subtotal': {'title': '已计价小计'}, 'unpriced_count': {'title': '未定价行数'}})

RESOURCE_OPTIONS['SourceDyePurMain']['fields']['old_supplier_id'] = {
    key: value for key, value in SUPPLIER.items() if key != 'title'
}

for head, line in [('FabricPurMain', 'FabricPurDetail'), ('ArticlePurMain', 'ArticlePurDetail'),
                   ('StuffPurMain', 'StuffPurDetail')]:
    head_config = RESOURCE_OPTIONS['SourceDye' + head]
    line_config = RESOURCE_OPTIONS['SourceDye' + line]
    head_config['workflow']['children'].append({
        'entity': 'erp_purchase_sourcedye' + line.lower(), 'title': '采购明细', 'key': 'source_parent_1',
        'atomic': True, 'parent_states': ['unreviewed', None],
    })
    line_config['crud_fields'].insert(3, 'source_parent_1')
    if head == 'FabricPurMain' and not head_config['workflow']['actions']:
        head_config['workflow']['actions'] = [{'key': 'approve', 'title': '审核', 'inputs': []}]

fabric = RESOURCE_OPTIONS['SourceDyeFabricPurDetail']
fabric['crud_fields'] += ['material_archive_type', 'material_archive_id']
fabric['fields']['material_archive_type'] = {
    'kind': 'select', 'options': [{'value': key, 'label': title} for key, title in
                                [('fabric', '坯纱坯料'), ('stuff', '染化料'), ('article', '机物料及辅料'), ('cook', '厨房用品')]],
}

for line in ('PurDetail', 'ArticlePurDetail', 'StuffPurDetail', 'FabricPurDetail'):
    config = RESOURCE_OPTIONS['SourceDye' + line]
    cols = config['crud_fields']
    cols.insert(cols.index('old_price'), 'pricing_unit')
    cols += ['purchase_supplier', 'purchase_price_status']
    config['fields'].update({
        'pricing_unit': {'title': '计价单位', 'kind': 'autocomplete', 'options': UNITS},
        'purchase_supplier': SUPPLIER,
        'purchase_price_status': {'title': '取价状态'},
    })
    if 'old_supplier_id' in cols:
        config['fields']['old_supplier_id'] = {'column': {'show': False}}
    config['workflow']['actions'].append({'key': 'reprice_purchase', 'title': '重新取价', 'inputs': []})
    config['workflow']['purchase_pricing'] = True

common = RESOURCE_OPTIONS['SourceDyePurDetail']
fabric['viewset'] = 'plugins.erp_base.source_api.SourcePurchaseDetailViewSet'
for action in common['workflow']['actions']:
    if action['key'] in {'receive', 'receive_material'}:
        fabric['workflow']['actions'].append(deepcopy(action))

for line in ('PurDetail', 'ArticlePurDetail', 'StuffPurDetail', 'FabricPurDetail'):
    for action in RESOURCE_OPTIONS['SourceDye' + line]['workflow']['actions']:
        if action['key'] == 'receive_material':
            action['inputs'].append({'key': 'pricing_quantity', 'title': '实际计价数量（跨单位时）',
                                     'kind': 'decimal', 'required': False, 'nullable': True, 'options': []})
            if line == 'FabricPurDetail':
                entry = next(field for field in action['inputs'] if field['key'] == 'entry')
                entry['options'].append({'value': 'CookIn', 'label': '厨房用品入库'})

supplier_lot = {'key': 'supplier_lot_no', 'title': '实收供应商批号', 'kind': 'text',
                'required': False, 'nullable': True, 'max_length': 200, 'options': []}
for line in ('PurApplyDetail', 'PurDetail', 'FabricPurDetail', 'StuffPurDetail'):
    for action in RESOURCE_OPTIONS['SourceDye' + line]['workflow']['actions']:
        if action['key'] == 'receive':
            action['inputs'].extend([dict(supplier_lot), {**supplier_lot, 'key': 'lot_no', 'title': '库存批号'}])
        elif action['key'] == 'receive_material':
            action['inputs'].append({**supplier_lot, 'entries': ['StuffIn', 'SmallStuffIn']})
