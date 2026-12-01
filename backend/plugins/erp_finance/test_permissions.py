from concurrent.futures import ThreadPoolExecutor
from io import BytesIO, StringIO
from threading import Barrier
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from openpyxl import load_workbook
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIClient

from plugins.erp_base.models import BusinessAction
from system.models import MenuButton, Role, RoleMenuButtonPermission, Users

from .access import LOG_ENTITY, access_record
from .actions import MANAGE, REFERENCE
from .initialize import load
from .models import Account, AccountingPeriod, CashBankAccount
from .permissions_api import change_access
from .tests import DAY, ROOT, document, finance_access, master


class FinancePermissionsTests(TestCase):
    client_class = APIClient

    @classmethod
    def setUpTestData(cls):
        load()
        cls.book, cls.period, cls.word = master()
        cls.superuser = Users.objects.create(username='p5-super', is_superuser=True)
        cls.operator = Users.objects.create(username='p5-operator')

    def call(self, method, path, data=None, *, actor=None, status=200):
        self.client.force_authenticate(actor or self.superuser)
        response = getattr(self.client, method)(path if path.startswith('/api/') else ROOT + path, data, format='json')
        self.assertEqual(response.status_code, status, getattr(response, 'data', response))
        return response

    def create_role(self, code, permissions, cash=None):
        self.call('post', 'roles/', {
            'code': code, 'name': code, 'permissions': permissions, 'cash_account_ids': cash, 'reason': '验收授权',
        })

    def join(self, user, role, *, active=True, actor=None, status=200):
        return self.call('put', f'members/{user.pk}/', {
            'role': role, 'is_active': active, 'reason': '验收成员',
        }, actor=actor, status=status)

    def test_finance_metadata_denies_false_permission_result(self):
        with patch('plugins.erp_finance.access.FinancePermission.has_permission', return_value=False):
            self.call('get', '/api/meta/erp_finance_account/', status=403)

    def legacy_grant(self, user, code):
        role, _ = Role.objects.get_or_create(key=f'p5-old-{user.pk}', defaults={'name': user.username})
        user.role.add(role)
        RoleMenuButtonPermission.objects.create(
            role=role, menu_button=MenuButton.objects.get(value=code), data_range=3,
        )

    def test_menu_and_endpoint_follow_finance_actions_and_revocation(self):
        view = 'finance_vouchers:list'
        self.legacy_grant(self.operator, view)
        denied = self.call('get', 'vouchers/', actor=self.operator, status=403)
        self.assertEqual(denied.data['data']['reason'], 'FIN_NO_BOOK_ACCESS')
        self.create_role('reader', ['finance_settings:view', 'erp_finance_account:list', 'finance_entries:query'])
        self.join(self.operator, 'reader')
        session = self.call('get', '/api/account/', actor=self.operator).data['data']
        self.assertIn('finance_settings', [row['component_name'] for row in session['menus']])
        self.assertNotIn(view, session['buttons'])
        account_list = self.call('get', '/api/system/erp_finance_account/', actor=self.operator)
        self.assertIn('code', account_list.data['data'][0])
        self.call('get', '/api/meta/erp_finance_account/', actor=self.operator)
        self.call('get', 'settings/', actor=self.operator)
        self.call('get', 'reports/entries/', {'period': self.period.pk}, actor=self.operator)
        self.assertEqual(self.call('get', 'reports/entries/export/', {'period': self.period.pk},
                                   actor=self.operator, status=403).data['data']['reason'], 'FIN_ACTION_DENIED')
        self.call('post', 'vouchers/batch/post/', {'ids': [1]}, actor=self.operator, status=403)
        self.join(self.operator, 'reader', active=False)
        self.call('get', 'settings/', actor=self.operator, status=403)
        self.call('get', '/api/meta/erp_finance_account/', actor=self.operator, status=403)
        self.assertNotIn('finance_settings:view', self.call('get', '/api/account/', actor=self.operator).data['data']['buttons'])

    def test_independent_report_and_period_actions_have_context_options(self):
        query = 'finance_entries:query'
        close, reopen = 'finance_period_end:close', 'finance_period_end:reopen'
        data = {'period': self.period.pk}
        self.create_role('report-only', [query])
        self.join(self.operator, 'report-only')
        self.assertTrue(self.call('get', 'reports/entries/', {'options': 1}, actor=self.operator).data['data']['periods'])
        self.call('get', 'reports/entries/', data, actor=self.operator)
        self.call('get', 'reports/entries/export/', data, actor=self.operator, status=403)
        self.call('get', 'reference/', actor=self.operator, status=403)
        self.call('get', 'period-end/status/', data, actor=self.operator, status=403)
        closing_period, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2098, month=1)
        data = {'period': closing_period.pk}
        self.book.opening_date = closing_period.starts
        self.book.save(update_fields=['opening_date'])
        self.create_role('close-only', [close])
        self.join(self.operator, 'close-only')
        self.assertEqual(self.call('get', 'period-end/status/', {'options': 1}, actor=self.operator).data['data']['words'], [])
        self.assertFalse(self.call('get', 'period-end/status/', data, actor=self.operator).data['data']['is_closed'])
        self.call('post', 'period-end/close/', data, actor=self.operator)
        self.call('get', 'period-end/differences/', {**data, 'module': 'inventory'}, actor=self.operator, status=403)
        self.call('post', 'period-end/reopen/', {**data, 'reason': '权限验收'}, actor=self.operator, status=403)
        self.create_role('reopen-only', [reopen])
        self.join(self.operator, 'reopen-only')
        self.assertTrue(self.call('get', 'period-end/status/', data, actor=self.operator).data['data']['is_closed'])
        self.call('post', 'period-end/reopen/', {**data, 'reason': '权限验收'}, actor=self.operator)
        self.call('post', 'period-end/close/', data, actor=self.operator, status=403)

    def test_cash_scope_in_portal_journal_reports_mutations_and_excel(self):
        funds = {cash.code: cash for cash in CashBankAccount.objects.filter(book=self.book)}
        cash, bank = funds['1001'], funds['1002']
        self.create_role('teller', [
            REFERENCE, 'finance_settings:view', 'finance_cashbook:accounts', 'finance_cashbook:entries',
            'finance_cashbook:edit-entry', 'finance_cashbook:delete-entry', 'finance_cashbook:add-entry',
            'finance_cash-journal:query', 'finance_cash-journal:export', 'finance_cash-reconcile:query',
        ], [cash.pk])
        self.join(self.operator, 'teller')
        body = {'cash_account': cash.pk, 'entry_date': DAY.isoformat(), 'summary': '授权流水', 'debit': '100.00'}
        own = self.call('post', 'cash-journals/', body, actor=self.operator).data['data']
        other = self.call('post', 'cash-journals/', {**body, 'cash_account': bank.pk}).data['data']
        debit, credit = (Account.objects.get(book=self.book, code=code) for code in ('1001', '600101'))
        voucher = self.call('post', 'vouchers/', document(self.period, self.word, debit, credit)).data['data']
        reviewer = Users.objects.create(username='p5-cash-reviewer', is_superuser=True)
        for action in ('audit', 'post'):
            self.call('post', f'vouchers/{voucher["id"]}/{action}/', {}, actor=reviewer)
        self.call('post', 'cash-journals/import/', {'cash_account': cash.pk, 'period': self.period.pk})

        for path in ('settings/', 'reference/'):
            data = self.call('get', path, actor=self.operator).data['data']
            self.assertEqual([a['id'] for a in data['accounts']], [debit.pk])
        self.assertEqual([cash.pk], [item['id'] for item in self.call(
            'get', 'cash-accounts/', actor=self.operator).data['data']])
        entries = self.call('get', 'cash-journals/', actor=self.operator).data
        self.assertEqual(entries['total'], 2)
        self.assertTrue(all(row['cash_account'] == cash.pk and 'voucher' not in row for row in entries['data']))
        for path in ('reports/cash-journal/', 'reports/cash-reconcile/'):
            data = self.call('get', path, {'period': self.period.pk}, actor=self.operator).data['data']
            self.assertEqual({row['cash_name'] for row in data['rows']}, {cash.name})
            self.assertTrue(all('counterpart' not in row and 'voucher_id' not in row for row in data['rows']))
        stream = self.call('get', 'reports/cash-journal/export/', {'period': self.period.pk}, actor=self.operator)
        sheet = load_workbook(BytesIO(b''.join(stream.streaming_content))).active
        self.assertNotIn('对方科目', [cell.value for cell in sheet[1]])
        self.assertNotIn(bank.name, [cell.value for cell in sheet['A']])
        self.call('put', f'cash-journals/{own["id"]}/', {**body, 'cash_account': bank.pk}, actor=self.operator, status=403)
        self.call('put', f'cash-journals/{other["id"]}/', body, actor=self.operator, status=403)
        self.call('delete', f'cash-journals/{other["id"]}/', actor=self.operator, status=403)
        self.call('get', f'vouchers/{voucher["id"]}/', actor=self.operator, status=403)
        self.call('get', 'reports/balance-sheet-2019/', {'period': self.period.pk}, actor=self.operator, status=403)
        self.assertEqual(self.call('get', 'reports/cash-reconcile/', {'period': self.period.pk, 'cash_account': bank.pk},
                                   actor=self.operator, status=403).data['data']['reason'], 'FIN_SCOPE_DENIED')

    def test_superuser_and_management_audit_keep_business_checks(self):
        self.call('get', 'roles/')
        self.create_role('manager', [MANAGE])
        self.join(self.operator, 'manager')
        self.join(self.operator, 'manager', active=False, actor=self.operator, status=400)
        # ERP superuser can manage either before or after the last ordinary manager is disabled.
        self.join(self.operator, 'manager', active=False)
        self.join(self.operator, 'manager')
        self.assertEqual(BusinessAction.objects.filter(entity=LOG_ENTITY, reason='验收成员').count(), 3)
        account = self.call('get', '/api/account/').data['data']
        self.assertIn('finance_vouchers:unpost', account['buttons'])
        self.assertIn('finance_period_end:reopen', account['buttons'])
        self.assertNotIn(str(self.superuser.pk), access_record().value['members'])
        bank, capital = (Account.objects.get(book=self.book, code=code) for code in ('1002', '4001'))
        voucher = self.call('post', 'vouchers/', document(self.period, self.word, bank, capital)).data['data']
        self.call('post', f'vouchers/{voucher["id"]}/audit/', {}, status=400)
        self.call('post', f'vouchers/{voucher["id"]}/post/', {}, status=400)

    def test_legacy_migration_preserves_single_endpoint_and_manual_changes(self):
        single = 'finance_vouchers:audit'
        self.legacy_grant(self.operator, single)
        self.call('get', 'vouchers/', actor=self.operator, status=403)
        output = StringIO()
        call_command('migrate_finance_access', stdout=output)
        self.assertIn(single, output.getvalue())
        self.assertIsNone(access_record())
        args = ['--apply', '--operator', self.superuser.username, '--reason', '迁移验收']
        for _ in range(2):
            call_command('migrate_finance_access', *args, stdout=StringIO())
        state = access_record().value
        code = state['members'][str(self.operator.pk)]['role']
        self.assertEqual(state['roles'][code]['permissions'], [single])
        self.call('post', 'vouchers/batch/audit/', {'ids': [1]}, actor=self.operator, status=403)
        self.assertEqual(BusinessAction.objects.filter(entity=LOG_ENTITY, action='finance_migrate_member').count(), 1)
        self.call('put', f'roles/{code}/', {
            'name': '人工已调整', 'permissions': [], 'cash_account_ids': None, 'reason': '保留人工调整',
        })
        with self.assertRaises(CommandError):
            call_command('migrate_finance_access', *args, stdout=StringIO())
        self.assertEqual(access_record().value['roles'][code]['permissions'], [])

    def test_platform_configuration_cannot_read_or_overwrite_private_grants(self):
        self.create_role('manager', [MANAGE])
        record = access_record()
        self.call('get', f'/api/system/system_config/{record.pk}/', status=404)
        self.call('put', f'/api/system/system_config/{record.pk}/content/', {'rows': [], 'deleted': []}, status=404)
        self.call('post', '/api/system/system_config/', {'key': record.key, 'title': '伪造配置', 'value': {}}, status=400)
        self.call('post', '/api/system/system_config/', {
            'key': 'nested', 'parent': record.pk, 'title': '伪造子配置', 'value': {},
        }, status=400)
        self.assertIn('manager', access_record().value['roles'])


class ConcurrentFinanceAccessTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_two_revocations_keep_an_ordinary_manager(self):
        load()
        book, _, _ = master()
        first = Users.objects.create(username='p5-first')
        second = Users.objects.create(username='p5-second')
        finance_access(first, MANAGE)
        finance_access(second, MANAGE)
        gate = Barrier(2)

        def revoke(pair):
            actor, target = pair
            try:
                gate.wait(timeout=10)
                change_access(book.pk, actor, 'members', str(target.pk), {
                    'role': f'test-{target.pk}', 'is_active': False, 'reason': '并发撤权',
                })
                return True
            except (ValidationError, PermissionDenied):
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(revoke, [(first, second), (second, first)]))
        self.assertEqual(sorted(result), [False, True])
        self.assertEqual(sum(member['is_active'] for member in access_record().value['members'].values()), 1)
