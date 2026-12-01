from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from io import BytesIO
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from openpyxl import load_workbook
from rest_framework.test import APIClient

from plugins.erp_base.models import BusinessAction

from . import posting
from .initialize import load
from .access import access_record, access_value
from .actions import MANAGE, catalog
from .permissions_api import save_access
from .models import Account, AccountBook, AccountingPeriod, AccountPeriodBalance, AuxCategory, AuxItem, Voucher, VoucherLine


ROOT = '/api/plugins/finance/'
DAY = date(2026, 1, 10)


def master():
    book = AccountBook.objects.get(code='GENERAL')
    period, _ = AccountingPeriod.objects.get_or_create(book=book, year=DAY.year, month=DAY.month)
    return book, period, book.voucherword_set.get(name='记')


def finance_access(user, *actions, read=False, cash=None):
    book = AccountBook.objects.get(code='GENERAL')
    record = access_record(book.code)
    state = access_value(record)
    code = f'test-{user.pk}'
    permissions = set(actions) | set(state['roles'].get(code, {}).get('permissions', []))
    if read:
        permissions.update(key for key, _, method, _ in catalog()[1] if method == 0 and key != MANAGE)
    state['roles'][code] = {'name': user.username, 'permissions': sorted(permissions), 'cash_account_ids': cash}
    state['members'][str(user.pk)] = {'role': code, 'is_active': True}
    save_access(book, record, state, user)


def document(period, word, debit, credit, *, amount='10.00', on=DAY, items=(), quantity=None):
    debit_line = {'account': debit.pk, 'debit': amount, 'aux_items': list(items)}
    if quantity is not None:
        debit_line['quantity'] = quantity
    return {
        'period': period.pk, 'voucher_word': word.pk, 'voucher_date': on.isoformat(),
        'summary': '测试凭证', 'attachment_count': 0,
        'lines': [debit_line, {'account': credit.pk, 'credit': amount}],
    }


class LedgerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        load()
        cls.book, cls.period, cls.word = master()
        cls.cash, cls.revenue, cls.material = [
            Account.objects.get(book=cls.book, code=code) for code in ('1001', '600101', '140302')
        ]
        cls.customer = AuxItem.objects.create(
            category=AuxCategory.objects.get(book=cls.book, code='customer'), code='T01', name='测试客户',
        )
        cls.department = AuxItem.objects.create(
            category=AuxCategory.objects.get(book=cls.book, code='department'), code='T02', name='测试部门',
        )
        cls.clerk, cls.reviewer, cls.poster, cls.unposter = [
            get_user_model().objects.create(username=name)
            for name in ('finance_clerk', 'finance_reviewer', 'finance_poster', 'finance_unposter')
        ]
        finance_access(cls.clerk, *('finance_vouchers:' + key for key in ('create', 'update', 'void', 'correction')), read=True)
        finance_access(cls.reviewer, 'finance_vouchers:audit', 'finance_vouchers:unaudit')
        finance_access(cls.poster, 'finance_vouchers:post')
        finance_access(cls.unposter, 'finance_vouchers:unpost')

    def request(self, user, method, path, data=None):
        self.client.force_authenticate(user)
        return getattr(self.client, method)(ROOT + path, data, format='json')

    client_class = APIClient

    def save(self, body):
        response = self.request(self.clerk, 'post', 'vouchers/', body)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']['id']

    def run_action(self, user, pk, action, data=None, status=200):
        response = self.request(user, 'post', f'vouchers/{pk}/{action}/', data or {})
        self.assertEqual(response.status_code, status, response.data)
        return response

    def post(self, pk):
        self.run_action(self.reviewer, pk, 'audit')
        return self.run_action(self.poster, pk, 'post').data['data']

    def report(self, name, **kwargs):
        response = self.request(self.clerk, 'get', f'reports/{name}/', {'period': self.period.pk, **kwargs})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']['rows']

    def test_unpost_reedit_repost_and_year_to_date(self):
        finance_access(self.clerk, 'finance_vouchers:audit')
        body = document(self.period, self.word, self.material, self.revenue, amount='20.15', quantity='1.123456')
        pk = self.save(body)
        self.run_action(self.clerk, pk, 'audit', status=400)
        self.run_action(self.poster, pk, 'post', status=400)
        posted = self.post(pk)
        self.assertEqual(posted['voucher_no'], 1)
        self.run_action(self.poster, pk, 'unpost', {'reason': '纠正'}, status=403)
        self.run_action(self.unposter, pk, 'unpost', status=400)
        self.run_action(self.unposter, pk, 'unpost', {'reason': '纠正'})
        self.run_action(self.unposter, pk, 'unpost', {'reason': '纠正'}, status=400)
        balance = AccountPeriodBalance.objects.get(period=self.period, account=self.material)
        self.assertEqual((balance.debit, balance.debit_quantity), (Decimal('0'), Decimal('0')))
        self.assertEqual(self.report('account-details'), [])
        self.run_action(self.reviewer, pk, 'unaudit')
        body['lines'][0]['debit'] = body['lines'][1]['credit'] = '24.55'
        response = self.request(self.clerk, 'put', f'vouchers/{pk}/', body)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.post(pk)['voucher_no'], 1)
        later, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2026, month=2)
        totals = self.report('account-balances', period=later.pk, account=self.material.pk)
        self.assertEqual((totals[0]['opening'], totals[0]['ytd_debit']), ('24.55', '24.55'))
        self.assertEqual(BusinessAction.objects.get(entity='erp_finance.Voucher', object_id=pk, action='unpost').reason, '纠正')

    def test_red_and_dependency_and_closed_period(self):
        body = document(self.period, self.word, self.cash, self.revenue, amount='18.55')
        original = self.save(body)
        self.post(original)
        correction_body = {**body, 'correction': 'red', 'lines': []}
        response = self.request(self.clerk, 'post', f'vouchers/{original}/corrections/', correction_body)
        self.assertEqual(response.status_code, 200, response.data)
        correction = response.data['data']['id']
        self.run_action(self.unposter, original, 'unpost', {'reason': '有关联'}, status=400)
        self.post(correction)
        self.assertEqual(self.report('account-balances', account=self.cash.pk)[0]['closing'], '0.00')
        AccountingPeriod.objects.filter(pk=self.period.pk).update(is_closed=True)
        self.run_action(self.unposter, correction, 'unpost', {'reason': '已关账检查'}, status=400)

    def test_period_details_partition_export_and_master_whitelist(self):
        for account, amount, day in [(self.material, '100.00', 2), (self.cash, '50.00', 10), (self.material, '25.00', 20)]:
            body = document(self.period, self.word, account, self.revenue, amount=amount, on=date(2026, 1, day),
                            items=(self.customer.pk, self.department.pk))
            self.post(self.save(body))
        first = self.report('account-details', start='2026-01-10', size=1)
        second = self.report('account-details', start='2026-01-10', current=2, size=1)
        self.assertEqual((first[0]['account_code'], first[0]['balance']), ('1001', '50.00'))
        self.assertEqual((second[0]['account_code'], second[0]['balance']), ('600101', '-150.00'))
        aux = self.report('aux-balances', account=self.material.pk)
        self.assertEqual([row['closing'] for row in aux], ['125.00', '125.00'])
        self.assertEqual(self.report('account-balances', account=self.material.pk)[0]['closing'], '125.00')
        response = self.request(self.clerk, 'get', 'reports/entries/export/', {'period': self.period.pk})
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(b''.join(response.streaming_content))).active
        amount_col = [cell.value for cell in sheet[1]].index('借方') + 1
        self.assertEqual(sheet.cell(2, amount_col).number_format, '0.00')
        self.assertEqual(self.client.get('/api/system/erp_finance_voucherline/').status_code, 404)
        self.assertEqual(self.client.get('/api/system/erp_finance_account/').status_code, 200)

    def test_invalid_draft_and_audit(self):
        body = document(self.period, self.word, self.cash, self.revenue)
        body['lines'][0]['credit'] = '-10.00'
        self.assertEqual(self.request(self.clerk, 'post', 'vouchers/', body).status_code, 400)
        body['lines'][0].pop('credit')
        body['lines'][0]['debit'] = '10.001'
        self.assertEqual(self.request(self.clerk, 'post', 'vouchers/', body).status_code, 400)
        body['lines'][0]['debit'] = '10.00'
        for lines in ([], body['lines'][:1]):
            pk = self.save({**body, 'lines': lines})
            self.run_action(self.reviewer, pk, 'audit', status=400)

    def test_later_posting_and_readonly_source(self):
        body = document(self.period, self.word, self.cash, self.revenue)
        old = self.save(body)
        self.post(old)
        later, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2026, month=2)
        future = document(later, self.word, self.cash, self.revenue, on=date(2026, 2, 1))
        self.post(self.save(future))
        self.run_action(self.unposter, old, 'unpost', {'reason': '下期已过账'}, status=400)
        draft = self.save(future)
        Voucher.objects.filter(pk=draft).update(is_readonly_source=True)
        self.assertEqual(self.request(self.clerk, 'put', f'vouchers/{draft}/', future).status_code, 400)
        self.run_action(self.clerk, draft, 'void', status=400)

    @skipUnlessDBFeature('has_select_for_update')
    def test_database_trigger_checks_header_insert_and_fixed_line_owner(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Voucher.objects.create(
                book=self.book, period=self.period, voucher_word=self.word, voucher_date=DAY,
                summary='错误的已审核插入', status=Voucher.Status.AUDITED,
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS fin_voucher_header_balance IMMEDIATE')
        body = document(self.period, self.word, self.cash, self.revenue)
        first, other = self.save(body), self.save(body)
        with self.assertRaises(IntegrityError), transaction.atomic():
            VoucherLine.objects.filter(voucher_id=first).update(voucher_id=other)


class ConcurrentUnpostTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_two_requests_only_remove_one_posting(self):
        load()
        book, period, word = master()
        clerk = get_user_model().objects.create(username='race_clerk')
        reviewer = get_user_model().objects.create(username='race_reviewer')
        debit = Account.objects.get(book=book, code='1001')
        credit = Account.objects.get(book=book, code='600101')
        body = document(period, word, debit, credit)
        voucher = posting.save_draft(book.pk, clerk, {**body, 'voucher_date': DAY,
                                       'lines': [{'account': debit.pk, 'debit': Decimal('10.00')},
                                                 {'account': credit.pk, 'credit': Decimal('10.00')}]})
        posting.transition(book.pk, voucher.pk, 'audit', reviewer)
        posting.transition(book.pk, voucher.pk, 'post', reviewer)
        gate = Barrier(2)

        def unpost():
            try:
                gate.wait(timeout=10)
                posting.transition(book.pk, voucher.pk, 'unpost', reviewer, '并发校验')
                return True
            except ValidationError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(lambda _: unpost(), range(2)))
        self.assertEqual(sorted(result), [False, True])
        balance = AccountPeriodBalance.objects.get(period=period, account=debit)
        self.assertEqual(balance.debit, Decimal('0.00'))
