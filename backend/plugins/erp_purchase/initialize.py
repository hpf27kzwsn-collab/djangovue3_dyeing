from system.models import FieldPermission, Menu, MenuButton, MenuField, Role, RoleMenuButtonPermission, RoleMenuPermission


def register_pricing(new_roles):
    menu = Menu.objects.get(component_name='erp_purchase_purchaseprice')
    parent = Menu.objects.get(component_name='erp_purchase')
    first = menu.parent_id != parent.pk
    if first:
        menu.name = '采购价格'
        menu.parent = parent
        menu.web_path = '/erp/purchase/prices'
        menu.sort = 10
        menu.save(update_fields=['name', 'parent', 'web_path', 'sort'])

    managers = {'erp_business_manager', 'erp_purchase_manager'}
    for role in Role.objects.filter(key__in=managers if first else managers.intersection(new_roles)):
        RoleMenuPermission.objects.get_or_create(role=role, menu=menu)
        for button in MenuButton.objects.filter(menu=menu):
            RoleMenuButtonPermission.objects.get_or_create(role=role, menu_button=button, defaults={'data_range': 3})
        for field in MenuField.objects.filter(menu=menu):
            FieldPermission.objects.get_or_create(role=role, field=field,
                                                 defaults={'is_query': True, 'is_create': True, 'is_update': True})

    if first:
        for entity in ('purdetail', 'articlepurdetail', 'stuffpurdetail', 'fabricpurdetail'):
            key = 'erp_purchase_sourcedye' + entity
            button = MenuButton.objects.get(value=key + ':reprice-purchase-post')
            grants = RoleMenuButtonPermission.objects.filter(menu_button__value=key + ':patch')
            for grant in grants:
                RoleMenuButtonPermission.objects.get_or_create(role=grant.role, menu_button=button,
                                                              defaults={'data_range': grant.data_range})
