from datetime import date
from decimal import Decimal
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import Workbook, load_workbook
from rest_framework.test import APIClient

from plugins.erp_base.models import BusinessAction
from system.models import Users

from .bank_reconciliation import COLUMNS, META
from .initialize import load
from .models import Account, AccountingPeriod, BankStatementLine, CashBankAccount, CashBankJournal, CashFlowAllocation, Voucher
from .tests import DAY, ROOT, finance_access, master


def bank_xlsx(code, period, opening, closing, lines, currency='CNY'):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(META)
    sheet.append([code, currency, period.starts.isoformat()[:7], opening, closing])
    sheet.append(COLUMNS)
    for row in lines:
        sheet.append(row)
    target = BytesIO()
    workbook.save(target)
    return target.getvalue()


class FinanceOutputCase(TestCase):
    client_class = APIClient

    @classmethod
    def setUpTestData(cls):
        load()
        cls.book, cls.period, cls.word = master()
        cls.bank = CashBankAccount.objects.get(book=cls.book, code='1002')
        cls.maker = Users.objects.create(username='p7b-maker', is_superuser=True)
        cls.reviewer = Users.objects.create(username='p7b-reviewer', is_superuser=True)
        cls.user = Users.objects.create(username='p7b-member')

    def call(self, method, path, payload=None, *, actor=None, status=200, form=False):
        self.client.force_authenticate(actor or self.maker)
        response = getattr(self.client, method)(ROOT + path, payload, format='multipart' if form else 'json')
        self.assertEqual(response.status_code, status, getattr(response, 'data', response))
        return response

    def account(self, code):
        return Account.objects.get(book=self.book, code=code)

    def draft(self, entries, summary='验收凭证'):
        data = {
            'period': self.period.pk, 'voucher_word': self.word.pk, 'voucher_date': DAY.isoformat(), 'summary': summary,
            'lines': [{'account': self.account(code).pk, 'summary': description, side: amount}
                      for code, side, amount, description in entries],
        }
        pk = self.call('post', 'vouchers/', data).data['data']['id']
        return pk, data

    def action(self, pk, action, reason=''):
        return self.call('post', f'vouchers/{pk}/{action}/', {'reason': reason}, actor=self.reviewer)

    def post_entries(self, *entries, summary='验收凭证'):
        pk, _ = self.draft(entries, summary)
        self.action(pk, 'audit')
        self.action(pk, 'post')
        return Voucher.objects.get(pk=pk)


class BankReconciliationTests(FinanceOutputCase):
    def upload(self, raw, period=None, *, cash=None, replace=False, actor=None, status=200):
        return self.call('post', 'bank-statements/', {
            'cash_account': (cash or self.bank).pk, 'period': (period or self.period).pk,
            'replace': str(replace).lower(), 'file': SimpleUploadedFile('银行对账.xlsx', raw),
        }, form=True, actor=actor, status=status)

    def entry(self, debit=0, credit=0, doc='', day=DAY):
        return self.call('post', 'cash-journals/', {
            'cash_account': self.bank.pk, 'entry_date': day, 'summary': doc or '测试日记账',
            'document_no': doc, 'debit': debit, 'credit': credit,
        }).data['data']['id']

    def link(self, line, journal, status=200):
        return self.call('post', f'bank-statement-lines/{line.pk}/match/', {'journal': journal}, status=status)

    def adjustment(self, day, side='enterprise'):
        return self.call('get', 'bank-adjustment/', {'cash_account': self.bank.pk, 'cutoff': day, 'side': side}).data

    def test_date_amount_waits_for_manual_confirmation_and_obeys_account_scope(self):
        journal = self.entry(debit='23.50')
        statement = self.upload(bank_xlsx(self.bank.code, self.period, 0, '23.50', [
            (DAY, '银行流水-23', '', '银行入账', '', '23.50', None),
        ])).data['data']
        line = BankStatementLine.objects.get(statement_id=statement['id'])
        path = f'bank-statement-lines/{line.pk}/candidates/'
        result = self.call('get', path).data
        self.assertEqual((result['recommended'], result['match_basis']), (journal, 'date_amount'))
        line.refresh_from_db()
        self.assertIsNone(line.journal_id)
        finance_access(self.user, 'finance_bank-reconciliation:query', 'finance_bank-reconciliation:candidates', cash=[])
        self.call('get', path, actor=self.user, status=403)
        self.link(line, journal)
        line.refresh_from_db()
        self.assertEqual(line.journal_id, journal)

    def test_date_amount_leaves_journal_duplicates_and_reference_conflicts_for_review(self):
        self.entry(debit='10.00')
        self.entry(debit='10.00')
        self.entry(debit='20.00', doc='另一张单据')
        self.entry(debit='30.00')
        self.entry(debit='31.00', doc='已有编号')
        self.entry(debit='40.00', doc='流水-40')
        self.entry(debit='40.00', doc='单号-40', day=DAY.replace(day=11))
        statement = self.upload(bank_xlsx(self.bank.code, self.period, 0, 100, [
            (DAY, '', '', '日记账侧重复', '', 10, None),
            (DAY, '流水-20', '单号-20', '号码不一致', '', 20, None),
            (DAY, '', '已有编号', '相同编号金额不一致', '', 30, None),
            (DAY, '流水-40', '单号-40', '多条编号候选', '', 40, None),
        ])).data['data']
        for line in BankStatementLine.objects.filter(statement_id=statement['id']):
            with self.subTest(summary=line.summary):
                result = self.call('get', f'bank-statement-lines/{line.pk}/candidates/').data
                self.assertIsNone(result['recommended'])
                self.assertIsNone(result['match_basis'])

    def test_balanced_example_cutoff_and_cross_month_match(self):
        common = self.entry(debit='1020.00', doc='B001')
        self.entry(debit='100.00')
        payment = self.entry(credit='40.00', doc='C031', day=self.period.ends)
        raw = bank_xlsx(self.bank.code, self.period, 0, 1000, [
            (DAY, 'B001', '', '共同入账', '银行', 1020, None),
            (DAY, 'B002', '', '银行先收入', '', 30, None),
            (DAY, 'B003', '', '银行先支出', '', None, 50),
        ])
        statement = self.upload(raw).data['data']
        self.assertEqual(self.upload(raw).data['data']['action'], 'reused')
        line = BankStatementLine.objects.get(statement_id=statement['id'], row_number=4)
        response = self.call('get', f'bank-statement-lines/{line.pk}/candidates/').data
        self.assertEqual(response['recommended'], common)
        self.assertEqual(response['match_basis'], 'reference')
        self.link(line, common)
        report = self.adjustment(self.period.ends)['adjustment']
        self.assertTrue(report['balanced'], report)
        self.assertEqual(report['rows'], [
            ['原余额', '1000.00', '1080.00'], ['加：对方未入账的收入', '100.00', '30.00'],
            ['减：对方未入账的支出', '40.00', '50.00'], ['调节后余额', '1060.00', '1060.00'],
        ])
        feb, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=self.period.year, month=2)
        AccountingPeriod.objects.filter(pk=self.period.pk).update(is_closed=True)
        statement = self.upload(bank_xlsx(self.bank.code, feb, 1000, 960, [
            (feb.starts, 'F021', 'C031', '隔月扣款', '', None, 40),
        ]), feb).data['data']
        feb_line = BankStatementLine.objects.get(statement_id=statement['id'])
        result = self.call('get', f'bank-statement-lines/{feb_line.pk}/candidates/').data
        self.assertEqual((result['recommended'], result['match_basis']), (payment, 'reference'))
        self.link(feb_line, payment)
        self.assertIn('企付银未付', {row[0] for row in self.adjustment(self.period.ends)['data']})
        self.assertNotIn('企付银未付', {row[0] for row in self.adjustment(feb.ends)['data']})
        result = self.call('get', 'bank-adjustment/export/', {'cash_account': self.bank.pk, 'cutoff': self.period.ends})
        sheet = load_workbook(BytesIO(b''.join(result.streaming_content)))['余额调节']
        adjusted_row = next(row for row in sheet if row[0].value == '调节后余额')
        self.assertEqual((adjusted_row[1].value, adjusted_row[1].number_format), (1060, '0.00'))
        self.call('post', f'bank-statement-lines/{feb_line.pk}/unmatch/', {})
        self.assertIn('企付银未付', {row[0] for row in self.adjustment(feb.ends)['data']})

    def test_duplicate_rows_zero_month_replacement_validation_and_scope(self):
        self.entry(debit='5.00')
        entries = [(DAY, '', '', '同额真实两笔', '同一对方', 5, None)] * 2
        raw = bank_xlsx(self.bank.code, self.period, 0, 10, entries)
        original = self.upload(raw).data['data']
        ids = list(BankStatementLine.objects.filter(statement_id=original['id']).values_list('pk', flat=True))
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.call('get', f'bank-statement-lines/{ids[0]}/candidates/').data['recommended'], None)
        zero = bank_xlsx(self.bank.code, self.period, 15, 15, [])
        self.upload(zero, status=409)
        self.assertEqual(self.upload(zero, replace=True).data['data']['rows'], 0)
        self.upload(bank_xlsx(self.bank.code, self.period, 10, 15, []), replace=True, status=400)
        self.upload(bank_xlsx(self.bank.code, self.period, 0, 10, entries, 'USD'), replace=True, status=400)
        self.upload(bank_xlsx(self.bank.code, self.period, 0, 10, [
            (date(self.period.year, 2, 1), '', '', '日期超出期间', '', 10, None),
        ]), replace=True, status=400)
        self.upload(bank_xlsx(self.bank.code, self.period, 0, 1, [
            (DAY, '', '', '金额超精度', '', '1.001', None),
        ]), replace=True, status=400)
        self.assertFalse(self.adjustment(date(self.period.year, 2, 28))['adjustment']['balanced'])
        finance_access(self.user, 'finance_bank-reconciliation:query', 'finance_bank-reconciliation:import',
                       'finance_bank-reconciliation:adjustment', 'finance_bank-reconciliation:export', cash=[])
        self.upload(zero, actor=self.user, status=403)
        params = {'cash_account': self.bank.pk, 'cutoff': DAY}
        self.call('get', 'bank-adjustment/export/', params, actor=self.user, status=403)

    def test_unpost_clears_imported_match_and_reimport_requires_confirmation(self):
        voucher = self.post_entries(('1002', 'debit', '15.00', ''), ('4001', 'credit', '15.00', ''))
        choices = {'cash_account': self.bank.pk, 'period': self.period.pk}
        self.call('post', 'cash-journals/import/', choices)
        original = self.upload(bank_xlsx(self.bank.code, self.period, 0, 15, [
            (DAY, '', '', '银行入账', '', 15, None),
        ])).data['data']
        line = BankStatementLine.objects.get(statement_id=original['id'])
        journal = CashBankJournal.objects.get(cash_account=self.bank, voucher_line__voucher=voucher)
        self.link(line, journal.pk)
        self.upload(bank_xlsx(self.bank.code, self.period, 0, 0, []), replace=True, status=400)
        self.action(voucher.pk, 'unpost', '银行对账反过账')
        line.refresh_from_db()
        self.assertIsNone(line.journal_id)
        self.assertTrue(line.matched_at)
        self.assertEqual(self.call('get', 'bank-statements/', choices).data['data'][0]['status'], 'review')
        self.action(voucher.pk, 'post')
        self.call('post', 'cash-journals/import/', choices)
        new = CashBankJournal.objects.get(cash_account=self.bank, voucher_line__voucher=voucher)
        self.assertNotEqual(new.pk, journal.pk)
        self.link(line, new.pk)
        self.assertEqual(self.call('get', 'bank-statements/', choices).data['data'][0]['status'], 'matched')

    def test_edited_journal_invalidates_old_match(self):
        journal = self.entry(debit='15.00', doc='J-15')
        statement = self.upload(bank_xlsx(self.bank.code, self.period, 0, 15, [
            (DAY, 'J-15', '', '银行入账', '', 15, None),
        ])).data['data']
        line = BankStatementLine.objects.get(statement_id=statement['id'])
        self.link(line, journal)
        self.call('put', f'cash-journals/{journal}/', {
            'cash_account': self.bank.pk, 'entry_date': DAY.replace(day=11), 'summary': '更正记账日期',
            'document_no': 'J-15', 'debit': '15.00',
        })
        query = {'cash_account': self.bank.pk, 'period': self.period.pk}
        self.assertEqual(self.call('get', 'bank-statements/', query).data['data'][0]['status'], 'review')
        self.link(line, journal)
        self.assertEqual(self.call('get', 'bank-statements/', query).json()['data'][0]['matched_date'], '2026-01-11')


class CashFlowTests(FinanceOutputCase):
    def report(self, **params):
        data = self.call('get', 'cash-flow/', {'period': self.period.pk, **params}).data['data']
        return {row[0]: row[2:] for row in data['rows']}, data

    def check(self, voucher):
        entries = self.call('get', 'cash-flow/check/', {'period': self.period.pk}).data['data']
        return [row for row in entries if row['voucher'] == voucher.pk]

    def allocate(self, line, pairs, *, actor=None, status=200):
        return self.call('put', f'cash-flow/lines/{line}/', {
            'allocations': [{'project': project, 'amount': amount} for project, amount in pairs],
        }, actor=actor, status=status)

    def test_direct_cash_flow_opening_red_standard_categories_and_xlsx(self):
        self.call('post', 'period-end/opening/', {'period': self.period.pk, 'voucher_word': self.word.pk, 'trial': False,
            'rows': [{'account': self.account('1002').pk, 'prior_debit': '1000.00'},
                     {'account': self.account('4001').pk, 'prior_credit': '1000.00'}],
        })
        for value in ('280.00', '20.00'):
            sale = self.post_entries(('1002', 'debit', value, ''), ('600101', 'credit', value, ''))
        red = self.call('post', f'vouchers/{sale.pk}/corrections/', {
            'period': self.period.pk, 'voucher_word': self.word.pk, 'voucher_date': DAY, 'summary': '销售红字',
            'correction': 'red', 'lines': [],
        }).data['data']['id']
        self.action(red, 'audit')
        self.action(red, 'post')
        self.post_entries(('660201', 'debit', '80.00', ''), ('1002', 'credit', '80.00', ''))
        self.post_entries(('1601', 'debit', '100.00', ''), ('1002', 'credit', '100.00', ''))
        self.post_entries(('1002', 'debit', '50.00', ''), ('2001', 'credit', '50.00', ''))
        rows, report = self.report()
        self.assertTrue(report['current_check']['balanced'], report)
        self.assertEqual([rows[key][0] for key in ('opening', 'operating_net', 'investing_net', 'financing_net', 'closing')],
                         ['1000.00', '200.00', '-100.00', '50.00', '1150.00'])
        self.assertEqual(self.check(Voucher.objects.get(pk=red))[0]['allocations'],
                         [{'project': 'sales', 'amount': '-20.00'}])
        self.assertIsNone(rows['closing'][1])
        response = self.call('get', 'cash-flow/export/', {'period': self.period.pk})
        sheet = load_workbook(BytesIO(b''.join(response.streaming_content)))['现金流量表']
        closing = next(row for row in sheet if '期末现金及现金等价物余额' in row[0].value)
        self.assertEqual((closing[1].value, closing[1].number_format), (1150, '0.00'))
        self.assertIsNone(closing[2].value)

    def test_transfer_fee_unclassified_split_repost_and_draft_rebuild(self):
        transfer = self.post_entries(('1001', 'debit', '1000.00', ''), ('660303', 'debit', '2.00', '银行手续费'),
                                     ('1002', 'credit', '1002.00', ''), summary='银行账户互转')
        rows, result = self.report()
        self.assertEqual(rows['operating_out'][0], '2.00')
        self.assertTrue(result['current_check']['balanced'])
        self.assertEqual(self.check(transfer)[1]['allocations'], [
            {'project': 'internal', 'amount': '-1000.00'}, {'project': 'operating_out', 'amount': '-2.00'},
        ])
        unknown = self.post_entries(('6711', 'debit', '3.00', '需核对用途'), ('1002', 'credit', '3.00', ''))
        line = self.check(unknown)[0]['id']
        self.assertEqual(self.report()[1]['current_check']['issues'], {'unclassified': 1})
        self.allocate(line, [('operating_out', '-2.00')], status=400)
        self.allocate(line, [('internal', '-3.00')], status=400)
        finance_access(self.user, 'finance_cash-flow:query', 'finance_cash-flow:check', 'finance_cash-flow:confirm')
        splits = [('operating_out', '-1.00'), ('purchase', '-2.00')]
        self.allocate(line, splits, actor=self.user)
        self.call('put', f'vouchers/{unknown.pk}/', {}, actor=self.user, status=403)
        self.assertTrue(self.report()[1]['current_check']['balanced'])
        self.action(unknown.pk, 'unpost', '现金流量反过账')
        self.assertEqual(self.check(unknown), [])
        self.action(unknown.pk, 'post')
        self.assertEqual(self.report()[1]['current_check']['issues'], {'stale': 1})
        self.allocate(line, splits)
        self.action(unknown.pk, 'unpost', '修改分录')
        self.action(unknown.pk, 'unaudit')
        self.call('put', f'vouchers/{unknown.pk}/', {
            'period': self.period.pk, 'voucher_word': self.word.pk, 'voucher_date': DAY, 'summary': '重做分录',
            'lines': [{'account': self.account('6711').pk, 'debit': '4.00'}, {'account': self.account('1002').pk, 'credit': '4.00'}],
        })
        self.assertFalse(CashFlowAllocation.objects.filter(line_id=line).exists())
        self.action(unknown.pk, 'audit')
        self.action(unknown.pk, 'post')
        self.assertEqual(self.report()[1]['current_check']['issues'], {'unclassified': 1})
        self.assertTrue(BusinessAction.objects.filter(action='cash_flow_confirm', object_id=line).exists())

    def test_cash_scope_and_comparison_coverage(self):
        prior, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=self.period.year - 1, month=1)
        self.post_entries(('1002', 'debit', '30.00', ''), ('4001', 'credit', '30.00', ''))
        bank_id, equivalent = self.account('1002').pk, self.account('11010102').pk
        self.assertEqual(self.report()[0]['capital'], ['30.00', '0.00'])
        self.call('put', 'cash-flow/scope/', {'include': [equivalent], 'exclude': [bank_id]})
        self.assertEqual(self.report()[0]['closing'], ['0.00', '0.00'])
        month, info = self.report(span='quarter')
        self.assertIsNone(month['capital'][1])
        self.assertIn('缺少会计期间', ' '.join(info['warnings']))
        self.assertEqual(prior.month, 1)

    def test_foreign_effect_is_pending_until_explicitly_confirmed(self):
        pk, data = self.draft((('1002', 'debit', '70.00', ''), ('660301', 'credit', '70.00', '汇兑凭证')))
        data['lines'][0].update(currency='USD', original_amount='10.00', exchange_rate='7.000000')
        self.call('put', f'vouchers/{pk}/', data)
        self.action(pk, 'audit')
        self.action(pk, 'post')
        rows, report = self.report()
        self.assertIsNone(rows['exchange'][0])
        self.assertEqual(report['current_check']['issues'], {'foreign': 1})
        self.assertEqual(report['current_check']['difference'], '70.00')
        line = self.check(Voucher.objects.get(pk=pk))[0]['id']
        self.allocate(line, [('exchange', '70.00')])
        rows, report = self.report()
        self.assertEqual(rows['exchange'][0], '70.00')
        self.assertTrue(report['current_check']['balanced'])
