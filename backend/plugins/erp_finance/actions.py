from functools import lru_cache

from core.permissions import METHODS, matches


PREFIX = '/api/plugins/finance/'
ROOT = 'erp_finance'
PAGES = {
    'finance_vouchers': ('记账凭证', 'Vouchers', '/finance/vouchers', 1),
    'finance_generation': ('业务凭证生成', 'Generation', '/finance/generation', 20),
    'finance_cashbook': ('出纳工作台', 'Cashbook', '/finance/cashbook', 21),
    'finance_period_end': ('财务期末处理', 'PeriodEnd', '/finance/period-end', 22),
    'finance_settings': ('会计设置', 'Settings', '/finance/settings', 23),
    'finance_permissions': ('财务权限', 'Permissions', '/finance/permissions', 24),
    'finance_bank-reconciliation': ('银行对账', 'BankReconciliation', '/finance/bank-reconciliation', 25),
    'finance_cash-flow': ('现金流量表', 'CashFlow', '/finance/cash-flow', 26),
}
ROWS = {
    'finance_vouchers': (
        ('list', '查询凭证', 0, 'vouchers/'), ('detail', '凭证详情', 0, 'vouchers/{id}/'),
        ('reference', '财务基础资料', 0, 'reference/'),
        ('create', '手工制单', 1, 'vouchers/'), ('update', '修改草稿', 2, 'vouchers/{id}/'),
        ('void', '作废', 1, 'vouchers/{id}/void/'),
        ('correction', '冲销或补充', 1, 'vouchers/{id}/corrections/'),
        ('attachments', '查看附件', 0, 'vouchers/{id}/attachments/'),
        ('attachment-file', '查看或下载原件', 0, 'vouchers/{id}/attachments/{id}/'),
        ('attachment-source', '查看或下载源单原件', 0, 'vouchers/{id}/source-attachments/{id}/'),
        ('attachment-add', '上传凭证附件', 1, 'vouchers/{id}/attachments/'),
        ('attachment-delete', '移除凭证附件', 3, 'vouchers/{id}/attachments/{id}/'),
        ('pdf-preview', '预览凭证 PDF', 0, 'vouchers/{id}/pdf/preview/'),
        ('pdf-print', '导出凭证 PDF', 0, 'vouchers/{id}/pdf/'),
        ('pdf-batch', '期间批量导出 PDF', 0, 'vouchers/pdf/'),
        ('period', '新增期间', 1, 'periods/'), ('aux-item', '新增核算项目', 1, 'aux-items/'),
    ),
    'finance_generation': (
        ('pending', '待生成单据', 0, 'pending-documents/'), ('links', '生成明细', 0, 'generation-links/'),
        ('generate', '生成凭证', 1, 'generate-vouchers/'),
        ('preview', '预览业务凭证', 1, 'generate-vouchers/preview/'),
        ('withdraw', '撤销生成', 1, 'vouchers/{id}/withdraw-generation/'),
        ('release', '冲销后重办', 1, 'vouchers/{id}/release-reversed-source/'),
        ('invoices', '查询发票', 0, 'invoices/'), ('invoice-add', '登记发票', 1, 'invoices/'),
        ('invoice-confirm', '确认发票匹配', 1, 'invoices/{id}/confirm/'),
        ('invoice-void', '作废发票登记', 1, 'invoices/{id}/void/'),
    ),
    'finance_cashbook': (
        ('accounts', '查询资金账户', 0, 'cash-accounts/'), ('add-account', '新增资金账户', 1, 'cash-accounts/'),
        ('account-detail', '查看资金账户维护资料', 0, 'cash-accounts/{id}/'),
        ('edit-account', '编辑资金账户资料', 2, 'cash-accounts/{id}/'),
        ('entries', '查询日记账', 0, 'cash-journals/'), ('add-entry', '手工登账', 1, 'cash-journals/'),
        ('entry-pdf', '导出收付款凭据 PDF', 0, 'cash-journals/{id}/pdf/'),
        ('edit-entry', '修改未关联流水', 2, 'cash-journals/{id}/'),
        ('delete-entry', '删除未关联流水', 3, 'cash-journals/{id}/'),
        ('import', '总账引入', 1, 'cash-journals/import/'),
        ('generate', '日记账生成凭证', 1, 'cash-journals/{id}/generate/'),
        ('targets', '查询资金核销来源', 0, 'cash-journals/{id}/targets/'),
        ('prepay', '预付转抵', 1, 'cash-journals/{id}/prepay/'),
        ('withdraw', '撤销日记账生成', 1, 'cash-journals/{id}/withdraw/'),
    ),
    'finance_bank-reconciliation': (
        ('query', '查询银行对账单', 0, 'bank-statements/'),
        ('template', '银行对账单导入模板', 0, 'bank-statements/template/'),
        ('import', '导入或替换对账单', 1, 'bank-statements/'),
        ('candidates', '查询待勾对日记账', 0, 'bank-statement-lines/{id}/candidates/'),
        ('match', '勾对日记账', 1, 'bank-statement-lines/{id}/match/'),
        ('register-journal', '由银行流水登账', 1, 'bank-statement-lines/{id}/register-journal/'),
        ('unmatch', '取消勾对', 1, 'bank-statement-lines/{id}/unmatch/'),
        ('adjustment', '查询银行存款余额调节表', 0, 'bank-adjustment/'),
        ('export', '导出银行存款余额调节表', 0, 'bank-adjustment/export/'),
    ),
    'finance_cash-flow': (
        ('query', '查询现金流量表', 0, 'cash-flow/'),
        ('export', '导出现金流量表', 0, 'cash-flow/export/'),
        ('check', '查看现金流量检查', 0, 'cash-flow/check/'),
        ('confirm', '确认分录现金流量', 2, 'cash-flow/lines/{id}/'),
        ('scope', '设置现金及现金等价物范围', 2, 'cash-flow/scope/'),
    ),
    'finance_period_end': tuple((key, title, method, f'period-end/{key}/') for key, title, method in (
        ('status', '查看期末检查', 0), ('opening-template', '期初导入模板', 0),
        ('opening', '期初试算与导入', 1), ('cost', '领用成本制证', 1), ('issue-return', '领用退回制证', 1),
        ('inventory', '库存关账和反关账', 1),
        ('cost-lines', '查询库存核算记录', 0), ('cost-config', '设置库存计价切换', 1),
        ('cost-inputs', '维护月末核算依据', 1), ('cost-adjust', '确认库存补差', 1),
        ('cost-trial', '试算库存成本', 1), ('cost-confirm', '确认库存计价', 1),
        ('cost-unconfirm', '撤销库存计价', 1), ('cost-preview', '预览库存凭证', 1),
        ('cost-generate', '生成库存草稿', 1), ('checks', '检查月末结账', 1),
        ('valuation', '材料计价及批次流转', 1), ('profit', '损益结转', 1),
        ('dispatch', '发出商品签收与实退', 1),
        ('year-profit', '年末本年利润结转', 1), ('differences', '核对业财差异', 0),
        ('issues', '查看期末异常明细', 0),
        ('close', '月结', 1), ('reopen', '反月结', 1), ('adjustment', '成本费用凭证', 1),
        ('archive', '导出期间归档', 0),
    )),
    'finance_settings': (('view', '查看会计设置', 0, 'settings/'),
                         ('auto-voucher', '设置自动制证', 2, 'settings/'),
                         ('configuration', '查看科目及制证配置', 0, 'configuration/'),
                         ('configure', '启用会计配置', 2, 'configuration/'),
                         ('preview', '预览报表取数', 1, 'configuration/'),
                         ('binding', '确认往来与计价政策', 1, 'configuration/bindings/'),
                         ('account-add', '新增会计科目', 1, 'configuration/accounts/'),
                         ('account-edit', '修改会计科目', 2, 'configuration/accounts/{id}/'),
                         ('account-delete', '删除会计科目', 3, 'configuration/accounts/{id}/'),
                         ('item-add', '新增核算项目', 1, 'configuration/items/'),
                         ('item-edit', '修改核算项目', 2, 'configuration/items/{id}/'),
                         ('item-delete', '删除核算项目', 3, 'configuration/items/{id}/')),
    'finance_permissions': (('manage', '管理财务权限', 0, 'permissions/'),),
}
MANAGE = 'finance_permissions:manage'
REFERENCE = 'finance_vouchers:reference'
VOUCHER_DETAIL = 'finance_vouchers:detail'


@lru_cache(maxsize=1)
def catalog():
    from system.actions import resource_actions
    from system.catalog import ENTITIES

    from .reports import REPORTS
    from .resources import FinanceMasterViewSet

    pages = dict(PAGES)
    rows = [
        (f'{menu}:{key}', title, method, PREFIX + path)
        for menu, actions in ROWS.items() for key, title, method, path in actions
    ]
    for key, name in [('audit', '审核'), ('unaudit', '反审核'), ('post', '过账'), ('unpost', '反过账')]:
        rows.extend([
            (f'finance_vouchers:{key}', name, 1, PREFIX + f'vouchers/{{id}}/{key}/'),
            (f'finance_vouchers:{key}-batch', f'批量{name}', 1, PREFIX + f'vouchers/batch/{key}/'),
        ])
    for order, (key, name) in enumerate(REPORTS.items(), 2):
        menu = f'finance_{key}'
        pages[menu] = (name, 'Ledger', f'/finance/reports/{key}', order)
        rows.extend([
            (f'{menu}:query', '查询', 0, PREFIX + f'reports/{key}/'),
            (f'{menu}:export', '导出', 0, PREFIX + f'reports/{key}/export/'),
        ])
    for order, (entity, model) in enumerate(
        ((key, obj) for key, obj in ENTITIES.items() if obj._meta.app_label == 'erp_finance'), 30,
    ):
        pages[entity] = (str(model._meta.verbose_name), 'system/Resource', f'/system/{entity}', order)
        rows.extend((f'{entity}:{key}', title, method, path)
                    for key, title, method, path in resource_actions(entity, FinanceMasterViewSet))
    return pages, tuple(sorted(rows, key=lambda row: '{id}' in row[3]))


def codes():
    return {row[0] for row in catalog()[1]}


def required_view(code):
    if code.startswith('finance_period_end:cost-') and code!='finance_period_end:cost-lines':
        return 'finance_period_end:cost-lines'
    if code=='finance_period_end:checks':
        return 'finance_period_end:cost-lines'
    if code == 'finance_cashbook:edit-account':
        return 'finance_cashbook:account-detail'
    if code == 'finance_cashbook:account-detail':
        return 'finance_cashbook:accounts'
    if code in {'finance_generation:invoice-add', 'finance_generation:invoice-confirm', 'finance_generation:invoice-void'}:
        return 'finance_generation:invoices'
    if code in {'finance_cashbook:targets', 'finance_cashbook:prepay'}:
        return 'finance_cashbook:entries'
    if code == 'finance_generation:preview':
        return 'finance_generation:generate'
    if code.startswith('finance_settings:') and code != 'finance_settings:view':
        return ('finance_settings:view' if code in ('finance_settings:auto-voucher', 'finance_settings:configuration')
                else 'finance_settings:configuration')
    if code == 'finance_cash-flow:confirm':
        return 'finance_cash-flow:check'
    if code in {'finance_cash-flow:check', 'finance_cash-flow:scope'}:
        return 'finance_cash-flow:query'
    if code == 'finance_bank-reconciliation:export':
        return 'finance_bank-reconciliation:adjustment'
    if code.startswith('finance_bank-reconciliation:') and code.split(':')[1] in {
        'template', 'import', 'candidates', 'match', 'unmatch', 'adjustment', 'register-journal',
    }:
        return 'finance_bank-reconciliation:query'
    if code in {'finance_vouchers:pdf-preview', 'finance_vouchers:pdf-print',
                'finance_vouchers:pdf-batch', 'finance_vouchers:attachments'}:
        return VOUCHER_DETAIL
    if code in {'finance_vouchers:attachment-file', 'finance_vouchers:attachment-source',
                'finance_vouchers:attachment-add', 'finance_vouchers:attachment-delete'}:
        return 'finance_vouchers:attachments'
    if code.startswith('finance_') and code.endswith(':export'):
        return code.removesuffix(':export') + ':query'
    if code.endswith(':export-get'):
        return code.removesuffix(':export-get') + ':list'
    return None


def action_for(request):
    path, method = request.path, METHODS.get(request.method)
    if path.startswith(PREFIX) and path.removeprefix(PREFIX).startswith(('roles/', 'members/')):
        return MANAGE
    return next((code for code, _, verb, route in catalog()[1] if verb == method and matches(route, path)), None)
