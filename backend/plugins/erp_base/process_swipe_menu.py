from django.apps import apps


ROLE_KEYS = {'erp_business_manager', 'erp_production_manager', 'erp_production_operator'}
COMPONENT_NAME = 'erp_process_swipe'
API_ROOT = '/api/plugins/erp/process-swipe/'
SUPERVISOR_ROLES = {'erp_business_manager', 'erp_production_manager'}
SECOND_PHASE_BUTTONS = (
    ('attendance', 'attendance-read', '查看考勤', 0, ROLE_KEYS),
    ('attendance', 'attendance', '上下班签到签退', 1, ROLE_KEYS),
    ('registration', 'registration', '染色登记', 1, ROLE_KEYS),
    ('label', 'label-preview', '刷卡标签预览', 0, ROLE_KEYS),
    ('label', 'label', '发起刷卡标签打印', 1, ROLE_KEYS),
    ('correction', 'correction', '更正刷卡产量', 1, SUPERVISOR_ROLES),
    ('withdrawal', 'withdrawal', '撤回刷卡产量', 1, SUPERVISOR_ROLES),
)
FIELD_WORK_BUTTONS = (
    ('queries', 'queries', '计划、同批及车号查询', 0, ROLE_KEYS),
    ('field-options', 'field-options', '现场处理资料', 0, ROLE_KEYS),
    ('inspection', 'inspection', '现场异常自检互检', 1, ROLE_KEYS),
    ('shift-transfer', 'shift-transfer', '单笔报工调班', 1, SUPERVISOR_ROLES),
)


def register(registry=apps, using='default', new_roles=()):
    def table(name):
        return registry.get_model('system', name).objects.using(using)

    menus = table('Menu')
    production = menus.filter(component_name='erp_production').first()
    if production is None:
        return
    menu, created = menus.get_or_create(component_name=COMPONENT_NAME, defaults={
        'name': '工序刷卡系统', 'parent': production, 'resource': COMPONENT_NAME, 'status': True,
        'web_path': '/erp/production/process-swipe', 'component': 'plugins/erp/ProcessSwipe', 'sort': 10,
    })
    buttons = []
    for action, name, method in (('workstation', '刷卡识别', 1), ('history', '查询报工', 0), ('submit', '保存报工', 1)):
        button, _ = table('MenuButton').get_or_create(value=f'{COMPONENT_NAME}:{action}', defaults={
            'menu': menu, 'name': name, 'method': method, 'api': API_ROOT + action + '/',
        })
        buttons.append(button)
    keys = ROLE_KEYS if created else ROLE_KEYS.intersection(new_roles)
    for role in table('Role').filter(key__in=keys):
        table('RoleMenuPermission').get_or_create(role=role, menu=production)
        table('RoleMenuPermission').get_or_create(role=role, menu=menu)
        for button in buttons:
            table('RoleMenuButtonPermission').get_or_create(role=role, menu_button=button, defaults={'data_range': 3})


def register_second_phase(registry=apps, using='default', new_roles=()):
    register_actions(SECOND_PHASE_BUTTONS, registry, using, new_roles)


def register_field_work(registry=apps, using='default', new_roles=()):
    register_actions(FIELD_WORK_BUTTONS, registry, using, new_roles)


def register_actions(definitions, registry, using, new_roles):
    def table(name):
        return registry.get_model('system', name).objects.using(using)

    menu = table('Menu').filter(component_name=COMPONENT_NAME).first()
    if menu is None:
        return
    for path, key, name, method, allowed in definitions:
        button, created = table('MenuButton').get_or_create(value=f'{COMPONENT_NAME}:{key}', defaults={
            'menu': menu, 'name': name, 'method': method, 'api': API_ROOT + path + '/',
        })
        keys = allowed if created else allowed.intersection(new_roles)
        for role in table('Role').filter(key__in=keys):
            table('RoleMenuButtonPermission').get_or_create(role=role, menu_button=button, defaults={'data_range': 3})
