import csv
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from system.catalog import ENTITIES
from system.models import Menu, MenuButton, MenuField

from .models import Account, AccountBook, AccountingPeriod, AuxCategory, CashBankAccount, VoucherWord
from .actions import ROOT, catalog
from .voucher_rules import init_rules


INDUSTRY = [
    ('140301', '自购坯布', '1403', 'D'), ('140302', '染化料', '1403', 'D'),
    ('140303', '机物料', '1403', 'D'), ('220201', '正式应付', '2202', 'C'),
    ('220202', '暂估应付', '2202', 'C'), ('510101', '机物料', '5101', 'D'),
    ('510102', '车间薪酬', '5101', 'D'), ('510103', '水电汽', '5101', 'D'),
    ('510104', '环保费用', '5101', 'D'), ('510105', '折旧', '5101', 'D'),
    ('600101', '染整加工费', '6001', 'C'),
    ('600102', '自产销售收入', '6001', 'C'),
    ('640101', '染整加工成本', '6401', 'D'), ('640102', '自产销售成本', '6401', 'D'),
]

def init_chart(book):
    categories = {}
    for code, name in [('customer', '客户'), ('supplier', '供应商'), ('department', '部门'),
                       ('material', '存货'), ('project', '项目'), ('bank', '银行账户'), ('employee', '职员')]:
        categories[code], _ = AuxCategory.objects.get_or_create(book=book, code=code, defaults={'name': name})
    # 《金蝶账表样例汇编》公开科目参考，2018 口径。客户账套的已有科目保持原样。
    with Path(__file__).with_name('account_reference.csv').open(encoding='utf-8', newline='') as source:
        reference = [tuple(row.values()) for row in csv.DictReader(source)]
    accounts = Account.objects.filter(book=book).in_bulk(field_name='id')
    by_code = {account.code: account for account in accounts.values()}
    for code, name, parent_code, direction in sorted([*reference, *INDUSTRY], key=lambda row: (len(row[0]), row[0])):
        if code in by_code:
            continue
        if parent_code in ('6401', '6001') and parent_code in by_code:
            from .models import AccountPeriodBalance, VoucherLine, VoucherRuleLine
            parent = by_code[parent_code]
            if (VoucherLine.objects.filter(account=parent).exists()
                    or AccountPeriodBalance.objects.filter(account=parent).exists()
                    or VoucherRuleLine.objects.filter(account=parent).exists()):
                # A used leaf cannot silently become a group during an upgrade.
                continue
        quantity = code in {'140301', '140302', '140303'}
        by_code[code] = Account.objects.create(
            book=book, code=code, name=name, parent=by_code.get(parent_code), direction=direction,
            is_cash=code == '1001', is_bank=code == '1002',
            is_quantity=quantity, unit=('件' if code == '140303' else 'kg') if quantity else '',
            aux_category_ids=[categories['customer'].pk] if code == '1122' else [],
        )


def button(menu, key, title, method, path):
    entry, _ = MenuButton.objects.update_or_create(
        value=f'{menu.component_name}:{key}',
        defaults={'menu': menu, 'name': title, 'method': method, 'api': path},
    )
    return entry


def init_navigation():
    root, _ = Menu.objects.update_or_create(component_name=ROOT, defaults={
        'name': '财务总账', 'is_catalog': True, 'web_path': '/finance', 'sort': 30,
        'status': True, 'visible': True,
    })
    pages, actions = catalog()
    menus = {}
    for key, (name, page, path, order) in pages.items():
        master = page == 'system/Resource'
        menus[key], _ = Menu.objects.update_or_create(component_name=key, defaults={
            'name': name, 'parent': root, 'component': page if master else 'plugins/finance/' + page,
            'resource': key if master else '', 'web_path': path, 'sort': order,
            'status': True, 'visible': True,
        })
    for code, name, method, path in actions:
        menu, _, key = code.partition(':')
        button(menus[menu], key, name, method, path)
    # Keep the existing master-data field definitions used by the generic resource page.
    for entity, model in ENTITIES.items():
        if entity not in menus or model._meta.app_label != 'erp_finance':
            continue
        for field in model._meta.fields:
            if field.name in {'code', 'name', 'parent', 'direction', 'enabled', 'category', 'unit', 'is_quantity'}:
                MenuField.objects.get_or_create(menu=menus[entity], model=model._meta.label, field_name=field.name,
                                                defaults={'title': field.verbose_name})


@transaction.atomic
def load():
    from .book_scope import active_code
    book, _ = AccountBook.objects.get_or_create(code=active_code(), defaults={'name': '总账账套'})
    for name in ['记', '收', '付', '转']:
        VoucherWord.objects.get_or_create(book=book, name=name)
    today = timezone.localdate()
    AccountingPeriod.objects.get_or_create(book=book, year=today.year, month=today.month)
    init_chart(book)
    Account.objects.filter(book=book, code='140303', is_quantity=False, unit='').update(is_quantity=True, unit='件')
    from .phase4 import init_mechanism_rules
    init_mechanism_rules(book)
    init_rules(book)
    for account in Account.objects.filter(book=book, code__in=['1001', '1002'], enabled=True, children__isnull=True):
        CashBankAccount.objects.get_or_create(book=book, account=account, bank_item=None,
                                             defaults={'code': account.code, 'name': account.name})
    init_navigation()
