from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase
from openpyxl import load_workbook
from rest_framework.test import APIClient

from plugins.erp_base.models import BusinessAction

from .initialize import load
from .models import Account, AccountingPeriod, AuxCategory, AuxItem, CashBankAccount, CashBankJournal, Voucher
from .tests import DAY, ROOT, finance_access, master


class Phase3Reports(TestCase):
    client_class = APIClient

    @classmethod
    def setUpTestData(cls):
        load()
        cls.book, cls.period, cls.word = master()
        cls.maker = get_user_model().objects.create(username='finance_p3_maker', is_superuser=True)
        cls.reviewer = get_user_model().objects.create(username='finance_p3_reviewer', is_superuser=True)
        cls.bank = CashBankAccount.objects.get(book=cls.book, code='1002')
        cls.cash = CashBankAccount.objects.get(book=cls.book, code='1001')
        cls.customer = cls.item('customer', 'T3-A')
        cls.customer2 = cls.item('customer', 'T3-B')
        cls.supplier = cls.item('supplier', 'T3-S')
        cls.dept = cls.item('department', 'T3-D')

    @classmethod
    def item(cls, family, code):
        return AuxItem.objects.create(category=AuxCategory.objects.get(book=cls.book, code=family), code=code, name=code)

    def call(self, method, path, data=None, *, status=200, user=None):
        self.client.force_authenticate(user or self.maker)
        response = getattr(self.client, method)(ROOT + path, data, format='json')
        self.assertEqual(response.status_code, status, getattr(response, 'data', response))
        return response

    def data(self, method, path, data=None, **kwargs):
        return self.call(method, path, data, **kwargs).data['data']

    def line(self, code, **amount):
        return {'account': Account.objects.get(book=self.book, code=code).pk, **amount}

    def post(self, pk):
        for action in ('audit', 'post'):
            self.data('post', f'vouchers/{pk}/{action}/', {}, user=self.reviewer)

    def voucher(self, lines, on=DAY, period=None):
        result = self.data('post', 'vouchers/', {
            'period': (period or self.period).pk, 'voucher_word': self.word.pk,
            'voucher_date': on.isoformat(), 'summary': 'Phase 3 测试', 'lines': lines,
        })
        self.post(result['id'])
        return result['id']

    def report(self, slug, user=None, **filters):
        return self.data('get', f'reports/{slug}/', {'period': self.period.pk, **filters}, user=user)

    def diff(self, cash):
        rows = self.report('cash-reconcile', cash_account=cash.pk)['rows']
        return next(row for row in rows if row['row_type'] == '差额')

    def workbook(self, slug, **params):
        response = self.call('get', f'reports/{slug}/export/', {'period': self.period.pk, **params})
        return load_workbook(BytesIO(b''.join(response.streaming_content))).active

    def test_manual_cash_retained_and_projection_removed(self):
        manual = self.data('post', 'cash-journals/', {
            'cash_account': self.cash.pk, 'entry_date': DAY.isoformat(), 'summary': '手工收现', 'debit': '50.00',
        })
        vp = self.data('post', f'cash-journals/{manual["id"]}/generate/', {
            'voucher_word': self.word.pk, 'account': self.line('6301')['account'],
        })
        self.assertTrue(vp['is_readonly_source'])
        self.post(vp['id'])
        self.assertEqual(self.diff(self.cash)['closing'], '0.00')
        self.assertEqual(self.data('post', 'cash-journals/import/', {
            'cash_account': self.cash.pk, 'period': self.period.pk,
        })['created'], 0)
        self.data('post', f'vouchers/{vp["id"]}/unpost/', {'reason': '日记账依据仍保留'}, user=self.reviewer)
        self.assertEqual(self.diff(self.cash)['closing'], '50.00')
        self.assertEqual(self.diff(self.cash)['missing_ledger'], 1)
        self.assertTrue(CashBankJournal.objects.filter(pk=manual['id'], voucher_line__voucher_id=vp['id']).exists())
        audit = BusinessAction.objects.get(entity=Voucher._meta.label, object_id=vp['id'], action='unpost')
        self.assertIs(type(audit.after['removed_ledger_journals']), int)
        self.assertEqual(audit.after['removed_ledger_journals'], 0)

        bank = self.voucher([self.line('1002', debit='60.00'), self.line('660304', debit='-60.00')])
        self.assertEqual(self.diff(self.bank)['closing'], '-60.00')
        filters = {'cash_account': self.bank.pk, 'period': self.period.pk}
        for expected in (1, 0):
            self.assertEqual(self.data('post', 'cash-journals/import/', filters)['created'], expected)
        rows = self.report('bank-journal', cash_account=self.bank.pk)['rows']
        self.assertEqual([row['row_type'] for row in rows], ['期初余额', '流水', '当日合计', '本期合计', '本年累计'])
        self.assertEqual(rows[1]['balance'], '60.00')
        self.assertEqual(self.diff(self.bank)['closing'], '0.00')
        number = Voucher.objects.get(pk=bank).voucher_no
        unpost_path = f'vouchers/{bank}/unpost/'
        self.data('post', unpost_path, {'reason': '撤回纯总账投影'}, user=self.reviewer)
        self.call('post', unpost_path, {'reason': '重复反过账'}, status=400, user=self.reviewer)
        audit = BusinessAction.objects.get(entity=Voucher._meta.label, object_id=bank, action='unpost')
        self.assertEqual(audit.reason, '撤回纯总账投影')
        self.assertEqual(audit.after['removed_ledger_journals'], 1)
        self.assertEqual(self.diff(self.bank)['closing'], '0.00')
        self.assertFalse(CashBankJournal.objects.filter(cash_account=self.bank).exists())
        reposted = self.data('post', f'vouchers/{bank}/post/', {}, user=self.reviewer)
        self.assertEqual(reposted['voucher_no'], number)
        self.assertEqual(self.diff(self.bank)['closing'], '-60.00')

    def test_bank_subaccount_reconciliation_does_not_duplicate(self):
        subaccount = self.item('bank', 'T3-BANK')
        finance = self.data('post', 'cash-accounts/', {
            'account': self.line('1002')['account'], 'bank_item': subaccount.pk,
            'code': 'T3-BANK', 'name': '分户测试',
            'bank_account_number': '000012345678', 'bank_name': '分户测试开户行', 'bank_account_holder': '分户测试户名',
        })
        specific = CashBankAccount.objects.get(pk=finance['id'])
        self.voucher([self.line('1002', debit='25.00', aux_items=[subaccount.pk]), self.line('600101', credit='25.00')])
        self.assertEqual(self.diff(specific)['closing'], '-25.00')
        self.assertEqual(self.diff(self.bank)['closing'], '0.00')
        for cash, count in ((self.bank, 0), (specific, 1)):
            self.assertEqual(self.data('post', 'cash-journals/import/', {
                'cash_account': cash.pk, 'period': self.period.pk,
            })['created'], count)
        rows = self.report('bank-journal', cash_account=specific.pk, aux_item=subaccount.pk)['rows']
        self.assertEqual(next(row['balance'] for row in rows if row['row_type'] == '流水'), '25.00')
        self.assertEqual(self.diff(specific)['closing'], '0.00')

    def test_bank_journal_selected_interval_and_export(self):
        for day, side, amount, projects in (
            (5, 'debit', '100.00', [self.dept.pk]),
            (12, 'debit', '20.00', [self.dept.pk]),
            (14, 'credit', '10.00', [self.dept.pk]),
            (15, 'debit', '999.00', []),
            (21, 'debit', '40.00', [self.dept.pk]),
        ):
            opposite = 'credit' if side == 'debit' else 'debit'
            self.voucher([
                self.line('1002', aux_items=projects, **{side: amount}),
                self.line('4001', **{opposite: amount}),
            ], on=date(2026, 1, day))
        self.assertEqual(self.data('post', 'cash-journals/import/', {
            'cash_account': self.bank.pk, 'period': self.period.pk,
        })['created'], 5)

        entry = CashBankJournal.objects.filter(cash_account=self.bank.pk).order_by('pk').first()
        proof = self.call('get', f'cash-journals/{entry.pk}/pdf/')
        self.assertEqual(proof['Content-Type'], 'application/pdf')
        self.assertTrue(b''.join(proof.streaming_content).startswith(b'%PDF'))

        filters = {'cash_account': self.bank.pk, 'aux_item': self.dept.pk,
                   'start': '2026-01-10', 'end': '2026-01-20'}
        result = self.report('bank-journal', **filters)
        rows = result['rows']
        self.assertEqual([row['row_type'] for row in rows],
                         ['期初余额', '流水', '当日合计', '流水', '当日合计', '本期合计', '本年累计'])
        self.assertEqual(rows[0]['balance'], '100.00')
        self.assertEqual([row['balance'] for row in rows if row['row_type'] == '流水'], ['120.00', '110.00'])
        self.assertEqual([tuple(row[key] for key in ('debit', 'credit')) for row in rows if row['row_type'] == '当日合计'],
                         [('20.00', '0.00'), ('0.00', '10.00')])
        self.assertEqual(tuple(rows[-2][key] for key in ('debit', 'credit', 'balance')), ('20.00', '10.00', '110.00'))
        self.assertEqual(tuple(rows[-1][key] for key in ('debit', 'credit', 'balance')), ('120.00', '10.00', '110.00'))

        keys = [column['key'] for column in result['columns']]
        sheet = self.workbook('bank-journal', **filters)
        self.assertEqual([cell.value for cell in sheet[1]], [column['title'] for column in result['columns']])
        self.assertEqual(sheet.max_row, len(rows) + 1)
        for index, row in enumerate(rows, start=2):
            for cell, key in zip(sheet[index], keys):
                value, expected = cell.value, row.get(key)
                if key in ('debit', 'credit', 'balance') and expected is not None:
                    self.assertEqual(Decimal(str(value)), Decimal(expected))
                    self.assertEqual(cell.number_format, '0.00')
                elif key == 'entry_date':
                    self.assertEqual(value.date() if isinstance(value, datetime) else value, expected)
                else:
                    self.assertEqual(value, expected if expected != '' else None)

    def test_cash_journal_empty_interval_preserves_opening_and_year_activity(self):
        AccountingPeriod.objects.get_or_create(book=self.book, year=2025, month=12)
        account = {'cash_account': self.cash.pk}

        def entry(day, **amount):
            self.data('post', 'cash-journals/', {**account, 'entry_date': day, 'summary': '空区间验收', **amount})

        entry('2025-12-31', debit='100.00')
        entry('2026-01-05', debit='20.00')
        interval = {**account, 'start': '2026-01-10', 'end': '2026-01-20'}

        def totals(params, opening, selected, year):
            rows = self.report('cash-journal', **params)['rows']
            self.assertEqual(rows[0]['balance'], opening)
            self.assertEqual(tuple(rows[-2][key] for key in ('debit', 'credit', 'balance')), selected)
            self.assertEqual(tuple(rows[-1][key] for key in ('debit', 'credit', 'balance')), year)
            return rows

        rows = totals(interval, '120.00', ('0.00', '0.00', '120.00'), ('20.00', '0.00', '120.00'))
        self.assertEqual([row['row_type'] for row in rows], ['期初余额', '本期合计', '本年累计'])
        entry('2026-01-06', credit='120.00')
        totals(interval, '0.00', ('0.00', '0.00', '0.00'), ('20.00', '120.00', '0.00'))
        totals(account, '100.00', ('20.00', '120.00', '0.00'), ('20.00', '120.00', '0.00'))

    def test_journal_query_and_export_reject_dates_outside_selected_month(self):
        for suffix in ('', 'export/'):
            for start, end in (('2026-01-10', '2026-02-01'), ('2025-12-31', '2026-01-20')):
                self.call('get', f'reports/bank-journal/{suffix}', {
                    'period': self.period.pk, 'start': start, 'end': end,
                }, status=400)

    def test_quantity_and_multicolumn(self):
        first = self.line('140302', debit='1000.00', quantity='100', aux_items=[self.supplier.pk, self.dept.pk])
        self.voucher([first, self.line('220202', credit='1000.00', aux_items=[self.supplier.pk])], on=date(2026, 1, 2))
        self.voucher([self.line('500101', debit='530.00', aux_items=[self.dept.pk]),
                      self.line('140302', credit='530.00', quantity='50', aux_items=[self.supplier.pk, self.dept.pk])])
        detail = self.report('quantity-details', start='2026-01-10', aux_item=self.supplier.pk,
                             expand_aux=True)['rows'][0]
        self.assertEqual((float(detail['running_qty']), detail['balance'], float(detail['out_price'])), (50, '470.00', 10.6))
        total = self.report('quantity-ledger', account=first['account'], expand_aux=True)['rows'][0]
        self.assertEqual((total['closing'], float(total['closing_quantity'])), ('470.00', 50))
        subject = Account.objects.get(book=self.book, code='1403')
        columns = self.report('multi-column', account=subject.pk)['columns']
        self.assertIn(f'axis_{first["account"]}', [col['key'] for col in columns])
        expanded = self.report('multi-column', account=subject.pk, axis='aux', axis_category=self.dept.category_id)
        self.assertEqual(expanded['rows'][-1][f'axis_{self.dept.pk}'], '-530.00')
        self.assertEqual(expanded['rows'][-1]['balance'], '470.00')

    def test_statements_reclassification_comparison_checkout_exclusion_and_excel(self):
        previous, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2025, month=12)
        self.voucher([self.line('1002', debit='30.00'), self.line('600101', credit='30.00')],
                     on=date(2025, 12, 20), period=previous)
        self.voucher([
            self.line('1122', debit='100.00', aux_items=[self.customer.pk, self.dept.pk]),
            self.line('1122', debit='50.00', aux_items=[self.customer.pk]),
            self.line('600101', credit='150.00'),
        ])
        self.voucher([
            self.line('1002', debit='20.00'),
            self.line('1122', credit='20.00', aux_items=[self.customer2.pk]),
        ])
        self.voucher([self.line('1002', debit='10.00'), self.line('2204', credit='10.00')])
        self.voucher([self.line('220201', debit='40.00', aux_items=[self.supplier.pk]),
                      self.line('1002', credit='40.00')])
        self.voucher([self.line('1002', debit='60.00'), self.line('660304', debit='-60.00')])
        closing = self.data('post', 'period-end/profit/', {'period': self.period.pk, 'voucher_word': self.word.pk})
        self.assertTrue(closing['is_closing_pnl'] and closing['is_readonly_source'])
        equity_lines = Voucher.objects.get(pk=closing['id']).lines.filter(account__code='4103')
        self.assertCountEqual(equity_lines.values_list('debit', 'credit'), [
            (Decimal('-60.00'), Decimal('0.00')), (Decimal('0.00'), Decimal('150.00')),
        ])
        self.post(closing['id'])

        report = self.report('balance-sheet-2019')
        self.assertTrue(report['is_balanced'])
        self.assertEqual(report['unmapped_accounts'], [])
        assets = {row['asset']: (row['asset_current'], row['asset_prior']) for row in report['rows']}
        liabilities = {row['liability']: row['liability_current'] for row in report['rows']}
        self.assertEqual(assets['货币资金'], ('80.00', '30.00'))
        self.assertEqual(assets['应收账款'][0], '150.00')
        self.assertEqual(assets['预付款项'][0], '40.00')
        self.assertEqual(liabilities['预收款项'], '20.00')
        self.assertEqual(liabilities['合同负债'], '10.00')
        self.assertEqual(liabilities['未分配利润'], '240.00')

        profit = self.report('income-statement-2019')
        amounts = {row['item']: (row['current_amount'], row['prior_amount']) for row in profit['rows']}
        self.assertEqual(amounts['一、营业收入'], ('150.00', '30.00'))
        self.assertEqual(amounts['财务费用'], ('-60.00', '0.00'))
        self.assertEqual(amounts['四、净利润（净亏损以“-”号填列）'], ('210.00', '30.00'))

        user = get_user_model().objects.create(username='finance_p3_reader')
        self.call('get', 'reports/balance-sheet-2019/export/', {'period': self.period.pk}, status=403, user=user)
        finance_access(user, 'finance_balance-sheet-2019:query', 'finance_balance-sheet-2019:export')
        self.report('balance-sheet-2019', user=user)
        self.call('get', 'reports/balance-sheet-2019/export/', {'period': self.period.pk}, user=user)
        sheet = self.workbook('balance-sheet-2019')
        self.assertEqual((sheet['A2'].value, sheet['C2'].value, sheet['D2'].value), ('编制单位', '金额单位', '元'))
        self.assertEqual([cell.value for cell in sheet[4]][:4], ['资产', '行次', '期末余额', '上年年末余额'])
        self.assertIsNone(sheet['B6'].value)
        self.assertEqual(sheet['C6'].number_format, '0.00')
        self.assertEqual(sheet['C6'].value, 80)

    def test_contract_projects_do_not_offset_and_missing_project_exports_warning(self):
        project_a = self.item('project', 'P6-1')
        project_b = self.item('project', 'P6-2')
        previous, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2025, month=12)
        self.voucher([
            self.line('146402', debit='100.00', aux_items=[project_a.pk, self.customer.pk]),
            self.line('146401', credit='70.00', aux_items=[project_b.pk, self.customer.pk]),
            self.line('4001', credit='30.00'),
        ], on=date(2025, 12, 20), period=previous)
        self.voucher([
            self.line('146401', credit='70.00', aux_items=[project_a.pk, self.dept.pk]),
            self.line('146402', debit='5.00'),
            self.line('146402', debit='75.00', aux_items=[project_b.pk]),
            self.line('2204', credit='10.00'),
        ])
        result = self.report('balance-sheet-2019')
        assets = {row['asset']: (row['asset_current'], row['asset_prior']) for row in result['rows']}
        liabilities = {row['liability']: (row['liability_current'], row['liability_prior']) for row in result['rows']}
        self.assertEqual(assets['合同资产'], ('35.00', '100.00'))
        self.assertEqual(liabilities['合同负债'], ('10.00', '70.00'))
        self.assertIn('期末 146402 缺少项目，待核对净额 5.00', result['warnings'])
        self.assertIn(result['warnings'][0], [cell.value for cell in self.workbook('balance-sheet-2019')['B']])

    def test_income_spans_and_ordinary_red_exclude_closing_reversal(self):
        for year in (2025, 2026):
            for month in (1, 2, 3):
                period, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=year, month=month)
                if month != 2:
                    value = '10.00' if year == 2025 else '20.00'
                    self.voucher([self.line('1601', debit=value), self.line('600101', credit=value)],
                                 on=date(year, month, 10), period=period)
        march = AccountingPeriod.objects.get(book=self.book, year=2026, month=3)
        self.voucher([self.line('1601', debit='-5.00'), self.line('600101', credit='-5.00')], on=march.ends, period=march)
        self.data('post', 'vouchers/', {'period': march.pk, 'voucher_word': self.word.pk,
                                      'voucher_date': march.ends.isoformat(), 'summary': '未过账',
                                      'lines': [self.line('1601', debit='9.00'), self.line('600101', credit='9.00')]})
        closing = self.data('post', 'period-end/profit/', {'period': march.pk, 'voucher_word': self.word.pk})
        self.post(closing['id'])
        red = self.data('post', f'vouchers/{closing["id"]}/corrections/', {
            'period': march.pk, 'voucher_word': self.word.pk, 'voucher_date': march.ends.isoformat(),
            'summary': '冲销损益结转', 'correction': 'red', 'lines': [],
        })
        self.post(red['id'])
        for span, expected in [('month', ('15.00', '0.00')), ('quarter', ('35.00', '20.00')),
                               ('ytd', ('35.00', '20.00')), ('year', ('35.00', None))]:
            with self.subTest(span=span):
                result = self.report('income-statement-2019', period=march.pk, span=span)
                self.assertEqual((result['rows'][0]['current_amount'], result['rows'][0]['prior_amount']), expected)
        self.assertEqual(self.report('income-statement-2019', period=march.pk, span='quarter')['comparison_label'],
                         '2025-01-01 至 2025-03-31')

    def test_account_tree_and_combined_dimensions_keep_single_amount(self):
        self.voucher([
            self.line('1122', debit='100.00', aux_items=[self.customer.pk, self.dept.pk]),
            self.line('600101', credit='100.00'),
        ])
        self.voucher([
            self.line('1122', debit='50.00', aux_items=[self.customer.pk]),
            self.line('600101', credit='50.00', aux_items=[self.customer.pk]),
        ])
        result = self.report('account-balances', account_level=1)
        self.assertIn(('6001', '150.00'), [(row['account_code'], row['credit']) for row in result['rows']])
        combined = self.report('aux-balances', split_aux=True, aux_category=self.dept.category_id)
        self.assertEqual(len(combined['rows']), 1)
        row = combined['rows'][0]
        self.assertEqual(row['debit'], '100.00')
        self.assertIn(self.customer.name, row[f'aux_{self.customer.category_id}'])
        self.assertIn(self.dept.name, row[f'aux_{self.dept.category_id}'])
        self.assertEqual(self.report('aux-details', split_aux=True, aux_category=self.dept.category_id)['count'], 1)
        self.assertEqual(self.report('account-details', account=row['account_id'], currency=row['currency'],
                                     aux_key=row['aux_key'])['rows'][0]['debit'], '100.00')
        self.assertEqual(self.report('account-details', account=row['account_id'], aux_category=self.dept.category_id)['count'], 1)
        revenue = Account.objects.get(book=self.book, code='600101')
        self.assertEqual(self.report('account-details', account=revenue.pk, aux_key='')['count'], 1)
        totals = self.report('trial-balance')['rows'][-1]
        self.assertEqual((totals['account_name'], totals['debit'], totals['credit']), ('合计', '150.00', '150.00'))
