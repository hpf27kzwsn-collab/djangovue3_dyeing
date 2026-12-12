from django.apps import apps
from django.db import transaction

from system.models import Menu

MENU_PAGES = (
    ('oa_workbench', '审批工作台', 'Workbench', '/oa/workbench'),
    ('oa_launch', '发起申请', 'Launch', '/oa/launch'),
    ('oa_templates', '流程管理', 'Templates', '/oa/templates'),
    ('oa_settings', '部门负责人', 'Settings', '/oa/settings'),
    ('oa_finance_settings', 'OA 财务设置', 'FinanceSettings', '/oa/finance-settings'),
    ('oa_payments', '出纳付款', 'Payments', '/oa/payments'),
)
SEEDS = (
    ('leave', '请假', ('date_range', '请假日期', 'daterange')),
    ('overtime', '加班', ('hours', '加班小时', 'number')),
    ('travel', '出差', ('date_range', '出差日期', 'daterange')),
    ('attendance', '补卡', ('at', '补卡时间', 'datetime')),
    ('seal', '用印', ('document', '用印文件名称', 'text')),
    ('general', '通用申请', None),
)


def default_flow(rule='dept_leader'):
    return {'type': 0, 'nodeName': '发起人', 'childNode': {
        'type': 1, 'key': 'review', 'nodeName': '部门负责人' if rule == 'dept_leader' else '审批人',
        'settype': rule, 'mode': 'or', 'level': 1,
    }}


def install_equipment(registry):
    registry.get_model('system', 'Role').objects.get_or_create(
        key='oa_equipment_receiver', defaults={'name': '设备验收'})
    category, _ = registry.get_model('erp_oa', 'OaCategory').objects.get_or_create(name='设备采购')
    schema = [{'key': 'reason', 'label': '采购用途', 'kind': 'textarea', 'required': True, 'summary': True},
              {'key': 'files', 'label': '附件', 'kind': 'attachment'}]
    flow = default_flow()
    template, created = registry.get_model('erp_oa', 'OaTemplate').objects.get_or_create(
        code='equipment-purchase', defaults={'category': category, 'name': '设备采购申请', 'kind': 'equipment',
            'enabled': True, 'draft': {'form_schema': schema, 'flow_json': flow, 'settings': {}}})
    if created:
        template.current_version = template.versions.create(version=1, form_schema=schema, flow_json=flow)
        template.save(update_fields=['current_version'])
    for book in registry.get_model('erp_finance', 'AccountBook').objects.all():
        registry.get_model('erp_finance', 'VoucherRule').objects.get_or_create(
            book=book, code='equipment-in', defaults={'name': '设备验收暂估'})


def install(registry):
    menu_model = registry.get_model('system', 'Menu')
    role_model = registry.get_model('system', 'Role')
    category_model = registry.get_model('erp_oa', 'OaCategory')
    template_model = registry.get_model('erp_oa', 'OaTemplate')
    version_model = registry.get_model('erp_oa', 'OaTemplateVersion')
    root, _ = menu_model.objects.get_or_create(component_name='oa', defaults={'name': '协同办公', 'is_catalog': True,
                                                                       'icon': 'ep:office-building'})
    for order, (key, name, component, path) in enumerate(MENU_PAGES, 1):
        menu_model.objects.get_or_create(component_name=key, defaults={'parent': root, 'name': name, 'sort': order,
                                   'component': 'plugins/oa/' + component, 'web_path': path})
    role_model.objects.get_or_create(key='oa_admin', defaults={'name': 'OA 管理员'})
    role_model.objects.get_or_create(key='oa_cashier', defaults={'name': 'OA 出纳'})
    role_model.objects.get_or_create(key='oa_finance_reviewer', defaults={'name': 'OA 财务审核'})
    category, _ = category_model.objects.get_or_create(name='人事行政')
    for code, title, special in SEEDS:
        schema = [
            {'key': 'reason', 'label': '事由', 'kind': 'textarea', 'required': True, 'summary': True},
            {'key': 'files', 'label': '附件', 'kind': 'attachment'},
        ]
        if special:
            key, label, kind = special
            schema.insert(0, {'key': key, 'label': label, 'kind': kind, 'required': True, 'condition': True})
        if code == 'travel':
            schema[1:1] = [{'key': 'destination', 'label': '目的地', 'kind': 'text', 'required': True, 'summary': True},
                          {'key': 'budget', 'label': '预计费用', 'kind': 'money'}]
        flow = default_flow('initiator_pick' if code == 'general' else 'dept_leader')
        template, created = template_model.objects.get_or_create(code=code, defaults={
            'name': title, 'category': category, 'enabled': True,
            'draft': {'form_schema': schema, 'flow_json': flow, 'settings': {}},
        })
        if created:
            template.current_version = version_model.objects.create(
                template=template, version=1, form_schema=schema, flow_json=flow,
            )
            template.save(update_fields=['current_version'])
    finance_category, _ = category_model.objects.get_or_create(name='财务', defaults={'sort':20})
    for code, title, kind in (('employee-loan','借款申请','loan'), ('expense-claim','费用报销','expense'),
                              ('pay-request','付款申请','payment')):
        schema = [{'key':'reason','label':'事由','kind':'textarea','required':True,'summary':True},
                  {'key':'files','label':'附件','kind':'attachment'}]
        finance_flow = default_flow()
        finance_flow['childNode']['childNode'] = {'type':1,'key':'finance-review','nodeName':'财务审核',
            'settype':'role','roles':['oa_finance_reviewer'],'mode':'or',
            'editable_fields':['lines'] if kind != 'loan' else []}
        template, created = template_model.objects.get_or_create(code=code, defaults={
            'name':title, 'category':finance_category, 'kind':'finance',
            'finance_kind':kind, 'enabled':True, 'draft':{'form_schema':schema,'flow_json':finance_flow,'settings':{}},
        })
        if created:
            template.current_version = version_model.objects.create(
                template=template, version=1, form_schema=schema, flow_json=finance_flow,
            )
            template.save(update_fields=['current_version'])


@transaction.atomic
def load():
    install(apps)
    install_equipment(apps)


def navigation(request, menus, buttons):
    from .engine import admin
    from .finance_bridge import cashier
    allowed = {'oa_workbench', 'oa_launch'}
    if admin(request.user):
        allowed.update(('oa_templates', 'oa_settings', 'oa_finance_settings'))
    if cashier(request.user):
        allowed.add('oa_payments')
    oa_menus = Menu.objects.filter(component_name__in={'oa', *(item[0] for item in MENU_PAGES)})
    ids = set(oa_menus.values_list('id', flat=True))
    return ([row for row in menus if row['id'] not in ids] +
            list(oa_menus.filter(component_name__in=allowed | {'oa'}, status=True).values()), buttons)
