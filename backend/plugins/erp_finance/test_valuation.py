from datetime import date
from decimal import Decimal as D

from django.apps import apps
from django.core.exceptions import ValidationError
from django.test import override_settings

from . import automatic, valuation
from .models import (Account, AccountBook, CostLot, FinanceConfiguration,
                     ValuationRun, VoucherGenerationLog)
from .source_adapters import SOURCES
from .test_generation import FinanceChainCase


class ValuationFixtures:
    def setUp(self):
        self.material = self.partner('material', 'BLUE')
        self.material.source_archive = 'stuff'
        self.material.save()
        self.job = self.partner('project', 'JOB')
        apps.get_model('erp_base.SourceDyePStuff').objects.create(
            old_stuff_id='BLUE', old_name='蓝', old_stock_unit='K')
        self.day = date(2026, 1, 10)

    def configure(self, method):
        return self.call('configuration/bindings/', {
            'action': 'policy', 'item': self.material.pk, 'method': method, 'period': self.period.pk,
            'variance_account': Account.objects.get(book=self.book, code='640102').pk,
            'evidence': '财务批准'})

    def cost(self, action, status=200, **data):
        return self.call('period-end/valuation/', {
            'period': self.period.pk, 'material_item': self.material.pk, 'voucher_word': self.word.pk,
            'action': action, **data}, status=status)

    def receive(self):
        line = self.receipt_source('stuff-in', 'BL-IN', old_stuff_id='BLUE')
        row = self.post(self.generate('stuff-in', [self.item(
            self.supplier, 'BL-IN', source_id=line.pk, material_item=self.material.pk, unit='kg')])[0])
        self.assertEqual(row.partner_item_id, self.supplier.pk)
        return row

    def issue(self, quantity, number='BL-ISS'):
        head = self.head('stuff-cost', number, old_sheet_kind=21, partner=self.material, old_job_sheet_no='JOB')
        self.stock('stuff-cost', head, old_detail_no=number, old_ware_house_id='BLUE', old_stuff_id='BLUE',
                   old_out_qty=quantity, old_out_money=0)
        return apps.get_model(SOURCES['stuff-cost'].detail).objects.create(
            source_parent_1=head, old_sheet_series=number, old_detail_no=number, old_stuff_id='BLUE',
            old_qty=quantity, old_amount=0)

    def issue_lot(self, line, lot, qty, status=200):
        return self.call('period-end/cost/', {
            'period': self.period.pk, 'material_item': self.material.pk, 'voucher_word': self.word.pk,
            'sources': [{'kind': 'stuff-cost', 'id': line.pk, 'lots': [
                {'lot': lot, 'origin': 'B', 'quantity': qty, 'evidence': '出库明细'}]}]}, status=status)

    def freeze(self):
        self.call('period-end/inventory/', {'period': self.period.pk, 'closed': True, 'reason': '核对库存'})


class ValuationTests(ValuationFixtures, FinanceChainCase):
    def test_rollout_is_read_only_and_scoped(self):
        from django.core.management import call_command, CommandError
        from django.db import connection
        from io import StringIO
        import json
        output = StringIO()
        call_command('finance_rollout', month='2026-01', stdout=output)
        result = json.loads(output.getvalue())
        self.assertFalse(result['已执行初始化'])
        self.assertEqual(result['账套'], self.book.code)
        self.assertEqual(result['缺少或不可用末级科目'], [])
        with self.assertRaises(CommandError):
            call_command('finance_rollout', month='2026-01', install=True, database_name='WRONG', book=self.book.code)
        call_command('finance_rollout', month='2026-01', install=True, book=self.book.code,
                     database_name=str(connection.settings_dict['NAME']), stdout=StringIO())
        self.assertFalse(VoucherGenerationLog.objects.filter(voucher__book=self.book).exists())

    def test_automatic_origin_from_posted_receipt(self):
        self.configure('lot')
        line = self.receipt_source('stuff-in', 'REC01', old_stuff_id='BLUE')
        head = line.source_parent_1
        head.old_ware_house_id = 'BLUE'
        head.save(update_fields=['old_ware_house_id'])
        row = self.post(self.generate('stuff-in', [self.item(
            self.supplier, 'REC01', source_id=line.pk, material_item=self.material.pk, unit='kg')])[0])
        lot = CostLot.objects.get(receipt=row)
        self.assertEqual(lot.location, 'BLUE')
        self.assertEqual(valuation.position(lot), (100, 1000))
        issue = self.issue(10)
        issue.old_in_detail_no = line.old_detail_no
        issue.save(update_fields=['old_in_detail_no'])
        self.book.auto_voucher = True
        self.book.save(update_fields=['auto_voucher'])
        for _ in range(2):
            automatic.generate_for_head(self.book.pk, 'stuff-cost', issue.source_parent_1_id, self.maker)
        self.assertEqual(valuation.position(lot), (90, 900))
        self.assertEqual(lot.moves.count(), 1)

    def test_gross_advance_tax_released_once(self):
        from .generation import open_amount
        from .reconciliation import differences
        FinanceConfiguration.objects.create(book=self.book, effective_date=self.period.starts,
            values={'sales': {'split_advance': True, 'tax_rate': '0.13'}})
        advance = self.post(self.generate('bank-receipt', [self.item(self.customer, 'ADV', net='113.00')])[0])
        self.assertEqual(advance.voucher.lines.get(account__code='2204').credit, 100)
        self.assertEqual(advance.voucher.lines.get(account__code='222106').credit, 13)
        self.assertEqual(open_amount(advance), 113)
        row = self.delivery('SAL01')
        sale = self.post(self.generate('delivery', [self.item(
            self.customer, 'SAL01', source_id=row.pk, net='100.00', tax='13.00')])[0])
        for i, amount in enumerate(['37.67', '75.33']):
            voucher = self.generate('advance-apply', [self.item(
                self.customer, f'APPLY{i}', net=amount, advance=advance.pk, match=sale.pk)])[0]
            for action in ('audit', 'post'):
                self.call(f"vouchers/{voucher['id']}/{action}/", {}, user=self.reviewer)
            report = differences(self.book, self.period, 'receivable')
            self.assertTrue(all(D(r['difference']) == 0 for r in report['rows']))
        self.assertEqual(open_amount(advance), 0)

    def test_lot_transfer_issue_and_reservation(self):
        self.configure('lot')
        receipt = self.receive()
        pk = self.cost('receipt', receipt=receipt.pk, destination='A', evidence='实收')['id']
        move = dict(lot=pk, origin='A', destination='B', reference='MOVE1', day=self.day,
                    quantity=100, evidence='仓库调拨')
        self.assertEqual(self.cost('move', **move), self.cost('move', **move))
        lot = CostLot.objects.get(pk=pk)
        self.assertEqual(valuation.position(lot, 'A'), (0, 0))
        row = self.issue(40)
        self.issue_lot(row, pk, 41, 400)
        voucher = self.issue_lot(row, pk, 40)['voucher']
        self.assertEqual(valuation.position(lot, 'B'), (60, 600))
        self.cost('reverse', status=400, **move)
        self.post(voucher)
        self.assertEqual(valuation.position(lot), (60, 600))

    def test_partial_lot_return_respects_original_positions(self):
        self.configure('lot')
        receipt = self.receive()
        lot = self.cost('receipt', receipt=receipt.pk, destination='A', evidence='实收')['id']
        self.cost('move', lot=lot, origin='A', destination='B', reference='M01', day=self.day,
                  quantity=50, evidence='拆批')
        issue = self.issue(50)
        take = {'lot': lot, 'origin': 'A', 'quantity': 20, 'evidence': '领料'}
        params = {'period': self.period.pk, 'voucher_word': self.word.pk}
        voucher = self.call('period-end/cost/', {**params, 'material_item': self.material.pk, 'sources': [
            {'kind': 'stuff-cost', 'id': issue.pk, 'lots': [take, {**take, 'origin': 'B', 'quantity': 30}]}]})
        original = self.post(voucher['voucher'])
        returned = self.issue(-10, 'BACK')
        payload = {**params, 'kind': 'stuff-return', 'source': returned.pk, 'issue': original.pk}
        self.call('period-end/issue-return/', payload, status=400)
        self.call('period-end/issue-return/', {**payload, 'lots': [{**take, 'quantity': 10}]})
        batch = CostLot.objects.get(pk=lot)
        self.assertEqual(valuation.position(batch, 'A'), (40, 400))
        self.assertEqual(valuation.position(batch, 'B'), (20, 200))

    def test_lot_balance_closure_and_drift(self):
        from .cost_control import exceptions
        self.configure('lot')
        row = self.receive()
        pk = self.cost('receipt', receipt=row.pk, destination='A', evidence='实收')['id']
        self.cost('move', lot=pk, origin='A', destination='B', reference='M01', day=self.day,
                  quantity=25, evidence='仓库移库')
        self.assertEqual(list(exceptions(self.book, self.period)), [])
        CostLot.objects.filter(pk=pk).update(amount=990)
        self.assertIn('计价结存与已过账存货不符', ''.join(exceptions(self.book, self.period)))

    def credit_note_setup(self):
        from .trade_invoices import register, confirm

        self.configure('lot')
        source = self.receive()
        pk = self.cost('receipt', receipt=source.pk, destination='B', evidence='实收')['id']
        self.post(self.issue_lot(self.issue(60), pk, 60)['voucher'])

        def invoice(number, quantity, net, original=None):
            record = register(self.book.pk, self.maker, {
                'invoice_code': '', 'number': number, 'direction': 'purchase', 'partner': self.supplier.pk,
                'invoice_date': self.day, 'kind': '普通', 'medium': '电子', 'net': D(net), 'tax': D(0),
                'original': original})
            confirm(self.book.pk, record.pk, self.maker, {'allocations': [
                {'source': source.pk, 'quantity': D(quantity), 'net': D(net), 'tax': D(0), 'unit': 'kg'}]})
            entry = record.allocations.get().generated
            for step in ('audit', 'post'):
                self.call(f'vouchers/{entry.voucher_id}/{step}/', {}, user=self.reviewer)
            return record.pk, entry.source_values['split']

        blue, allocation = invoice('BLUE01', 50, 550)
        self.assertEqual(D(allocation['stock']), 20)
        return pk, blue, invoice

    def test_credit_note_after_full_issue(self):
        pk, blue, invoice = self.credit_note_setup()
        self.post(self.issue_lot(self.issue(40, 'BL-REST'), pk, 40)['voucher'])
        for i in (1, 2):
            _, credit = invoice(f'RED0{i}', -25, -275, blue)
            self.assertEqual((D(credit['stock']), D(credit['issued'])), (0, -25))
            self.assertEqual(valuation.position(CostLot.objects.get(pk=pk)), (0, 0))
            self.assertEqual(D(self.totals('140302')), 0)
            self.assertEqual(D(self.totals('220202')), -500-250*i)
            self.assertEqual(D(self.totals('220201')), -550+275*i)

    def test_credit_note_after_issue_and_transfer(self):
        pk, blue, invoice = self.credit_note_setup()
        self.post(self.issue_lot(self.issue(20, 'BL-MORE'), pk, 20)['voucher'])
        self.cost('move', day=self.day, lot=pk, origin='B', destination='C', quantity=8,
                  reference='move01', evidence='移仓单')
        lot = CostLot.objects.get(pk=pk)
        for i, value in enumerate([205, 200], 1):
            _, credit = invoice(f'RED0{i}', -25, -275, blue)
            self.assertEqual((D(credit['stock']), D(credit['issued'])), (-5, -20))
            self.assertEqual(credit['locations'], {'B': '-3.00', 'C': '-2.00'})
            self.assertEqual(valuation.position(lot), (20, value))
            self.assertEqual(D(self.totals('140302')), value)

    def test_two_invoices_use_current_lot_balance(self):
        self.configure('lot')
        source = self.receive()
        lot = self.cost('receipt', receipt=source.pk, destination='B', evidence='实收')['id']
        self.post(self.issue_lot(self.issue(60), lot, 60)['voucher'])
        for number, expected in [('INV1', '20.00'), ('INV2', '10.00')]:
            if number == 'INV2':
                second = self.post(self.issue_lot(self.issue(20, 'BL-MORE'), lot, 20)['voucher'])
                self.assertEqual(second.allocated_amount, 210)
            item = self.item(self.supplier, number, match=source.pk, quantity='50', net='550.00', tax='0.00')
            generated = self.generate('invoice', [item])[0]
            for step in ['audit', 'post']:
                self.call(f'vouchers/{generated["id"]}/{step}/', {}, user=self.reviewer)
            log = VoucherGenerationLog.objects.get(voucher_id=generated['id'])
            self.assertEqual(log.source_values['split']['stock'], expected)
        self.assertEqual(valuation.position(CostLot.objects.get(pk=lot)), (20, 220))

    def test_mixed_origins_require_evidence_and_allocate_by_balance(self):
        self.configure('lot')
        sources = []
        for number, price, qty in [('MIXA', 1000, 40), ('MIXB', 1400, 60)]:
            line = self.receipt_source('stuff-in', number, old_stuff_id='BLUE')
            line.old_amount = price
            line.save(update_fields=['old_amount'])
            row = self.post(self.generate('stuff-in', [self.item(
                self.supplier, number, source_id=line.pk, material_item=self.material.pk, unit='kg')])[0])
            pk = self.cost('receipt', receipt=row.pk, destination=number, evidence='实收')['id']
            self.cost('move', lot=pk, origin=number, destination='MERGED', reference=number, day=self.day,
                      quantity=qty, evidence='合匹')
            sources.append(CostLot.objects.get(pk=pk))
        selection = {'kind': 'stuff-cost', 'id': self.issue(50).pk, 'mixed_location': 'MERGED'}
        data = {'period': self.period.pk, 'material_item': self.material.pk, 'voucher_word': self.word.pk,
                'sources': [selection]}
        self.call('period-end/cost/', data, status=400)
        selection['mixed_evidence'] = '财务确认实际混合'
        original = self.post(self.call('period-end/cost/', data)['voucher'])
        self.assertEqual(original.allocated_amount, 620)
        self.assertEqual(valuation.position(sources[0], 'MERGED'), (20, 200))
        self.assertEqual(valuation.position(sources[1], 'MERGED'), (30, 420))

    def test_split_merge_and_undo(self):
        self.configure('lot')
        row = self.receive()
        pk = self.cost('receipt', receipt=row.pk, destination='A', evidence='实收')['id']
        split = dict(lot=pk, origin='A', destination='B', reference='cut1', day=self.day,
                     quantity=30, evidence='拆匹')
        self.cost('move', **split)
        self.cost('move', **{**split, 'reference':'cut2', 'destination':'C', 'quantity':70})
        lot = CostLot.objects.get(pk=pk)
        self.assertEqual(valuation.position(lot, 'A'), (0, 0))
        self.assertEqual(valuation.position(lot, 'C'), (70, 700))
        self.cost('reverse', **{**split, 'reference':'cut2'})
        self.assertEqual(valuation.position(lot, 'A'), (70, 700))

    def test_opening_stock_and_unbilled_quantities_are_distinct(self):
        from .models import VoucherLine

        self.configure('lot')
        accounts = dict(Account.objects.filter(book=self.book).values_list('code', 'pk'))
        self.call('period-end/opening/', {
            'period': self.period.pk, 'voucher_word': self.word.pk, 'trial': False, 'rows': [
                {'account': accounts['140302'], 'prior_debit': '400', 'prior_debit_qty': '40',
                 'aux_items': [self.material.pk]},
                {'account': accounts['500101'], 'prior_debit': '600', 'aux_items': [self.job.pk]},
                {'account': accounts['220202'], 'prior_credit': '1000', 'aux_items': [self.supplier.pk]}]})
        lines = dict(VoucherLine.objects.filter(voucher__book=self.book, voucher__is_opening=True).values_list(
            'account__code', 'pk'))
        payload = {'period':self.period.pk, 'action':'opening','rule':'stuff-in','reference':'OPEN-BLUE',
                   'item':self.material.pk, 'line':lines['220202'], 'quantity':100, 'amount':1000,
                   'balance_qty':40, 'balance_cost':400, 'original_qty':100, 'location':'A',
                   'stock_line':lines['140302'], 'evidence':'期初盘点及原单'}
        saved = self.call('configuration/bindings/', payload)
        self.assertEqual(saved, self.call('configuration/bindings/', payload))
        self.call('configuration/bindings/', {**payload, 'reference':'DUP'}, status=400)
        source = VoucherGenerationLog.objects.get(pk=saved['id'])
        self.assertEqual(valuation.position(source.costlot), (40, 400))
        item = self.item(self.supplier, 'INV-O', match=source.pk, quantity='50', net='550.00', tax='0.00')
        result = self.generate('invoice', [item])[0]
        for action in ('audit', 'post'):
            self.call(f'vouchers/{result["id"]}/{action}/', {}, user=self.reviewer)
        self.assertEqual(valuation.position(source.costlot), (40, 420))
        self.assertEqual(self.totals('220202'), '-500.00')

    def test_old_identity_rebuilt_from_original_lines(self):
        from importlib import import_module
        from types import SimpleNamespace
        from django.db import connection
        row = self.receive()
        VoucherGenerationLog.objects.filter(pk=row.pk).update(partner_item=None)
        migration = import_module('plugins.erp_finance.migrations.0015_partner_identity')
        migration.backfill(apps, SimpleNamespace(connection=connection))
        row.refresh_from_db()
        self.assertEqual(row.partner_item_id, self.supplier.pk)

    def test_inventory_lock_and_reopen(self):
        from plugins.erp_warehouse.counting import check_finance_cutoff
        self.freeze()
        with self.assertRaises(ValidationError):
            check_finance_cutoff([self.source_day])
        self.call('period-end/inventory/', {'period': self.period.pk, 'closed':False, 'reason':'复核遗漏'})
        check_finance_cutoff([self.source_day])

    def test_monthly_purchase_difference_enters_cost_once(self):
        self.configure('monthly')
        source = self.receive()
        item = self.item(self.supplier, 'M-INV', match=source.pk, quantity='100', net='1100.00', tax='0.00')
        voucher = self.generate('invoice', [item])[0]
        for action in ('audit', 'post'):
            self.call(f"vouchers/{voucher['id']}/{action}/", {}, user=self.reviewer)
        self.issue(60)
        trial = self.cost('trial')
        self.assertEqual(D(trial['available']), 100)
        self.assertEqual(D(trial['amount']), 660)
        self.assertEqual(D(trial['balance']), 440)

    def test_tiny_issues_retain_quantities_and_rounded_shares(self):
        self.configure('monthly')
        self.receive()
        self.issue(D('0.0001'), 'TINY')
        self.issue(D('0.9999'), 'MAIN')
        self.freeze()
        trial = self.cost('trial')
        self.assertEqual(trial['rounding_rows'], 1)
        result = self.cost('confirm', run=trial['id'])
        for action in ['audit', 'post']:
            self.call(f'vouchers/{result["voucher"]}/{action}/', {}, user=self.reviewer)
        run = ValuationRun.objects.get(pk=trial['id'])
        stock = run.vouchers.get().lines.get(account__code='140302')
        self.assertEqual((stock.quantity, stock.credit), (1, 10))
        self.assertEqual(run.shares.filter(amount=0).count(), 1)

    def test_monthly_batches_hold_scope_until_all_withdrawn(self):
        from unittest.mock import patch
        self.configure('monthly')
        self.receive()
        self.issue(10, 'A01')
        self.issue(30, 'A02')
        self.freeze()
        trial = self.cost('trial')
        with patch.object(valuation, 'MAX_MOVEMENTS', 1):
            result = self.cost('confirm', run=trial['id'])
        first, second = result['vouchers']
        run = ValuationRun.objects.get(pk=trial['id'])
        self.assertEqual(run.vouchers.count(), 2)
        self.assertEqual(D(result['amount']), 400)
        valuation.verify_run(run)
        self.call(f'vouchers/{first}/withdraw-generation/', {'reason': '分次撤销'})
        run.refresh_from_db()
        self.assertTrue(run.confirmed)
        self.call(f'vouchers/{second}/audit/', {}, status=400, user=self.reviewer)
        self.call(f'vouchers/{second}/withdraw-generation/', {'reason': '全部撤销'})
        run.refresh_from_db()
        self.assertFalse(run.confirmed)
        self.cost('confirm', run=trial['id'], status=400)
        self.assertEqual(D(self.cost('trial')['amount']), 400)

    def test_monthly_zero_legacy_amount_and_stale_preview(self):
        self.configure('monthly')
        self.receive()
        line = self.issue(40)
        self.issue_lot(line, 1, 40, 400)
        run = self.cost('trial')
        self.assertEqual(D(run['amount']), 400)
        self.assertFalse(ValuationRun.objects.get(pk=run['id']).confirmed)
        self.issue(10, 'BL-TWO')
        self.cost('confirm', status=400, run=run['id'])
        self.freeze()
        self.cost('confirm', status=400, run=run['id'])
        current = self.cost('trial')
        shares = ValuationRun.objects.get(pk=current['id']).shares
        share = shares.first()
        shares.filter(pk=share.pk).update(amount=999)
        self.cost('confirm', status=400, run=current['id'])
        shares.filter(pk=share.pk).update(amount=share.amount)
        result = self.cost('confirm', run=current['id'])
        self.assertEqual(D(result['amount']), 500)
        self.assertEqual(D(result['balance']), 500)
        self.cost('confirm', run=current['id'], status=400)
        for action in ['audit', 'post']:
            self.call(f'vouchers/{result["voucher"]}/{action}/', {}, user=self.reviewer)
        self.assertEqual(VoucherGenerationLog.objects.filter(voucher_id=result['voucher']).count(), 2)
        from .cost_control import material_balances
        report = material_balances(self.book, self.period)
        self.assertEqual(report[0]['problem'], '')
        self.assertEqual(D(report[0]['ledger_quantity']), 50)

    def test_completion_keeps_wip_and_dispatch_uses_original_cost(self):
        from .trade_movements import generate_for_movement
        accounts = dict(Account.objects.filter(book=self.book).values_list('code', 'pk'))
        args = {'period': self.period.pk, 'voucher_word': self.word.pk}
        self.call('period-end/opening/', {**args, 'trial': False, 'rows': [
            {'account': accounts['500101'], 'prior_debit': '4000', 'aux_items': [self.job.pk]},
            {'account': accounts['500101'], 'prior_debit': '6000', 'aux_items': [self.job.pk, self.material.pk]},
            {'account': accounts['4001'], 'prior_credit': '10000'}]})
        product = apps.get_model('erp_warehouse.SourceDyeProdIn').objects.create(
            old_sheet_kind=11, old_stock_unit=1, old_sheet_date=self.source_day, old_sheet_no='FIN',
            old_sheet_series='FIN', old_job_sheet_no='JOB', old_prod_id='P1', old_yarn_category='本厂采购',
            old_ware_house_id='W', old_weight_qty=610, old_net_kg=600, old_right_status=10)
        apps.get_model(SOURCES['delivery'].stock).objects.create(
            old_sheet_series='FIN', old_book_no=1, old_book_kind=11, old_detail_no='FIN',
            old_ware_house_id='W', old_prod_id='P1', old_in_weight_qty=610, old_in_net_kg=600)
        transfer = {**args, 'kind': 'production-transfer', 'reference': 'FIN', 'completion': product.pk,
                    'project': self.job.pk, 'source_account': accounts['500101'], 'destination': accounts['1405'],
                    'amount': '7000'}
        completion = self.post(self.call('period-end/adjustment/', transfer))
        self.assertEqual(completion.allocated_quantity, 600)
        self.assertEqual(self.totals('500101'), '3000.00')
        self.call('period-end/adjustment/', {**transfer, 'reference': 'DUP'}, status=400)
        head = self.head('delivery', 'OUT', old_sheet_kind=22, old_ware_house_id='W')
        detail = apps.get_model(SOURCES['delivery'].detail).objects.create(
            source_parent_1=head, old_sheet_series='OUT', old_detail_no='O1', old_prod_id='P1',
            old_job_sheet_no='JOB', old_yarn_category='本厂采购', old_weight_qty=305, old_net_kg=300,
            old_in_sheet_no='FIN')
        self.stock('delivery', head, old_detail_no='O1', old_ware_house_id='W', old_customer_id=self.customer.code,
                   old_prod_id='P1', old_out_weight_qty=305, old_out_net_kg=300)
        voucher = generate_for_movement(self.book.pk, detail, self.maker)
        self.assertEqual(voucher.lines.get(account__code='640102').debit, 3500)
        self.assertIsNone(generate_for_movement(self.book.pk, detail, self.maker))
        for action in ('audit', 'post'):
            self.call(f'vouchers/{voucher.pk}/{action}/', {}, user=self.reviewer)
        self.assertEqual(self.totals('1405'), '3500.00')

    def test_opening_stock_and_signed_goods(self):
        from .models import VoucherLine
        from .reconciliation import finished_goods
        self.configure('lot')
        accounts = dict(Account.objects.filter(book=self.book).values_list('code', 'pk'))
        self.call('period-end/opening/', {
            'period': self.period.pk, 'voucher_word': self.word.pk, 'trial': False, 'rows': [
                {'account': accounts['140302'], 'prior_debit': '400', 'prior_debit_qty': '40',
                 'aux_items': [self.material.pk]},
                {'account': accounts['1406'], 'prior_debit': '600'},
                {'account': accounts['220201'], 'prior_credit': '1000', 'aux_items': [self.supplier.pk]}]})
        lines = dict(VoucherLine.objects.filter(voucher__book=self.book, voucher__is_opening=True).values_list(
            'account__code', 'pk'))
        payload = {'period': self.period.pk, 'action': 'opening', 'rule': 'inventory-lot', 'reference': 'INV01',
                   'line': lines['140302'], 'quantity': 40, 'amount': 400, 'location': 'A', 'evidence': '盘点'}
        saved = self.call('configuration/bindings/', payload)
        self.assertEqual(self.call('configuration/bindings/', payload), saved)
        self.assertEqual(self.cost('list')['lots'][0]['id'], saved['id'])
        self.call('configuration/bindings/', {**payload, 'reference': 'INV02'}, status=400)
        payable = {**payload, 'rule': 'invoice', 'line': lines['220201'], 'reference': 'PAY01', 'amount': 1000}
        self.call('configuration/bindings/', payable)
        head = self.head('delivery', 'OLDOUT', old_sheet_kind=22, old_ware_house_id='W')
        head.old_sheet_date = self.source_day.replace(year=2025)
        head.save(update_fields=['old_sheet_date'])
        detail = apps.get_model(SOURCES['delivery'].detail).objects.create(
            source_parent_1=head, old_sheet_series='OLDOUT', old_detail_no='A1', old_prod_id='P1',
            old_job_sheet_no='JOB', old_yarn_category='本厂采购', old_weight_qty=0, old_net_kg=100, old_length_qty=200)
        self.stock('delivery', head, old_detail_no='A1', old_ware_house_id='W', old_customer_id=self.customer.code,
                   old_prod_id='P1', old_out_weight_qty=0, old_out_net_kg=100, old_out_length_qty=200)
        dispatch = self.call('configuration/bindings/', {**payload, 'rule': 'delivery-dispatch',
            'origin_id': detail.pk, 'line': lines['1406'], 'quantity': 50, 'reference': 'OP-OUT', 'amount': 600})
        request = {'action': 'sign', 'period': self.period.pk, 'voucher_word': self.word.pk,
                   'dispatch': dispatch['id'], 'quantity': 20, 'day': self.day, 'reference': 'REC-01',
                   'billing_unit': '米', 'billing_quantity': 40, 'net': '300', 'tax': '39'}
        self.call('period-end/dispatch/', {**request, 'billing_quantity': 201}, status=400)
        result = self.call('period-end/dispatch/', request)
        sale = self.post({'id': result['voucher']})
        self.assertEqual(sale.allocated_quantity, 40)
        self.assertEqual(sale.source_values['invoice_unit'], '米')
        transit = next(r for r in finished_goods(self.book, self.period.starts, self.period.ends)
                       if r['account_code'] == '1406')
        self.assertEqual(D(transit['quantity']), 30)
        self.assertEqual(D(transit['business_amount']), 360)
        self.assertEqual(D(transit['difference']), 0)

    def test_partial_dispatch_recognizes_cost_once(self):
        from . import trade_movements
        from .models import Voucher, VoucherRule
        from .posting import save_draft
        FinanceConfiguration.objects.create(book=self.book, effective_date=self.period.starts,
            values={'sales': {'confirm_on': 'signed', 'use_dispatch': True}})
        head = self.head('delivery', 'SHIP', old_sheet_kind=22, old_ware_house_id='W')
        detail = apps.get_model(SOURCES['delivery'].detail).objects.create(
            source_parent_1=head, old_sheet_series='SHIP', old_detail_no='D1', old_prod_id='P1',
            old_job_sheet_no='JOB', old_yarn_category='本厂采购', old_weight_qty=300, old_net_kg=300)
        self.stock('delivery', head, old_detail_no='D1', old_ware_house_id='W', old_customer_id=self.customer.code,
                   old_prod_id='P1', old_out_weight_qty=300, old_out_net_kg=300)
        debit = Account.objects.get(book=self.book, code='1406')
        credit = Account.objects.get(book=self.book, code='1405')
        voucher = save_draft(self.book.pk, self.maker, {
            'period':self.period.pk,'voucher_word':self.word.pk,'voucher_date':self.day,
            'summary':'发出商品','attachment_count':0,'lines':[
                {'account':debit.pk,'debit':D('3600')},{'account':credit.pk,'credit':D('3600')}]})
        source = VoucherGenerationLog.objects.create(
            voucher=voucher, rule=VoucherRule.objects.get(book=self.book,code='delivery-dispatch'),
            source_pk=detail.pk,source_model=detail._meta.label,allocated_quantity=300,allocated_amount=3600,
            business_reference='SHIP',idempotency_key='dispatch-unit-test',
            source_values={**trade_movements.movement_payload(detail),
                           'finance_accounts':{'debit':debit.pk,'credit':credit.pk},
                           'finance_aux':{'debit':[],'credit':[]}})
        self.post({'id':voucher.pk})
        payload = {'action':'sign','period':self.period.pk,'voucher_word':self.word.pk,
                   'dispatch':source.pk,'quantity':180,'day':self.day,'reference':'SIGNED-1','net':'3000','tax':'390'}
        result = self.call('period-end/dispatch/',payload)
        self.assertEqual(result,self.call('period-end/dispatch/',payload))
        self.post({'id':result['voucher']})
        self.assertEqual(Voucher.objects.get(pk=result['voucher']).lines.get(account__code='640102').debit,2160)
        self.call('period-end/dispatch/',{**payload,'reference':'SIGNED-2','quantity':121},status=400)
        outstanding = self.call('period-end/dispatch/',{'action':'list','period':self.period.pk})
        self.assertEqual(D(outstanding[0]['remaining']),120)
        from .reconciliation import finished_goods
        transit = next(r for r in finished_goods(self.book, None, self.period.ends) if r['account_code'] == '1406')
        self.assertEqual(D(transit['quantity']), 120)
        self.assertEqual(D(transit['business_amount']), 1440)
        self.assertEqual(D(transit['difference']), 0)
        from plugins.erp_base.source_context import SourceDocumentContext

        def returned(series, qty, sequence):
            row = apps.get_model('erp_warehouse.SourceDyeProdIn').objects.create(
                old_sheet_date=self.source_day, old_sheet_series=series, old_sheet_no=series, old_sheet_kind=19,
                old_ware_house_id='W', old_prod_id='P1', old_weight_qty=qty, old_net_kg=qty, old_right_status=10)
            SourceDocumentContext.objects.create(entity=row._meta.label, object_id=row.pk, entry_name='销售退回',
                effects={'product_dispatch_origin': {'purpose': 'delivery_return', 'source': {'id': detail.pk}}})
            apps.get_model(SOURCES['delivery'].stock).objects.create(
                old_sheet_series=series, old_book_no=sequence, old_book_kind=19, old_ware_house_id='W',
                old_prod_id='P1', old_detail_no=series, old_in_net_kg=qty, old_in_weight_qty=qty)
            return row.pk

        request = {'action': 'return', 'dispatch': source.pk, 'period': self.period.pk,
                   'return_id': returned('RT01', 20, 2), 'voucher_word': self.word.pk}
        unsold = self.call('period-end/dispatch/', request)
        for action in ('audit', 'post'):
            self.call(f"vouchers/{unsold['voucher']}/{action}/", {}, user=self.reviewer)
        signed = self.call('period-end/dispatch/', {'action': 'signed-list', 'period': self.period.pk})
        sold = {**request, 'action': 'sold', 'sale': signed[0]['id']}
        self.call('period-end/dispatch/', sold, status=400)
        sold['return_id'] = returned('RT02', 60, 3)
        refund = self.call('period-end/dispatch/', sold)
        self.assertEqual(refund, self.call('period-end/dispatch/', sold))
        self.call('period-end/dispatch/', {**sold, 'action': 'return'}, status=400)
        for action in ('audit', 'post'):
            self.call(f"vouchers/{refund['voucher']}/{action}/", {}, user=self.reviewer)
        voucher = Voucher.objects.get(pk=refund['voucher'])
        self.assertEqual(voucher.lines.get(account__code='600102').debit, 1000)
        self.assertEqual(voucher.lines.get(account__code='1405').debit, 720)
        transit = next(r for r in finished_goods(self.book, None, self.period.ends) if r['account_code'] == '1406')
        self.assertEqual(D(transit['quantity']), 100)
        self.assertEqual(D(transit['business_amount']), 1200)
        self.assertEqual(D(transit['difference']), 0)

    def test_same_month_pair_and_partial_return(self):
        self.configure('monthly')
        self.receive()
        line = self.issue(80)
        returned = self.issue(-10, 'BACK')
        self.cost('trial', status=400)
        pair = {'kind': 'stuff-cost', 'issue_id': line.pk, 'return_id': returned.pk}
        run = self.cost('trial', pairs=[pair])
        self.freeze()
        self.assertEqual(D(run['amount']), 700)
        result = self.cost('confirm', run=run['id'])
        for action in ('audit', 'post'):
            self.call(f'vouchers/{result["voucher"]}/{action}/', {}, user=self.reviewer)
        row = VoucherGenerationLog.objects.get(voucher_id=result['voucher'], rule__code='stuff-return')
        self.assertEqual(row.matched.allocated_quantity, 80)
        self.assertEqual(row.allocated_amount, 100)

    def test_classification_kind_13(self):
        from .source_adapters import pending_rows
        row = self.receipt_source('stuff-in', 'BLUE13', old_stuff_id='BLUE')
        head = row.source_parent_1
        head.old_sheet_kind = 13
        head.save(update_fields=['old_sheet_kind'])
        apps.get_model(SOURCES['stuff-in'].stock).objects.filter(old_sheet_series='BLUE13').update(old_book_kind=13)
        self.assertFalse(pending_rows(self.book, 'stuff-in', None).filter(pk=row.pk).exists())
        search = {'action': 'find-receipt', 'period': self.period.pk, 'search': 'BLUE13'}
        self.assertEqual(self.call('configuration/bindings/', search)[0]['id'], head.pk)
        self.call('configuration/bindings/', {'action':'receipt-type', 'period':self.period.pk, 'head':head.pk,
                                              'nature':'purchase', 'evidence':'采购验收'})
        self.assertTrue(pending_rows(self.book, 'stuff-in', None).filter(pk=row.pk).exists())
        self.assertEqual(self.call('configuration/bindings/', search), [])

    def test_approved_alias_and_idempotence(self):
        master = apps.get_model('erp_base.SourceDyePCustomer').objects.create(
            old_customer_id='G001', old_name_c='甲厂', old_is_stop=False)
        matches = self.call('configuration/bindings/', {'action': 'find-partner', 'period': self.period.pk,
                                                        'search': 'G001'})
        self.assertEqual(matches[0]['id'], master.pk)
        payload = {'action': 'partner', 'period': self.period.pk, 'master': master.pk, 'role': 'supplier',
                   'alias': 'OLD', 'evidence': '迁移对照'}
        saved = self.call('configuration/bindings/', payload)
        self.assertEqual(saved, self.call('configuration/bindings/', payload))
        self.assertEqual(automatic.resolve_partner(self.book, 'supplier', 'OLD', day=self.day).pk, saved['item'])
        self.assertEqual(automatic.resolve_partner(self.book, 'supplier', 'G001', day=self.day).pk, saved['item'])
        with self.assertRaises(ValidationError):
            automatic.resolve_partner(self.book, 'supplier', 'G001', day=date(2025, 12, 31))
        with self.assertRaises(ValidationError):
            automatic.resolve_partner(self.book, 'customer', 'OLD', day=self.day)

    @override_settings(ERP_FINANCE_BOOK='SECOND')
    def test_book_selection(self):
        from unittest.mock import patch
        second = AccountBook.objects.create(code='SECOND', name='隔离账套')
        with patch.object(automatic, 'generate_for_head') as generate:
            automatic.run([('stuff-in', 1)], self.maker)
            generate.assert_called_once_with(second.pk, 'stuff-in', 1, self.maker)
