RESOURCE_OPTIONS = {
    'Account': {'title': '会计科目', 'label_field': 'name'},
    'VoucherWord': {'title': '凭证字', 'label_field': 'name'},
    'AuxCategory': {'title': '核算类别', 'label_field': 'name'},
    'AuxItem': {'title': '核算项目', 'label_field': 'name'},
}
for resource in RESOURCE_OPTIONS.values():
    resource['viewset'] = 'plugins.erp_finance.resources.FinanceMasterViewSet'
