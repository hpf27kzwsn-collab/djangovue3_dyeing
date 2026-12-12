"""Two-period acceptance scenario from section 7.2, using real posting and closing APIs."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

from django.apps import apps
from django.db import connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from rest_framework.test import APIClient

from plugins.erp_base.source_context import SourceDocumentContext
from .generation import same_snapshot
from .models import CostLot, FinanceConfiguration, VoucherLine
from .source_adapters import SOURCES
from .test_generation import FinanceFixtures
from .test_period_end import PeriodChainCase
from .test_valuation import ValuationFixtures
from .tests import ROOT
from .trade_movements import generate_for_movement


class MonthRehearsal(ValuationFixtures, PeriodChainCase):
    def test_legacy_shipment_cutover(self):
        from .models import StockSource, InventoryCostRun
        FinanceConfiguration.objects.create(book=self.book,effective_date=self.period.starts,
            values={'sales':{'confirm_on':'signed','use_dispatch':True},
                    'dimensions':{str(self.account('510103').pk):{'department':'required'},
                                  str(self.account('500101').pk):{'project':'required'}}})
        cloth,lot=self.purchase()
        detail=self.warehouse()
        self.consume(cloth,lot)
        self.produce()
        dispatch=self.post_voucher({'id':generate_for_movement(self.book.pk,detail,self.maker).pk})
        feb=self.close_period()
        self.end('cost-config',period=feb)
        self.end('cost-inputs',period=feb,sync=True)
        source=StockSource.objects.get(ledger='LegacyDispatch',ledger_pk=dispatch.pk)
        self.assertEqual(Decimal(source.facts['amount']),3600)
        self.call('period-end/dispatch/',dict(action='sign',stock_source=source.pk,version=source.version,
            period=feb.pk,quantity='120',day=feb.starts.isoformat(),reference='PART'))
        self.end('inventory',period=feb,closed=True,reason='截止')
        run=self.end('cost-trial',period=feb)
        self.end('cost-confirm',period=feb,run=run['id'],fingerprint=run['fingerprint'])
        self.assertEqual(InventoryCostRun.objects.get(pk=run['id']).lines.get(purpose='sign').amount,1440)
        preview=self.end('cost-preview',period=feb,run=run['id'])
        self.assertEqual([g['title'] for g in preview['groups']],['签收成本'])

    def balances(self, expected, period=None):
        for code, value in expected.items():
            self.assertEqual(Decimal(self.totals(code, period)), value, code)

    def test_precision_preserves_identifiers(self):
        before = {'receipt_input': {'moves': [[12, '180.00', None]]},
                  'issue_stock': {'price': '1.2000', 'receipt_number': '01'}}
        now = {'receipt_input': {'moves': [[12, '180.000000', None]]},
               'issue_stock': {'price': '1.200000', 'receipt_number': '01'}}
        self.assertTrue(same_snapshot(before, now))
        now['issue_stock']['receipt_number'] = '1'
        self.assertFalse(same_snapshot(before, now))
        now['issue_stock']['receipt_number'] = '01'
        now['receipt_input']['moves'][0][1] = '180.000001'
        self.assertFalse(same_snapshot(before, now))

    def test_negative_stock_without_policy_and_source_drift_block_close(self):
        from .period_end import pending_checks
        row = self.material_issue(self.material, 50)
        self.post_voucher(self.stock_issue(self.material, row)['voucher'])
        self.assertTrue(any('组合为负' in error for error in pending_checks(self.book, self.period)))
        row.old_qty = 49
        row.save(update_fields=['old_qty'])
        self.assertTrue(any('数量不一致' in error for error in pending_checks(self.book, self.period)))

    def test_monthly_includes_numbered_stock_and_opening(self):
        self.configure('monthly')
        self.begin([{'account': self.account('140302').pk, 'prior_debit': '1000', 'prior_debit_qty': '100',
                     'aux_items': [self.material.pk]},
                    {'account': self.account('4001').pk, 'prior_credit': '1000'}])
        line = self.receipt_source('stuff-in', 'JAN', old_stuff_id='BLUE')
        line.old_amount = 1400
        line.save()
        self.post(self.generate('stuff-in', [self.item(
            self.supplier, 'JAN', source_id=line.pk, material_item=self.material.pk, unit='kg')])[0])
        numbered = self.issue(30, 'NUMBERED')
        numbered.old_lot_no = 'R01'
        numbered.save()
        pair = {'kind': 'stuff-cost', 'issue_id': self.issue(50).pk, 'return_id': self.issue(-10, 'RET').pk}
        run = self.cost('trial', pairs=[pair])
        self.assertEqual([Decimal(run[k]) for k in ('unit_price', 'amount', 'remaining', 'balance')],
                         [12, 840, 130, 1560])
        self.freeze()
        result = self.cost('confirm', run=run['id'])
        self.post_voucher({'id': result['voucher']})
        self.balances({'140302': 1560, '500101': 840})
        self.close_period()

    def test_invoice_difference_after_exhausted_lot_goes_to_current_cost(self):
        self.configure('lot')
        source = self.receive()
        lot = self.cost('receipt', receipt=source.pk, destination='B', evidence='验收入库')['id']
        self.post(self.issue_lot(self.issue(100), lot, 100)['voucher'])
        self.freeze()
        feb = self.close_period()
        item = self.item(self.supplier, 'FEB-INV', match=source.pk, quantity='100', net='1050', tax='0')
        self.post_voucher(self.make('invoice', item, period=feb))
        self.balances({'140302': 0, '220202': -1000})
        self.balances({'140302': 0, '640102': 50, '220201': -1050, '220202': 0}, feb)
        self.end('inventory', period=feb, closed=True, reason='空批次补差验证')
        self.post_voucher(self.end('profit', period=feb))
        self.close_period(feb)

    def test_switch_to_monthly_carries_forward_only_residual_value(self):
        self.configure('lot')
        for number, value, quantity in [('A', 1000, 60), ('B', 1400, 20)]:
            line = self.receipt_source('stuff-in', number, old_stuff_id='BLUE')
            line.old_amount = value
            line.save()
            source = self.post(self.generate('stuff-in', [self.item(
                self.supplier, number, source_id=line.pk, material_item=self.material.pk, unit='kg')])[0])
            lot = self.cost('receipt', receipt=source.pk, destination='B', evidence='验收入库')['id']
            self.post(self.issue_lot(self.issue(quantity, 'ISS'+number), lot, quantity)['voucher'])
        self.balances({'140302': 1520, '500101': 880})
        self.cost('trial', status=400)
        self.freeze()
        self.period = self.close_period()
        self.source_day = self.source_day.replace(month=2)
        self.configure('monthly')
        self.assertEqual(self.cost('list')['lots'], [])
        self.issue_lot(self.issue(120, 'USE'), lot, 120, 400)
        self.freeze()
        run = self.cost('trial')
        self.assertEqual([Decimal(run[k]) for k in ('available', 'amount', 'balance')], [120, 1520, 0])
        self.post_voucher({'id': self.cost('confirm', run=run['id'])['voucher']})
        self.balances({'140302': 0, '500101': 2400})
        self.period = self.close_period()
        self.source_day = self.source_day.replace(month=3)
        self.configure('lot')
        self.assertEqual(self.cost('list')['lots'], [])
        self.issue_lot(self.issue(1, 'REUSE'), lot, 1, 400)

    def purchase(self):
        self.supplier = self.partner('supplier', 'G001')
        cloth = self.partner('material', 'CLOTH')
        cloth.source_archive = 'fabric'
        cloth.save()
        apps.get_model('erp_base.SourceDyePGray').objects.create(
            old_gray_id=cloth.code, old_name_c='本厂坯布', old_stock_unit=1)
        self.call('configuration/bindings/', {
            'action': 'policy', 'item': cloth.pk, 'method': 'lot', 'period': self.period.pk,
            'variance_account': self.account('640102').pk, 'evidence': '逐匹批次实收'})
        apps.get_model('erp_purchase.SourceDyeFabricPurMain').objects.create(
            old_sheet_series='PO', old_sheet_no='PO', old_supplier_id='G001', old_right_status=10)
        line = self.receipt_source('fabric-in', 'C-IN', old_gray_id=cloth.code,
                                   old_purchase_orders='PO', old_yarn_category='本厂采购')
        head = line.source_parent_1
        head.old_ware_house_id = 'W'
        head.save()
        line.old_amount = 10000
        line.save()
        fabric = self.post(self.generate('fabric-in', [self.item(
            self.supplier, 'C-IN', source_id=line.pk, material_item=cloth.pk, unit='kg')])[0])
        self.configure('monthly')
        self.supplier = self.partner('supplier', 'G002')
        line = self.receipt_source('stuff-in', 'D-IN', old_stuff_id='BLUE')
        line.old_amount = 2000
        line.save()
        dye = self.post(self.generate('stuff-in', [self.item(
            self.supplier, 'D-IN', source_id=line.pk, material_item=self.material.pk, unit='kg')])[0])
        self.assertEqual(dye.partner_item_id, self.supplier.pk)
        self.balances({'140301': 10000, '140302': 2000, '220202': -12000})
        item = self.item(fabric.partner_item, 'INV', match=fabric.pk, quantity='60', net='6000', tax='0')
        self.post_voucher(self.generate('invoice', [item])[0])
        self.balances({'220202': -6000, '220201': -6000})
        for receipt, remaining in ((fabric, 4000), (dye, 2000)):
            entries = VoucherLine.objects.filter(voucher__book=self.book, account__code='220202',
                                                  aux_links__item=receipt.partner_item)
            self.assertEqual(sum(x.credit-x.debit for x in entries), remaining)
        return cloth, CostLot.objects.get(receipt=fabric)

    def consume(self, cloth, lot):
        head = self.head('fabric-cost', 'C-OUT', old_sheet_kind=21, partner='W')
        detail = apps.get_model(SOURCES['fabric-cost'].detail).objects.create(
            source_parent_1=head, old_sheet_series='C-OUT', old_assigned_no='C-01', old_gray_id=cloth.code,
            old_weight_qty=80, old_job_sheet_no='JOB')
        self.stock('fabric-cost', head, old_detail_no='C-01', old_gray_id=cloth.code, old_job_sheet_no='JOB',
                   old_ware_house_id='W', old_out_weight_qty=80)
        issue = self.end('cost', material_item=cloth.pk, sources=[{
            'kind': 'fabric-cost', 'id': detail.pk, 'lots': [
                {'lot': lot.pk, 'origin': 'W', 'quantity': 80, 'evidence': '本厂采购 C-IN-1'}]}])
        self.post_voucher(issue['voucher'])
        pair = {'kind': 'stuff-cost', 'issue_id': self.issue(75).pk, 'return_id': self.issue(-5, 'RET').pk}
        run = self.cost('trial', pairs=[pair])
        self.assertEqual(Decimal(run['amount']), 1400)
        self.freeze()
        self.end('inventory', closed=False, reason='复核本期净领用')
        self.freeze()
        result = self.cost('confirm', run=run['id'])
        self.post_voucher({'id': result['voucher']})
        self.balances({'140301': 2000, '140302': 600, '500101': 9400})

    def produce(self):
        department = self.partner('department', 'WORK')
        self.post_voucher(self.call('vouchers/', {
            'period': self.period.pk, 'voucher_word': self.word.pk, 'voucher_date': self.period.ends.isoformat(),
            'summary': '直接人工及水电汽', 'lines': [
                {'account': self.account('500101').pk, 'debit': '1600', 'aux_items': [self.job.pk]},
                {'account': self.account('221101').pk, 'credit': '1600'},
                {'account': self.account('510103').pk, 'debit': '1000', 'aux_items': [department.pk]},
                {'account': self.account('2241').pk, 'credit': '1000'}]}))
        self.post_voucher(self.end('adjustment', kind='overhead', reference='水电分配', project=self.job.pk,
            department=department.pk, source_account=self.account('510103').pk,
            destination=self.account('500101').pk, amount='1000'))
        self.balances({'500101': 12000, '510103': 0})
        for no, product in enumerate(self.products, 1):
            entry = self.post_voucher(self.end('adjustment', kind='production-transfer', reference=f'FIN{no}',
                completion=product.pk, project=self.job.pk, source_account=self.account('500101').pk,
                destination=self.account('1405').pk, amount=str(product.old_net_kg*12)))
            self.assertEqual(entry.allocated_quantity, product.old_net_kg)
        self.balances({'500101': 0, '1405': 12000})

    def warehouse(self):
        self.source_day = self.source_day.replace(day=31)
        self.products = []
        for no, qty in enumerate([600, 400], 1):
            ref = f'FIN{no}'
            self.products.append(apps.get_model('erp_warehouse.SourceDyeProdIn').objects.create(
                old_sheet_kind=11, old_stock_unit=1, old_sheet_date=self.source_day, old_sheet_no=ref,
                old_sheet_series=ref, old_job_sheet_no='JOB', old_prod_id='P1', old_yarn_category='本厂采购',
                old_ware_house_id='W', old_weight_qty=qty+10, old_net_kg=qty, old_right_status=10))
            apps.get_model(SOURCES['delivery'].stock).objects.create(
                old_sheet_series=ref, old_book_no=no, old_book_kind=11, old_detail_no=ref,
                old_ware_house_id='W', old_prod_id='P1', old_in_weight_qty=qty+10, old_in_net_kg=qty)
        head = self.head('delivery', 'OUT', old_sheet_kind=22, old_ware_house_id='W')
        detail = apps.get_model(SOURCES['delivery'].detail).objects.create(
            source_parent_1=head, old_sheet_series='OUT', old_detail_no='O1', old_prod_id='P1',
            old_job_sheet_no='JOB', old_yarn_category='本厂采购', old_weight_qty=305, old_net_kg=300,
            old_in_sheet_no='FIN1')
        self.stock('delivery', head, old_detail_no='O1', old_ware_house_id='W', old_customer_id=self.customer.code,
                   old_prod_id='P1', old_out_weight_qty=305, old_out_net_kg=300)
        return detail

    def test_month_end_dispatch_then_sign_and_return(self):
        FinanceConfiguration.objects.create(book=self.book, effective_date=self.period.starts,
            values={'sales': {'confirm_on': 'signed', 'use_dispatch': True},
                    'dimensions': {str(self.account('510103').pk): {'department': 'required'},
                                   str(self.account('500101').pk): {'project': 'required'}}})
        cloth, lot = self.purchase()
        detail = self.warehouse()
        self.consume(cloth, lot)
        self.produce()
        voucher = generate_for_movement(self.book.pk, detail, self.maker)
        dispatch = self.post_voucher({'id': voucher.pk})
        self.assertIsNone(generate_for_movement(self.book.pk, detail, self.maker))
        self.balances({'1405': 8400, '1406': 3600})
        self.assertFalse(VoucherLine.objects.filter(voucher__period=self.period, account__code__in=['600102','640102']))
        feb = self.close_period()
        self.end('reopen', reason='检查反结账')
        self.assertEqual(self.close_period(), feb)
        args = {'dispatch': dispatch.pk, 'period': feb.pk, 'voucher_word': self.word.pk}
        sign = self.call('period-end/dispatch/', {**args, 'action': 'sign', 'quantity': 300,
                         'day': feb.starts, 'reference': 'SIGN', 'net': '6000', 'tax': '0'})
        self.post_voucher({'id': sign['voucher']})
        self.balances({'1406': 0, '600102': -6000, '640102': 3600}, feb)
        row = apps.get_model('erp_warehouse.SourceDyeProdIn').objects.create(
            old_sheet_date=self.source_day.replace(month=2, day=5), old_sheet_series='RT', old_sheet_no='RT',
            old_sheet_kind=19, old_ware_house_id='W', old_prod_id='P1', old_weight_qty=50,
            old_net_kg=50, old_right_status=10)
        SourceDocumentContext.objects.create(entity=row._meta.label, object_id=row.pk, entry_name='销售退回',
            effects={'product_dispatch_origin': {'purpose': 'delivery_return', 'source': {'id': detail.pk}}})
        apps.get_model(SOURCES['delivery'].stock).objects.create(
            old_sheet_series='RT', old_book_no=4, old_book_kind=19, old_ware_house_id='W',
            old_prod_id='P1', old_detail_no='RT', old_in_net_kg=50, old_in_weight_qty=50)
        signed = self.call('period-end/dispatch/', {'action': 'signed-list', 'period': feb.pk})
        refund = self.call('period-end/dispatch/', {**args, 'action': 'sold',
                           'sale': signed[0]['id'], 'return_id': row.pk})
        self.post_voucher({'id': refund['voucher']})
        self.balances({'1405': 9000, '1406': 0, '600102': -5000, '640102': 3000}, feb)
        self.end('inventory', period=feb, closed=True, reason='核对发货和退货')
        self.post_voucher(self.end('profit', period=feb))
        self.close_period(feb)
        self.balances({'4103': -2000, '640102': 0, '600102': 0}, feb)
        for period, inventory in ((self.period, 14600), (feb, 11600)):
            report = self.call('reports/balance-sheet-2019/', {'period': period.pk}, method='get')
            self.assertTrue(report['is_balanced'])
            self.assertEqual(Decimal(next(r['asset_current'] for r in report['rows'] if r['asset'] == '存货')), inventory)
        income = self.call('reports/income-statement-2019/', {'period': feb.pk}, method='get')['rows']
        self.assertEqual(income[0]['current_amount'], '5000.00')


class ConcurrentValuation(ValuationFixtures, FinanceFixtures, TransactionTestCase):
    def setUp(self):
        type(self).setUpTestData()
        super().setUp()

    @skipUnlessDBFeature('has_select_for_update')
    def test_one_winner_for_two_month_end_confirmations(self):
        self.configure('monthly')
        self.receive()
        self.issue(60)
        self.freeze()
        run = self.cost('trial')['id']
        gate = Barrier(2)

        def submit(_):
            try:
                client = APIClient()
                client.force_authenticate(user=self.maker)
                gate.wait(timeout=10)
                response = client.post(ROOT+'period-end/valuation/', {
                    'period': self.period.pk, 'material_item': self.material.pk, 'voucher_word': self.word.pk,
                    'action': 'confirm', 'run': run}, format='json')
                return response.status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(submit, range(2))), [200, 400])
        self.assertEqual(VoucherLine.objects.filter(voucher__valuation_run_id=run, credit=600).count(), 1)
