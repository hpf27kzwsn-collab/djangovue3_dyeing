from django.db import transaction
from system.models import Menu, MenuButton


def install_navigation(menus, buttons):
    parent = menus.filter(component_name='erp_production').first()
    if parent is None:
        return
    for slug, title, component, order in (
        ('board', '实时缸位看板', 'Board', 1),
        ('daily', '基础生产日报', 'Daily', 2),
    ):
        key = 'erp_kanban_' + slug
        menu, _ = menus.update_or_create(component_name=key, defaults={
            'parent': parent, 'name': title, 'component': 'plugins/kanban/' + component,
            'web_path': '/kanban/' + slug, 'sort': order, 'visible': True, 'status': True,
        })
        buttons.update_or_create(value=key + ':query', defaults={
            'menu': menu, 'name': '查询', 'method': 0, 'api': '/api/plugins/kanban/' + slug + '/',
        })


@transaction.atomic
def load():
    install_navigation(Menu.objects, MenuButton.objects)
