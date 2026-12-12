from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import localdate
from openpyxl import Workbook, load_workbook


from plugins.erp_base.models import BusinessAction

from .models import Account, AccountingPeriod, AccountPeriodBalance, CashBankAccount, Voucher, VoucherGenerationLog
from .phase4_api import OPENING_COLUMNS
from .source_adapters import SOURCES, issue_stock, source_rows
from .test_generation import FinanceChainCase
from .tests import ROOT, finance_access


class PeriodChainCase(FinanceChainCase):
    def account(self, code):
        return Account.objects.get(book=self.book, code=code)

    def end(self, action, *, period=None, status=200, user=None, **details):
        period = period or self.period
        payload = {'period': period.pk, **details}
        if action != 'status':
            payload['voucher_word'] = self.word.pk
        return self.call(f'period-end/{action}/', payload, method='get' if action == 'status' else 'post',
                         status=status, user=user)

    def post_voucher(self, voucher):
        for action in ('audit', 'post'):
            self.call(f'vouchers/{voucher["id"]}/{action}/', {}, user=self.reviewer)
        return VoucherGenerationLog.objects.filter(voucher_id=voucher['id']).order_by('pk').first()

    def make(self, rule, item, period=None, status=200):
        period = period or self.period
        result = self.generate(rule, [item], period=period, day=period.ends, status=status)
        return result[0] if status == 200 else None

    def material_issue(self, material, qty):
        code = 'stuff-cost'
        spec = SOURCES[code]
        head = self.head(code, 'P4-ISS', old_sheet_kind=21, old_right_status=None, partner=material)
        price, amount = Decimal('10.60'), Decimal('530.00')
        self.stock(code, head, old_detail_no='P4-ISS-01', old_ware_house_id=material.code,
                   old_stuff_id=material.code, old_out_qty=qty, old_price=price, old_out_money=amount)
        return apps.get_model(spec.detail).objects.create(
            source_parent_1=head, old_sheet_series=head.old_sheet_series, old_detail_no='P4-ISS-01',
            old_stuff_id=material.code, old_qty=qty, old_price=price, old_amount=amount,
        )

    def stock_issue(self, material, source, status=200):
        return self.end('cost', material_item=material.pk, sources=[{'kind': 'stuff-cost', 'id': source.pk}],
                        unit='kg', status=status)

    def bank(self, period=None, *, imported=False, expected=None):
        fund = CashBankAccount.objects.get(book=self.book, code='1002')
        payload = {'period': (period or self.period).pk, 'cash_account': fund.pk}
        if imported:
            self.call('cash-journals/import/', payload)
        result = self.call('reports/cash-reconcile/', payload, method='get')
        if expected is not None:
            self.assertEqual([row['closing'] for row in result['rows']], [expected, expected, '0.00'])
        return result

    def difference(self, module, code, period=None):
        result = self.call('period-end/differences/', {'module': module, 'period': (period or self.period).pk}, method='get')
        return next(row for row in result['rows'] if row['account_code'] == code)

    def close_period(self, period=None):
        later = self.end('close', period=period)
        self.assertEqual(self.end('close', period=period), later)
        return AccountingPeriod.objects.get(pk=later['id'])

    def stock_balance(self, material, period=None):
        return self.call('reports/quantity-ledger/', {
            'period': (period or self.period).pk, 'account': self.account('140302').pk, 'aux_item': material.pk,
        }, method='get')['rows'][-1]

    def begin(self, rows):
        self.assertTrue(self.end('opening', trial=True, rows=rows)['trial'])
        self.book.refresh_from_db()
        self.assertIsNone(self.book.opening_date)
        self.assertFalse(self.end('opening', trial=False, rows=rows)['trial'])


class PeriodEndTests(PeriodChainCase):
    source_day = datetime(2097, 5, 10, tzinfo=timezone.utc)

    def setUp(self):
        self.period, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2097, month=5)

    def test_light_status_skips_checks_and_close_still_rechecks(self):
        AccountingPeriod.objects.filter(book=self.book, year__lt=self.period.year).update(is_closed=True)
        with patch('plugins.erp_finance.phase4_api.reference') as full_options:
            choices = self.end('status', options=1, light=1)
            full_options.assert_not_called()
            self.assertIn(self.word.pk, [word['id'] for word in choices['words']])
            self.assertNotIn('items', choices)
        with patch('plugins.erp_finance.period_end.pending_checks', return_value=[]) as check:
            light = self.end('status', light=1)
            self.assertTrue(light['needs_check'])
            self.assertIsNone(light['issues'])
            check.assert_not_called()
            self.assertEqual(self.end('status', check=1)['issues'], [])
            cached = self.end('status', light=1)
            self.assertTrue(cached['needs_check'])
            self.assertEqual(cached['last_check']['count'], 0)
            self.assertIsNone(cached['issues'])
            self.assertEqual(check.call_count, 1)
            check.return_value = ['检查后出现未过账凭证']
            self.assertEqual(self.end('status')['issues'], check.return_value)
            self.end('close', status=400)
            self.assertEqual(check.call_count, 3)
            self.period.refresh_from_db()
            self.assertFalse(self.period.is_closed)

    def test_verified_opening_profit_only_enters_full_cumulative_range(self):
        self.end('opening', trial=False, ytd_profit_verified=True, rows=[
            {'account': self.account('1601').pk, 'ytd_debit': '50.00'},
            {'account': self.account('600101').pk, 'ytd_credit': '50.00'},
        ])
        self.post_manual([
            {'account': self.account('1601').pk, 'debit': '15.00'},
            {'account': self.account('600101').pk, 'credit': '15.00'},
        ])
        def income(span):
            return self.call('reports/income-statement-2019/', {'period': self.period.pk, 'span': span}, method='get')

        self.assertEqual(income('month')['rows'][0]['current_amount'], '15.00')
        self.assertEqual(income('ytd')['rows'][0]['current_amount'], '65.00')
        self.assertIsNone(income('quarter')['rows'][0]['current_amount'])
        BusinessAction.objects.filter(entity=AccountingPeriod._meta.label, object_id=self.period.pk, action='opening_enabled').update(after={})
        result = income('ytd')
        self.assertIsNone(result['rows'][0]['current_amount'])
        self.assertIn('缺少可核实', result['warnings'][0])

    def test_differences_on_request_use_fixed_queries_and_cutoff(self):
        with patch('plugins.erp_finance.reconciliation.differences') as compare:
            self.end('status')
            self.book.opening_date = self.period.starts
            self.book.save(update_fields=['opening_date'])
            self.close_period()
            compare.assert_not_called()
            self.end('reopen', reason='期末差异验收')
        query = {'module': 'receivable', 'period': self.period.pk}
        with CaptureQueriesContext(connection) as before:
            empty = self.call('period-end/differences/', query, method='get')
        self.assertEqual(empty['unconfirmed'], [])
        source = self.delivery('P6-DIFF-0')
        for number in range(1, 4):
            self.delivery(f'P6-DIFF-{number}')
        voucher = self.make('delivery', self.item(self.customer, 'P6-DIFF', source_id=source.pk, net='100.00', tax='13.00'))
        with CaptureQueriesContext(connection) as after:
            pending = self.call('period-end/differences/', query, method='get')
        self.assertEqual(len(before), len(after))
        self.assertEqual(pending['unconfirmed'][0]['count'], 3)
        self.assertEqual(pending['rows'][0]['difference'], '113.00')
        self.post_voucher(voucher)
        self.assertEqual(self.difference('receivable', '1122')['difference'], '0.00')
        previous = AccountingPeriod.objects.get_or_create(book=self.book, year=2097, month=4)[0]
        self.assertEqual(self.difference('receivable', '1122', previous)['ledger_amount'], '0.00')

    def test_year_profit_reopen_unpost_and_regenerate(self):
        self.period, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2097, month=12)
        self.book.opening_date = self.period.starts
        self.book.save(update_fields=['opening_date'])
        self.post_manual([
            {'account': self.account('1601').pk, 'debit': '12.34'},
            {'account': self.account('600101').pk, 'credit': '12.34'},
        ])
        self.end('year-profit', status=400)
        self.post_voucher(self.end('profit'))
        draft = self.end('year-profit')
        self.assertEqual(self.end('year-profit')['id'], draft['id'])
        self.post_voucher(draft)
        self.assertEqual(self.totals('4103'), '0.00')
        self.assertEqual(self.totals('410411'), '-12.34')
        self.assertIsNone(self.end('year-profit'))
        self.close_period()
        self.end('reopen', reason='年末验收')
        self.assertEqual(Voucher.objects.get(pk=draft['id']).status, Voucher.Status.POSTED)
        self.call(f'vouchers/{draft["id"]}/unpost/', {'reason': '年末验收'}, user=self.reviewer)
        self.assertEqual(self.end('year-profit')['id'], draft['id'])
        self.call(f'vouchers/{draft["id"]}/post/', {}, user=self.reviewer)
        self.assertEqual(self.totals('4103'), '0.00')

    def test_year_profit_loss_and_manual_transfer(self):
        self.period, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2097, month=12)
        self.assertIsNone(self.end('year-profit'))
        self.post_manual([
            {'account': self.account('4103').pk, 'debit': '17.00'},
            {'account': self.account('1601').pk, 'credit': '17.00'},
        ])
        draft = self.end('year-profit')
        self.assertEqual(Voucher.objects.get(pk=draft['id']).lines.get(account__code='410411').debit, Decimal('17.00'))
        self.post_manual([
            {'account': self.account('410411').pk, 'debit': '17.00'},
            {'account': self.account('4103').pk, 'credit': '17.00'},
        ])
        self.call(f'vouchers/{draft["id"]}/audit/', {}, user=self.reviewer)
        self.call(f'vouchers/{draft["id"]}/post/', {}, status=400, user=self.reviewer)
        self.call(f'vouchers/{draft["id"]}/unaudit/', {}, user=self.reviewer)
        self.call(f'vouchers/{draft["id"]}/void/', {})
        self.assertIsNone(self.end('year-profit'))

    def post_manual(self, lines):
        draft = self.call('vouchers/', {
            'period': self.period.pk, 'voucher_word': self.word.pk,
            'voucher_date': self.period.starts.isoformat(), 'summary': '损益结转验收', 'lines': lines,
        })
        self.post_voucher(draft)

    def test_profit_closing_preserves_red_expense_and_auxiliary(self):
        bank, expense, prior_adjustment = (self.account(code) for code in ('1002', '660304', '6901'))
        dept = self.partner('department', 'P4-INTEREST')
        self.post_manual([
            {'account': bank.pk, 'debit': '60.00'},
            {'account': expense.pk, 'debit': '-60.00', 'aux_items': [dept.pk]},
        ])
        self.post_manual([
            {'account': prior_adjustment.pk, 'debit': '5.00'},
            {'account': bank.pk, 'credit': '5.00'},
        ])

        def income():
            return self.call('reports/income-statement-2019/', {'period': self.period.pk}, method='get')['rows']

        before = income()
        self.assertEqual(next(row['current_amount'] for row in before if row['item'].startswith('四、净利润')), '60.00')
        draft = self.end('profit')
        self.assertEqual(self.end('profit')['id'], draft['id'])
        lines = Voucher.objects.get(pk=draft['id']).lines
        self.assertCountEqual(lines.values_list('account__code', 'debit', 'credit'), [
            ('660304', Decimal('0.00'), Decimal('-60.00')),
            ('4103', Decimal('-60.00'), Decimal('0.00')),
        ])
        self.assertEqual(list(lines.get(account=expense).aux_links.values_list('item_id', flat=True)), [dept.pk])
        self.post_voucher(draft)
        amount = AccountPeriodBalance.objects.get(period=self.period, account=expense, currency=self.book.currency,
                                                  aux_key=str(dept.pk))
        self.assertEqual((amount.debit, amount.credit), (Decimal('-60.00'), Decimal('-60.00')))
        self.assertEqual(self.totals('660304'), '0.00')
        self.assertEqual(self.totals('6901'), '5.00')
        self.assertEqual(income(), before)
        self.assertEqual(self.end('profit')['id'], draft['id'])
        self.assertEqual(Voucher.objects.filter(period=self.period, is_closing_pnl=True).count(), 1)

    def test_profit_closing_signed_zero_omits_equity_line(self):
        interest, expense = (self.account(code) for code in ('660304', '660302'))
        self.post_manual([
            {'account': interest.pk, 'debit': '-100.00'},
            {'account': expense.pk, 'debit': '100.00'},
        ])
        draft = self.end('profit')
        lines = Voucher.objects.get(pk=draft['id']).lines
        self.assertCountEqual(lines.values_list('account__code', 'debit', 'credit'), [
            ('660304', Decimal('0.00'), Decimal('-100.00')),
            ('660302', Decimal('0.00'), Decimal('100.00')),
        ])
        self.post_voucher(draft)
        self.assertEqual(Voucher.objects.get(pk=draft['id']).status, Voucher.Status.POSTED)
        for code in ('660302', '660304'):
            self.assertEqual(self.totals(code), '0.00')

    def test_profit_closing_foreign_currency_requires_manual_transfer(self):
        fx = {'currency': 'USD', 'original_amount': '10.00', 'exchange_rate': '7.00'}
        self.post_manual([
            {'account': self.account('1002').pk, 'debit': '70.00', **fx},
            {'account': self.account('600101').pk, 'credit': '70.00', **fx},
        ])
        self.client.force_authenticate(self.maker)
        reply = self.client.post(ROOT + 'period-end/profit/', {
            'period': self.period.pk, 'voucher_word': self.word.pk,
        }, format='json')
        self.assertEqual(reply.status_code, 400, reply.data)
        self.assertIn('请先按已核实汇率完成手工结转', reply.data['msg'])
        self.assertFalse(Voucher.objects.filter(period=self.period, is_closing_pnl=True).exists())

    def test_sample_a_opening_bank_pnl_and_reopen(self):
        # Import through the same .xlsx template/endpoint that the finance workbench uses.
        self.client.force_authenticate(self.maker)
        template = self.client.get(ROOT + 'period-end/opening-template/')
        self.assertEqual(template.status_code, 200)
        book = load_workbook(BytesIO(b''.join(template.streaming_content)), read_only=True)
        self.assertEqual(next(book.active.values), tuple(OPENING_COLUMNS.values()))
        book.close()
        upload = Workbook()
        upload.active.append(list(OPENING_COLUMNS.values()))
        upload.active.append(['1002', None, 50, None, None, None, 20])
        upload.active.append(['4001', None, None, 50, None, None, None, 20])
        buffer = BytesIO()
        upload.save(buffer)
        for trial in ('true', 'false'):
            reply = self.client.post(ROOT + 'period-end/opening/', {
                'period': self.period.pk, 'voucher_word': self.word.pk, 'trial': trial,
                'file': SimpleUploadedFile('opening.xlsx', buffer.getvalue()),
            }, format='multipart')
            self.assertEqual(reply.status_code, 200, reply.data)
            self.assertEqual(reply.data['data']['prior'], {'debit': '50.00', 'credit': '50.00'})
            self.assertEqual(reply.data['data']['ytd'], {'debit': '20.00', 'credit': '20.00'})
        self.end('opening', trial=False, rows=[{'account': self.account('1002').pk}], status=400)
        opening = self.bank(expected='70.00')
        self.assertEqual(opening['rows'][1]['opening'], '70.00')
        statement = self.call('reports/balance-sheet-2019/', {'period': self.period.pk}, method='get')
        self.assertTrue(statement['comparison_balanced'])
        self.assertEqual(next(row['asset_prior'] for row in statement['rows'] if row['asset'] == '货币资金'), '50.00')

        def flow(code, reference, **item):
            return self.post_voucher(self.make(code, self.item(self.customer, reference, **item)))

        advance = flow('bank-receipt', 'P4-A-PRE', net='300.00')
        deliveries = [
            flow('delivery', label, source_id=self.delivery(label).pk, net=net, tax=tax)
            for label, net, tax in [('P4-A-60', '600.00', '78.00'), ('P4-A-40', '400.00', '52.00')]
        ]
        flow('advance-apply', 'P4-A-APPLY', net='300.00', advance=advance.pk, match=deliveries[0].pk)
        collected = flow('bank-receipt', 'P4-A-COLLECT', net='600.00', allocations=[
            {'match': deliveries[0].pk, 'amount': '378.00'}, {'match': deliveries[1].pk, 'amount': '222.00'},
        ])
        self.assertEqual(self.totals('1122'), '230.00')
        self.assertIn('损益科目', ' '.join(self.end('status')['issues']))
        self.end('close', status=400)
        pnl = self.end('profit')
        self.assertEqual(self.end('profit')['id'], pnl['id'])
        self.assertTrue(pnl['is_closing_pnl'] and pnl['is_readonly_source'])
        self.post_voucher(pnl)
        self.assertEqual(Voucher.objects.get(pk=pnl['id']).lines.get(account__code='4103').credit, Decimal('1000.00'))
        self.assertEqual(self.end('profit')['id'], pnl['id'])
        self.end('close', status=400)
        self.bank(imported=True, expected='970.00')

        close_user = get_user_model().objects.create(username='p4_close_only')
        finance_access(close_user, 'finance_period_end:close')
        reopen_user = get_user_model().objects.create(username='p4_reopen_only')
        finance_access(reopen_user, 'finance_period_end:reopen')
        next_period = AccountingPeriod.objects.get(pk=self.end('close', user=close_user)['id'])
        collected_path = f'vouchers/{collected.voucher_id}/unpost/'
        self.call(collected_path, {'reason': '已月结'}, user=self.reviewer, status=400)
        self.end('reopen', reason='角色校验', user=close_user, status=403)
        self.end('reopen', reason='样单 A 核对', user=reopen_user)
        self.assertEqual(Voucher.objects.get(pk=pnl['id']).status, 'posted')
        self.assertEqual(Voucher.objects.get(pk=collected.voucher_id).status, 'posted')
        self.call(f'vouchers/{collected.voucher_id}/unpost/', {'reason': '权限校验'}, user=reopen_user, status=403)
        self.call(f'vouchers/{collected.voucher_id}/unpost/', {'reason': '样单 A 独立反过账'}, user=self.reviewer)
        self.bank(expected='370.00')
        preliminary = self.bank(next_period, expected='370.00')
        self.assertTrue(preliminary['provisional_opening'])
        self.assertEqual(preliminary['rows'][1]['opening'], '370.00')
        self.call('reports/account-balances/export/', {'period': next_period.pk}, method='get', status=400)
        self.call(f'vouchers/{collected.voucher_id}/post/', {}, user=self.reviewer)
        self.bank(imported=True, expected='970.00')
        self.assertEqual(self.close_period().pk, next_period.pk)
        rolled = self.bank(next_period, expected='970.00')
        self.assertFalse(rolled['provisional_opening'])
        self.assertEqual(rolled['rows'][1]['opening'], '970.00')

        loss = self.head('allowance', 'P4-A-LOSS')
        type(loss).objects.filter(pk=loss.pk).update(old_sheet_date=datetime(2097, 6, 10, tzinfo=timezone.utc))
        self.post_voucher(self.make('allowance', self.item(self.customer, 'P4-A-LOSS', source_id=loss.pk,
                                                          match=deliveries[1].pk, net='100.00', tax='13.00'), next_period))
        self.assertEqual(self.totals('1122', next_period), '117.00')
        self.assertEqual(self.difference('receivable', '1122', next_period)['difference'], '0.00')
        jan = self.call('reports/income-statement-2019/', {'period': self.period.pk}, method='get')['rows']
        feb = self.call('reports/income-statement-2019/', {'period': next_period.pk}, method='get')['rows']
        self.assertEqual((jan[0]['current_amount'], feb[0]['current_amount']), ('1000.00', '-100.00'))
        self.assertEqual(next(row['current_amount'] for row in feb if row['item'].startswith('四、净利润')), '-100.00')
        statement = self.call('reports/balance-sheet-2019/', {'period': next_period.pk}, method='get')
        self.assertTrue(statement['is_balanced'])
        self.assertEqual(next(row['asset_current'] for row in statement['rows'] if row['asset'] == '应收账款'), '117.00')
        self.end('reopen', reason='已发生下期依赖', status=400)
        june_profit = self.end('profit', period=next_period)
        self.post_voucher(june_profit)
        self.assertEqual(Voucher.objects.get(pk=june_profit['id']).lines.get(account__code='4103').credit, Decimal('-100.00'))
        self.close_period(next_period)

    def test_sample_b_partial_invoice_carries_estimate_until_next_invoice(self):
        self.begin([{'account': self.account('1002').pk, 'prior_debit': '50.00'},
                    {'account': self.account('4001').pk, 'prior_credit': '50.00'}])
        material = self.partner('material', 'P4DYE')
        apps.get_model('erp_base.SourceDyePStuff').objects.create(
            old_stuff_id=material.code, old_name='测试染化料', old_stock_unit='K',
        )
        receipt = self.receipt_source('stuff-in', 'P4-B-IN', old_stuff_id=material.code)
        original = self.post_voucher(self.make('stuff-in', self.item(
            self.supplier, 'P4-B-IN', source_id=receipt.pk, material_item=material.pk, unit='kg',
        )))
        variance = self.account('140302')
        first_invoice = self.item(self.supplier, 'P4-B-INVOICE-60', match=original.pk, quantity='60', net='660.00',
                                  tax='85.80', variance_account=variance.pk)
        self.post_voucher(self.make('invoice', first_invoice))
        issue = self.material_issue(material, Decimal('50'))
        self.end('close', status=400)
        issued = self.stock_issue(material, issue)
        self.assertEqual(issued['issue_amount'], '530.00')
        self.stock_issue(material, issue, status=400)
        self.post_voucher(issued['voucher'])
        self.assertEqual(Voucher.objects.get(pk=issued['voucher']['id']).lines.get(
            account__code='140302').unit_price, Decimal('10.60'))
        stock = self.stock_balance(material)
        self.assertEqual((Decimal(stock['closing_quantity']), stock['closing']), (Decimal('50'), '530.00'))
        self.bank(expected='50.00')
        next_period = self.close_period()
        self.assertEqual(self.totals('140302', next_period), '530.00')
        self.assertEqual(self.totals('220202', next_period), '-400.00')

        self.assertFalse(VoucherGenerationLog.objects.filter(
            voucher__book=self.book, rule__code__in=['estimate-red', 'estimate-renew']).exists())
        final_invoice = {**first_invoice, 'reference': 'P4-B-INVOICE-40', 'quantity': '40', 'net': '440.00', 'tax': '57.20'}
        self.assertEqual(self.totals('220202', next_period), '-400.00')
        last = self.post_voucher(self.make('invoice', final_invoice, next_period))
        self.assertEqual(self.totals('220201', next_period), '-1243.00')
        self.assertEqual(self.totals('220202', next_period), '0.00')
        self.assertEqual(self.totals('140302', next_period), '570.00')
        self.assertEqual(self.difference('inventory', '140302', next_period)['difference'], '0.00')
        self.assertEqual(self.difference('payable', '220201', next_period)['ledger_amount'], '1243.00')
        self.assertEqual(self.difference('payable', '220201', next_period)['difference'], '0.00')
        self.assertEqual(self.difference('payable', '220202', next_period)['difference'], '0.00')
        self.assertTrue(self.call('reports/balance-sheet-2019/', {'period': next_period.pk}, method='get')['is_balanced'])
        self.assertEqual(Decimal(self.stock_balance(material, next_period)['closing_quantity']), Decimal('50'))
        self.assertEqual(last.matched_id, original.pk)
        third_period = self.close_period(next_period)
        self.end('reopen', period=next_period, reason='样单 B 撤回余票')
        self.assertEqual(Voucher.objects.get(pk=last.voucher_id).status, 'posted')
        self.call(f'vouchers/{last.voucher_id}/unpost/', {'reason': '独立反过账'}, user=self.reviewer)
        self.assertEqual(self.totals('140302', third_period), '530.00')
        self.assertEqual(self.difference('inventory', '140302', next_period)['difference'], '40.00')
        self.call(f'vouchers/{last.voucher_id}/post/', {}, user=self.reviewer)
        self.assertEqual(self.close_period(next_period).pk, third_period.pk)
        self.assertEqual(self.totals('140302', third_period), '570.00')
        self.assertEqual(Decimal(self.stock_balance(material, third_period)['closing_quantity']), Decimal('50'))
        self.bank(third_period, expected='50.00')



    def test_payroll_allocation_and_production_transfer(self):
        self.begin([{'account': self.account('1002').pk, 'prior_debit': '50.00'},
                    {'account': self.account('4001').pk, 'prior_credit': '50.00'}])
        department = self.partner('department', 'P4DPT')
        source = apps.get_model('erp_production.SourceDyeHSalaryWorkQty').objects.create(
            old_id='P4-WORK-QTY', old_calc_month='209705', old_amount=Decimal('23.60'),
        )
        common = {'kind': 'payroll', 'salary_kind': 'work-qty', 'source_id': source.pk, 'department': department.pk}
        self.post_voucher(self.end('adjustment', reference='计件工资', **common))
        self.end('adjustment', reference='同一工资明细', status=400, **common)
        voucher = self.call('vouchers/', {
            'period': self.period.pk, 'voucher_word': self.word.pk, 'voucher_date': self.period.ends.isoformat(),
            'summary': '核实水电汽', 'lines': [
                {'account': self.account('510103').pk, 'debit': '76.40', 'aux_items': [department.pk]},
                {'account': self.account('2241').pk, 'credit': '76.40'},
            ],
        })
        self.post_voucher(voucher)
        self.post_voucher(self.end('adjustment', kind='overhead', reference='确认制造费用分配',
                                   department=department.pk, source_account=self.account('510103').pk,
                                   destination=self.account('500101').pk, amount='76.40'))
        transfer = dict(kind='production-transfer', department=department.pk,
                        source_account=self.account('500101').pk, destination=self.account('1405').pk)
        self.end('adjustment', reference='超过核实成本', amount='100.01', status=400, **transfer)
        self.post_voucher(self.end('adjustment', reference='已完工生产成本', amount='100.00', **transfer))
        self.assertEqual(self.totals('500101'), '0.00')
        self.assertEqual(self.totals('510103'), '0.00')
        self.assertEqual(self.totals('1405'), '100.00')
        self.close_period()


class ExistingOrderAcceptance(PeriodChainCase):
    def isolated_order(self):
        """December subset of K#251217013 from the trial copy. No customer details."""
        warehouse = '13'
        apps.get_model('erp_base.SourceDyePStuff').objects.create(
            old_stuff_id='W037', old_name='验收材料', old_stock_unit='K')
        for job, day, entries in (
            ('251218A0101', 20, ['447080-05', '447092-05', '447098-03']),
            ('251218A0201', 20, ['447294-06', '447297-05', '447298-05', '447299-03']),
            ('251218A0202', 22, ['447964-05', '447976-05', '447981-05', '447990-03']),
            ('251218A0102', 23, ['448427-06', '448431-04', '448434-03']),
        ):
            self.source_day = datetime(2025, 12, day, tzinfo=timezone.utc)
            for seq, suffix in enumerate(entries, 1):
                detail = 'SO250' + suffix
                number = detail.split('-')[0]
                head = self.head('stuff-cost', number, partner=warehouse, old_sheet_kind=21, old_job_sheet_no=job)
                fields = dict(old_detail_no=detail, old_stuff_id='W037', old_price=Decimal('13.50'),
                              old_in_detail_no='1' if seq == len(entries) else '2')
                self.stock('stuff-cost', head, **fields, old_ware_house_id='13',
                           old_out_qty=Decimal('4.5'), old_out_money=Decimal('60.75'))
                apps.get_model(SOURCES['stuff-cost'].detail).objects.create(
                    source_parent_1=head, old_sheet_series=number, old_qty=Decimal('4.5'),
                    old_amount=Decimal('60.75'), **fields)
        head = self.head('delivery', 'PO251223001', partner='ACCEPT',
                         old_sheet_kind=22, old_ware_house_id='0802')
        self.stock('delivery', head, old_detail_no='PO251223001-16', old_prod_id='00552',
                   old_customer_id='ACCEPT', old_ware_house_id='0802',
                   old_out_weight_qty=Decimal('26.80'), old_out_net_kg=Decimal('21.30'))
        apps.get_model(SOURCES['delivery'].detail).objects.create(
            source_parent_1=head, old_sheet_series='PO251223001', old_detail_no='PO251223001-16',
            old_prod_id='00552', old_net_kg=Decimal('21.30'), old_weight_qty=Decimal('26.80'),
            old_in_sheet_no='251223002', old_yarn_category='本厂采购', old_job_sheet_no='251218A0201')
        return (source_rows('delivery', None).get(old_detail_no='PO251223001-16'),
                ['251218A0101', '251218A0201', '251218A0202', '251218A0102'])

    def test_k_251217013(self):
        isolated = connection.settings_dict['NAME'] != 'erp_chain100_ordered_20261120'
        if isolated:
            delivery, jobs = self.isolated_order()
        else:
            order = apps.get_model('erp_sales.SourceDyeOrderMain').objects.get(old_sheet_no='K#251217013')
            jobs = apps.get_model('erp_production.SourceDyeJobSheet').objects.filter(
                old_order_sheet_no=order.old_sheet_no,
            ).values_list('old_sheet_no', flat=True)
            delivery = source_rows('delivery', None).get(pk=2802, old_job_sheet_no__in=jobs)
        candidates = list(source_rows('stuff-cost', None).filter(
            source_parent_1__old_job_sheet_no__in=jobs, old_stuff_id='W037',
        ).order_by('pk'))
        stock = issue_stock('stuff-cost', candidates)
        usable = [row for row in candidates if not stock[row.pk]['reason'] and row.fin_day]
        self.assertTrue(usable, '验收库缺少该订单可核实的 W037 库存流水')
        day = localdate(usable[0].fin_day)
        self.period, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=day.year, month=day.month)
        issues = [row for row in usable if self.period.starts <= localdate(row.fin_day) <= self.period.ends]
        actual_qty = sum(Decimal(stock[row.pk]['quantity']) for row in issues)
        expected = sum(Decimal(stock[row.pk]['amount']) for row in issues)
        if isolated:
            self.assertEqual((len(issues), actual_qty, expected), (14, 63, Decimal('850.50')))
        material = self.partner('material', 'W037')
        projects = [self.partner('project', code) for code in sorted({row.fin_project for row in issues if row.fin_project})]
        customer = self.partner('customer', delivery.fin_partner)
        balance = (expected + actual_qty * 100).quantize(Decimal('0.01'))
        self.begin([
            {'account': self.account('140302').pk, 'aux_items': [material.pk],
             'prior_debit': str(balance), 'prior_debit_qty': str(actual_qty * 2)},
            {'account': self.account('4001').pk, 'prior_credit': str(balance)},
        ])
        # 领用采用原出库流水。财务期初、开票和实收为验收数。
        payload = {'material_item': material.pk, 'unit': 'kg',
                   'sources': [{'kind': 'stuff-cost', 'id': row.pk} for row in issues]}
        cost = self.end('cost', **payload)
        self.assertEqual((Decimal(cost['issue_quantity']), Decimal(cost['issue_amount'])), (actual_qty, expected))
        self.post_voucher(cost['voucher'])
        for project in projects:
            self.assertTrue(Voucher.objects.get(pk=cost['voucher']['id']).lines.filter(
                account__code='500101', aux_links__item=project,
            ).exists())
        income = self.post_voucher(self.make('delivery', self.item(customer, 'P4-K-DELIVERY', source_id=delivery.pk,
                                                                 net='100.00', tax='13.00')))
        collected = self.post_voucher(self.make('bank-receipt', self.item(
            customer, 'P4-K-RECEIPT', net='113.00', allocations=[{'match': income.pk, 'amount': '113.00'}],
        )))
        self.assertEqual(self.totals('1122'), '0.00')
        self.bank(imported=True, expected='113.00')
        inventory = self.difference('inventory', '140302')
        self.assertEqual((Decimal(inventory['business_amount']), Decimal(inventory['ledger_amount']), inventory['difference']),
                         (-expected, -expected, '0.00'))
        self.assertEqual(self.difference('receivable', '1122')['difference'], '0.00')
        pnl = self.end('profit')
        self.post_voucher(pnl)
        next_period = self.close_period()
        self.assertEqual(Decimal(self.totals('140302', next_period)), balance - expected)
        self.assertEqual(Decimal(self.stock_balance(material, next_period)['closing_quantity']), actual_qty)
        self.assertEqual(self.bank(next_period, expected='113.00')['rows'][1]['opening'], '113.00')

        self.end('reopen', reason='K#251217013 独立反过账验收')
        self.assertEqual(Voucher.objects.get(pk=cost['voucher']['id']).status, 'posted')
        self.assertEqual(Voucher.objects.get(pk=collected.voucher_id).status, 'posted')
        self.call(f"vouchers/{cost['voucher']['id']}/unpost/", {'reason': '重核材料领用成本'}, user=self.reviewer)
        self.assertEqual(Decimal(self.totals('140302', next_period)), balance)
        self.assertEqual(Decimal(self.difference('inventory', '140302')['difference']), -expected)
        self.call(f"vouchers/{cost['voucher']['id']}/post/", {}, user=self.reviewer)
        self.bank(expected='113.00')
        self.assertEqual(self.close_period().pk, next_period.pk)
        self.assertEqual(Decimal(self.totals('140302', next_period)), balance - expected)
        print(f"K#251217013: {len(issues)} W037 issues, {actual_qty:f} kg, cost {expected:.2f}, cash 113.00")
