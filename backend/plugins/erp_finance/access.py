from dataclasses import dataclass

from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

from application.plugins import FINANCE_ACCESS_PREFIX
from system.models import Menu, MenuButton, SystemConfig

from .actions import MANAGE, REFERENCE, ROOT, ROWS, action_for, catalog, required_view


LOG_ENTITY = 'erp_finance.Access'
CASH_PAGES = {'finance_cashbook', 'finance_cash-journal', 'finance_bank-journal', 'finance_cash-reconcile',
              'finance_bank-reconciliation'}


class FinanceDenied(PermissionDenied):
    def __init__(self, message, reason='FIN_ACTION_DENIED'):
        self.message = message
        super().__init__({'reason': reason})

    def __str__(self):
        return self.message


@dataclass(frozen=True)
class Grant:
    permissions: frozenset
    cash_ids: tuple | None
    superuser: bool = False

    def allows(self, action):
        if not action:
            return False
        if self.superuser:
            return True
        prerequisite = required_view(action)
        return action in self.permissions and (not prerequisite or self.allows(prerequisite))

    def cash_only(self):
        return not self.superuser and all(
            code.partition(':')[0] in CASH_PAGES or code in {
                REFERENCE, MANAGE, 'finance_settings:view', 'finance_settings:auto-voucher',
            }
            for code in self.permissions
        )

    def check_cash(self, cash_id):
        if self.cash_ids is not None and cash_id not in self.cash_ids:
            raise FinanceDenied('当前角色没有该资金账户的权限。', 'FIN_SCOPE_DENIED')


def access_record(book_code=None):
    from .book_scope import active_code
    book_code = book_code or active_code()
    return SystemConfig.objects.filter(parent__isnull=True, key=FINANCE_ACCESS_PREFIX + book_code).first()


def grant_for(user, value):
    if not user.is_authenticated or not user.is_active:
        return None
    if user.is_superuser:
        return Grant(frozenset(), None, True)
    member = value['members'].get(str(user.pk))
    if not member or not member['is_active']:
        return None
    role = value['roles'][member['role']]
    cash_ids = role['cash_account_ids']
    return Grant(frozenset(role['permissions']), tuple(cash_ids) if cash_ids is not None else None)


def access_value(record):
    return record.value if record else {'roles': {}, 'members': {}}


def request_grant(request):
    if not hasattr(request, 'finance_grant'):
        record = None if request.user.is_superuser else access_record()
        request.finance_grant = grant_for(request.user, access_value(record))
    return request.finance_grant


def require_generation(request):
    grant = request_grant(request)
    if grant is None or not grant.allows('finance_generation:generate'):
        raise FinanceDenied('当前角色没有确认财务结算的权限。')


class FinancePermission(BasePermission):
    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False
        if getattr(view, 'book_scope', False) and request.query_params.get('book'):
            request.finance_grant = grant_for(request.user, access_value(access_record(view.book().code)))
        grant = request_grant(request)
        if grant is None:
            raise FinanceDenied('当前用户没有账套访问权限。', 'FIN_NO_BOOK_ACCESS')
        action = action_for(request)
        if action == 'finance_period_end:status' and any(
            grant.allows(f'finance_period_end:{key}') for key, *_ in ROWS['finance_period_end']
        ):
            return True
        if not grant.allows(action):
            raise FinanceDenied('当前角色没有此财务操作权限。')
        return True


def account_navigation(request, menus, buttons):
    pages, actions = catalog()
    components = {*pages, ROOT}
    finance_ids = set(Menu.objects.filter(component_name__in=components).values_list('id', flat=True))
    menus = [row for row in menus if row['id'] not in finance_ids]
    finance_buttons = set(MenuButton.objects.filter(menu_id__in=finance_ids).values_list('value', flat=True))
    buttons = [value for value in buttons if value not in finance_buttons]
    grant = request_grant(request)
    if grant is None:
        return menus, buttons
    allowed = [code for code, _, _, _ in actions if grant.allows(code)]
    leaves = {code.partition(':')[0] for code in allowed if code != REFERENCE}
    if not leaves:
        return menus, buttons
    active = list(Menu.objects.filter(component_name__in=leaves | {ROOT}, status=True).values())
    active_names = {row['component_name'] for row in active}
    return menus + active, buttons + [code for code in allowed if code.partition(':')[0] in active_names or code == REFERENCE]
