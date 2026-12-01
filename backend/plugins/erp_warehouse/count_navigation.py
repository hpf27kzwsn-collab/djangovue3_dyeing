from django.db import transaction

from system.models import Menu, MenuButton


ROOT = '/api/plugins/erp/inventory/'
ACTIONS = [
    ('query', '查询', 0, ''), ('detail', '查看盘点单', 0, '{id}/'),
    ('create', '新建盘点单', 1, ''), ('update', '录入实盘', 2, '{id}/'),
    ('confirm', '复核', 1, '{id}/confirm/'), ('template', '下载盘点表', 0, '{id}/excel/'),
    ('import', '导入实盘数量', 1, '{id}/excel/'), ('balance', '查看现存量', 0, 'balances/'),
]


def install(menus, buttons):
    parent = menus.filter(component_name='erp_warehouse').first()
    if parent is None:
        return
    for kind, title, order in [('count', '库存盘点', 6), ('opening', '切换期初', 7)]:
        name = 'erp_inventory_' + kind
        menu, _ = menus.update_or_create(component_name=name, defaults={
            'parent': parent, 'name': title, 'component': 'plugins/inventory/Inventory',
            'web_path': '/erp/warehouse/inventory/' + kind, 'sort': order, 'visible': True, 'status': True,
        })
        for code, label, verb, path in ACTIONS:
            buttons.update_or_create(value=name + ':' + code, defaults={
                'menu': menu, 'name': label, 'method': verb, 'api': ROOT + kind + '/' + path,
            })


@transaction.atomic
def load():
    install(Menu.objects, MenuButton.objects)
