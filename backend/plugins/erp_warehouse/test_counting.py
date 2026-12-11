from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.apps import apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APIClient

from plugins.erp_base import source_services
from plugins.erp_base.source_calculations import store_value
from plugins.erp_base.tests.source_fixtures import historical_batch
from system.models import Users

from . import counting


class CountTests(TestCase):
    client_class = APIClient
    root = '/api/plugins/erp/inventory/'

    @classmethod
    def setUpTestData(cls):
        cls.actor = Users.objects.create_superuser(username='inventory_count_actor', password='test-password')
        cls.floor = timezone.now() - timedelta(days=2)
        for warehouse in ('IT00', 'IT01', 'IT02'):
            apps.get_model('erp_base.SourceDyePWareHouse').objects.create(old_ware_house_id=warehouse, old_name='测试仓库')

    def setUp(self):
        self.client.force_authenticate(self.actor)

    def call(self, method, path, data=None, status=200):
        result = getattr(self.client, method)(self.root + path, data, format='json')
        self.assertEqual(result.status_code, status, getattr(result, 'data', None))
        return result.data['data']

    def start(self, kind, family='stuff', warehouse='IT00'):
        return self.call('post', kind + '/', {'family': family, 'warehouse': warehouse,
                                                'baseline_at': self.floor.isoformat()})

    def stock(self, family, no, warehouse, at, **fields):
        model = counting.spec(family)[0]
        batch = fields.pop('batch', None)
        values = {'BookNo': no, 'BookDate': at, 'WareHouseID': warehouse, **fields}
        return model.objects.create(source_batch=batch, **dict(store_value(model(), key, value) for key, value in values.items()))

    def balance(self, family='stuff', warehouse='IT00'):
        return self.call('get', 'opening/balances/', {'family': family, 'warehouse': warehouse})['rows']

    def test_excel_opening_then_real_issue_excludes_late_dated_history(self):
        batch = historical_batch()
        self.stock('stuff', 9001, 'IT00', self.floor - timedelta(days=1), StuffID='X', LotNo='L', InQty=100, OutQty=30, batch=batch)
        self.stock('stuff', 9002, 'IT00', self.floor + timedelta(hours=1), StuffID='X', LotNo='L', InQty=999, batch=batch)
        item = self.start('opening')
        self.assertEqual(Decimal(item['lines'][0]['book']['Qty']), 70)
        detail = 'opening/' + str(item['id']) + '/'
        self.call('post', detail + 'confirm/', {}, status=400)
        reply = self.client.get(self.root + detail + 'excel/')
        self.assertEqual(reply.status_code, 200)
        workbook = load_workbook(BytesIO(b''.join(reply.streaming_content)))
        sheet = workbook.active
        columns = [cell.value for cell in sheet[1]]
        self.assertNotIn('批号', columns)
        self.assertIn('染化料编码', columns)
        column = columns.index('实盘 原库存数量') + 1
        sheet.cell(2, column, 62)
        upload = BytesIO()
        workbook.save(upload)
        uploaded = self.client.post(self.root + detail + 'excel/', {
            'file': SimpleUploadedFile('count.xlsx', upload.getvalue()),
        }, format='multipart')
        self.assertEqual(uploaded.status_code, 200, uploaded.data)
        self.call('post', detail + 'confirm/', {})
        head = source_services.write(counting.model('StuffOut'), {
            '_entry': 'StuffOut', 'old_sheet_date': self.floor + timedelta(hours=2),
            'old_ware_house_id': 'IT00', 'old_sheet_kind': 21,
        }, actor=self.actor)
        source_services.write(counting.model('StuffOutDetail'), {
            'source_parent_1': head, 'old_stuff_id': 'X', 'old_lot_no': 'L', 'old_qty': 10,
        }, actor=self.actor)
        if not counting.model('StuffStockBook').objects.filter(old_sheet_series=head.old_sheet_series).exists():
            source_services.approve(head, self.actor)
        rows = self.balance()
        book = list(counting.model('StuffStockBook').objects.filter(old_sheet_series=head.old_sheet_series)
                    .values('old_ware_house_id', 'old_book_date', 'old_stuff_id', 'old_lot_no', 'old_out_qty')[:4])
        self.assertEqual(Decimal(rows[0]['amounts']['Qty']), 52, (rows, book))
        with self.assertRaisesMessage(ValidationError, '可用 Qty 不足'):
            source_services.write(counting.model('StuffOutDetail'), {
                'source_parent_1': head, 'old_stuff_id': 'X', 'old_lot_no': 'L', 'old_qty': 53,
            }, actor=self.actor)
        self.assertEqual(Decimal(self.balance()[0]['amounts']['Qty']), 52)
        self.assertEqual(counting.model('StuffStockBook').objects.filter(source_batch=batch).count(), 2)
        self.call('post', detail + 'confirm/', {}, status=400)

    def test_excel_rejects_legacy_or_reordered_headers(self):
        item = self.start('opening')
        path = self.root + f'opening/{item["id"]}/excel/'
        reply = self.client.get(path)
        self.assertEqual(reply.status_code, 200, getattr(reply, 'data', None))
        template = b''.join(reply.streaming_content)
        _, dimensions, _ = counting.spec('stuff')
        for variant in ('old_key', 'old_quantity_key', 'extra_lot', 'reordered'):
            with self.subTest(variant=variant), BytesIO() as upload:
                workbook = load_workbook(BytesIO(template))
                sheet = workbook.active
                titles = [cell.value for cell in sheet[1]]
                if variant == 'old_key':
                    sheet.cell(1, titles.index('染化料编码') + 1, 'StuffID')
                elif variant == 'old_quantity_key':
                    sheet.cell(1, titles.index('实盘 原库存数量') + 1, '实盘 Qty')
                elif variant == 'extra_lot':
                    column = dimensions.index('StorageUnitIDs') + 4
                    sheet.insert_cols(column)
                    sheet.cell(1, column, '批号')
                else:
                    sheet.cell(1, 1, titles[1])
                    sheet.cell(1, 2, titles[0])
                workbook.save(upload)
                workbook.close()
                response = self.client.post(path, {'file': SimpleUploadedFile('count.xlsx', upload.getvalue())},
                                            format='multipart')
                self.assertEqual(response.status_code, 400, response.data)
                self.assertIn('请使用这张盘点单下载的 Excel。', str(response.data))

    def test_blank_issue_reduces_the_available_quantity_for_later_batch_issues(self):
        for family in ('gray', 'semi', 'product'):
            with self.subTest(family=family):
                ledger, keys, _ = counting.spec(family)
                table = ledger.SOURCE_TABLE
                material = keys[0]
                self.stock(family, 8001, 'IT00', self.floor - timedelta(hours=1),
                           **{material: 'Y', 'LotNo': 'A', 'InWeightQty': 5})
                self.stock(family, 8002, 'IT00', self.floor - timedelta(hours=1),
                           **{material: 'Y', 'LotNo': 'B', 'InWeightQty': 5})
                opening = self.start('opening', family)
                path = f'opening/{opening["id"]}/'
                self.call('put', path, [{'id': line['id'], 'actual': {'WeightQty': '5'}} for line in opening['lines']])
                self.call('post', path + 'confirm/', {})
                occurred = self.floor + timedelta(hours=1)
                base = {material: 'Y', 'WareHouseID': 'IT00', 'BookDate': occurred}
                issue = {**base, 'OutWeightQty': 8, 'LotNo': None}
                counting.check_movements([(table, issue)])
                self.assertIsNone(issue['LotNo'])
                posted = self.stock(family, 8003, 'IT00', occurred, **{material: 'Y', 'OutWeightQty': 8})
                tagged = {**base, 'LotNo': 'A', 'OutWeightQty': 3}
                for rows in ([(table, tagged)], [(table, {**base, 'OutWeightQty': 2}), (table, {**base, 'OutWeightQty': 1})]):
                    with self.assertRaisesMessage(ValidationError, '可用 WeightQty 不足'):
                        counting.check_movements(rows)
                posted.delete()
                counting.check_movements([(table, tagged)])

    def test_gray_move_without_receipt_before_and_after_opening(self):
        for warehouse, destination, number, source_before, target_before in (
            ('IT00', 'IT01', 9600, -2, -13),
            ('IT02', 'IT00', 9601, 20, 0),
            ('IT00', 'IT02', 9602, -2, 0),
        ):
            with self.subTest(warehouse=warehouse, destination=destination):
                family = 'gray'
                material = f'MOVE-{number}'
                batch = historical_batch()
                self.stock(family, number, warehouse, self.floor - timedelta(hours=1),
                           GrayID=material, LotNo='ORIGINAL-LOT', StorageUnitIDs='A',
                           InWeightQty=source_before, batch=batch)
                if target_before:
                    self.stock(family, number + 10, destination, self.floor - timedelta(hours=1),
                               GrayID=material, StorageUnitIDs='B', OutWeightQty=-target_before, batch=batch)
                if warehouse == 'IT02':
                    opened = self.start('opening', family, warehouse)
                    path = f'opening/{opened["id"]}/'
                    self.call('put', path, [{'id': opened['lines'][0]['id'], 'actual': {'WeightQty': '20'}}])
                    self.call('post', path + 'confirm/', {})
                head = source_services.write(counting.model('GrayStorageAdjust'), {
                    '_entry': 'GrayStorageAdjust', 'old_ware_house_id': warehouse,
                    'old_to_ware_house_id': destination, 'old_sheet_date': self.floor + timedelta(days=1),
                }, actor=self.actor)
                response = self.client.post('/api/system/erp_warehouse_sourcedyegraystorageadjustdetail/', {
                    'source_parent_1': head.pk, 'old_gray_id': material, 'old_storage_unit_ids': 'A',
                    'old_to_storage_unit_ids': 'B', 'old_weight_qty': 7, 'old_lot_no': None, 'old_rece_sheet_no': None,
                    'old_from_rece_sheet_no': None if warehouse == 'IT00' else '',
                }, format='json')
                self.assertIn(response.status_code, (200, 201), response.data)
                source_services.approve(head, self.actor)
                moves = counting.model('GrayStockBook').objects.filter(old_sheet_series=head.old_sheet_series)
                self.assertEqual(moves.count(), 2)
                self.assertEqual(moves.get(old_book_kind=41).old_out_weight_qty, 7)
                self.assertEqual(moves.get(old_book_kind=42).old_in_weight_qty, 7)
                self.assertTrue(all(not row.old_lot_no and not row.old_rece_sheet_no for row in moves))
                self.assertEqual(sum(row.get('WeightQty', 0) for row in counting.balance_rows(
                    'gray', warehouse, timezone.now(), material=material,
                ).values()), source_before - 7)
                self.assertEqual(sum(row.get('WeightQty', 0) for row in counting.balance_rows(
                    'gray', destination, timezone.now(), material=material,
                ).values()), target_before + 7)
                source_services.reopen(head, self.actor, '反审移仓')
                self.assertFalse(counting.active(moves).exists())
                self.assertEqual(sum(row.get('WeightQty', 0) for row in counting.balance_rows(
                    'gray', warehouse, timezone.now(), material=material,
                ).values()), source_before)
                self.assertEqual(sum(row.get('WeightQty', 0) for row in counting.balance_rows(
                    'gray', destination, timezone.now(), material=material,
                ).values()), target_before)

    def test_cutover_shop_return_and_reissue_keep_original_lot_trace_and_stock_references(self):
        from types import SimpleNamespace
        from plugins.erp_base.source_cross_card import issue_receipt
        from plugins.erp_base.source_delivery_flow import return_material
        from plugins.erp_base.source_lot_references import supplier_lot
        from plugins.erp_base.source_material_display import MaterialNames

        names = MaterialNames(SimpleNamespace(user=self.actor))
        batch = historical_batch()
        job = apps.get_model('erp_production.SourceDyeJobSheet').objects.create(
            old_sheet_no='COUNT-RETURN-JOB', old_sheet_series='COUNT-RETURN-JOB', source_batch=batch,
        )
        for family, material_field in (('gray', 'GrayID'), ('semi', 'ProdID')):
            with self.subTest(family=family):
                prefix = family.title()
                material = {material_field: 'RET-' + family}
                lot = 'STOCK-' + family
                opening = self.start('opening', family)
                self.call('post', f'opening/{opening["id"]}/confirm/', {'empty': True})
                receipt_model = counting.model(prefix + 'InDetail')
                issue_model = counting.model(prefix + 'OutDetail')
                receipt = receipt_model.objects.create(
                    source_batch=batch, old_rece_sheet_no='ORIGINAL-' + family, supplier_lot_no='SUP-' + family,
                    old_lot_no=lot, **{receipt_model.SOURCE_FIELDS[material_field]: material[material_field]},
                )
                old_issue = issue_model.objects.create(
                    source_batch=batch, old_rece_sheet_no=receipt.old_rece_sheet_no, old_lot_no=lot,
                    **{issue_model.SOURCE_FIELDS[material_field]: material[material_field]},
                )
                movement = dict(actor=self.actor, weight=Decimal('2.5'), length=None, rolls=None, warehouse='IT00',
                                unit=1, at=self.floor + timedelta(hours=1), reason='盘点期初后车间退领')
                returned = return_material(old_issue, sheet_kind=16, customer=None, **movement)
                incoming = receipt_model.objects.get(source_parent_1=returned)
                if returned.old_right_status != 10:
                    source_services.approve(returned, self.actor)
                ledger = counting.model(prefix + 'StockBook').objects
                posted_return = ledger.get(old_sheet_series=returned.old_sheet_series)
                self.assertEqual(posted_return.old_in_weight_qty, Decimal('2.5'))
                self.assertEqual(posted_return.old_lot_no, lot)
                self.assertFalse(incoming.old_ori_rece_sheet_no)
                self.assertFalse(posted_return.old_rece_sheet_no)
                issued = issue_receipt(incoming, target=job, sheet_kind=34, **movement)
                outgoing = issue_model.objects.get(source_parent_1=issued)
                if issued.old_right_status != 10:
                    source_services.approve(issued, self.actor)
                posted_issue = ledger.get(old_sheet_series=issued.old_sheet_series)
                self.assertEqual(posted_issue.old_out_weight_qty, Decimal('2.5'))
                self.assertEqual(posted_issue.old_rece_sheet_no, outgoing.old_rece_sheet_no)
                self.assertEqual(outgoing.old_rece_sheet_no, incoming.old_rece_sheet_no)
                self.assertEqual(supplier_lot(names, incoming), 'SUP-' + family)
                with self.assertRaisesMessage(ValidationError, '可用 WeightQty 不足'):
                    issue_receipt(incoming, target=job, sheet_kind=34, **movement)
                source_services.reopen(issued, self.actor, '反审再次领用')
                source_services.reopen(returned, self.actor, '反审车间退料')
                # 原车间单据保存即过账，反审只恢复编辑，流水继续有效。
                self.assertEqual(ledger.get(old_sheet_series=returned.old_sheet_series).old_in_weight_qty, Decimal('2.5'))
                self.assertEqual(ledger.get(old_sheet_series=issued.old_sheet_series).old_out_weight_qty, Decimal('2.5'))
                with self.assertRaisesMessage(ValidationError, '已有后续出库'):
                    source_services.delete_documents(type(returned).objects.filter(pk=returned.pk), self.actor)

    def test_ordinary_count_applies_frozen_difference_through_existing_adjustment(self):
        self.stock('stuff', 9101, 'IT01', self.floor - timedelta(days=1), StuffID='X', InQty=100)
        count = self.start('count', warehouse='IT01')
        self.stock('stuff', 9102, 'IT01', self.floor + timedelta(hours=1), StuffID='X', InQty=20)
        detail = 'count/' + str(count['id']) + '/'
        self.call('put', detail, [{'id': count['lines'][0]['id'], 'actual': {'Qty': '92'}}])
        confirmed = self.call('post', detail + 'confirm/', {})
        self.assertEqual(Decimal(confirmed['lines'][0]['book']['Qty']), 100)
        self.assertEqual(Decimal(self.balance(warehouse='IT01')[0]['amounts']['Qty']), 120)
        adjustment = counting.model('StuffStockAdjust').objects.get(pk=confirmed['adjustment']['object_id'])
        line = counting.model('StuffStockAdjustDetail').objects.get(source_parent_1=adjustment)
        self.assertEqual(line.old_adjust_qty, -8)
        source_services.approve(adjustment, self.actor)
        self.assertEqual(Decimal(self.balance(warehouse='IT01')[0]['amounts']['Qty']), 112)

    def test_each_warehouse_family_counts_zero_and_off_book_stock_independently(self):
        for index, family in enumerate(counting.FAMILIES, 1):
            with self.subTest(family=family):
                _, keys, quantities = counting.spec(family)
                material, unit = keys[0], quantities[0]
                self.stock(family, 9200 + index, 'IT02', self.floor - timedelta(seconds=1),
                           **{material: 'COUNT-A', 'In' + unit: 5})
                item = self.start('opening', family, 'IT02')
                detail = 'opening/' + str(item['id']) + '/'
                self.call('put', detail, [
                    {'id': item['lines'][0]['id'], 'actual': {unit: 0}},
                    {'dimensions': {material: 'COUNT-B'}, 'actual': {unit: 8}, 'adopted': {unit: 7}},
                ])
                self.call('post', detail + 'confirm/', {})
                rows = self.balance(family, 'IT02')
                self.assertEqual([(row['dimensions'][material], Decimal(row['amounts'][unit])) for row in rows],
                                 [('COUNT-B', Decimal(7))])

    def test_movement_at_cutover_is_counted_only_in_new_ledger(self):
        self.stock('stuff', 9300, 'IT00', self.floor, StuffID='EDGE', InQty=5)
        item = self.start('opening')
        self.assertEqual(item['lines'], [])
        detail = 'opening/' + str(item['id']) + '/'
        self.call('post', detail + 'confirm/', {'empty': True})
        self.assertEqual(Decimal(self.balance()[0]['amounts']['Qty']), 5)

    def test_cutover_gray_transfer_preserves_historical_receipt_and_moves_both_ends(self):
        batch = historical_batch()
        origin = counting.model('GrayIn').objects.create(
            old_sheet_series='COUNT-GRAY-IN', old_sheet_no='COUNT-GRAY-IN', old_ware_house_id='IT00',
            old_customer_id='COUNT-C', source_batch=batch,
        )
        detail = counting.model('GrayInDetail').objects.create(
            source_parent_1=origin, old_sheet_series=origin.old_sheet_series, old_rece_sheet_no='COUNT-ROLL',
            old_gray_id='COUNT-GRAY', old_storage_unit_ids='BIN-A', old_weight_qty=70, source_batch=batch,
        )
        stock = self.stock('gray', 9500, 'IT00', self.floor - timedelta(days=1), GrayID='COUNT-GRAY',
                           CustomerID='COUNT-C', StorageUnitIDs='BIN-A', ReceSheetNo='COUNT-ROLL', InWeightQty=70,
                           batch=batch)
        source = self.start('opening', 'gray', 'IT00')
        path = f'opening/{source["id"]}/'
        self.call('put', path, [{'id': source['lines'][0]['id'], 'actual': {'WeightQty': '62'}}])
        self.call('post', path + 'confirm/', {})
        target = self.start('opening', 'gray', 'IT01')
        self.call('post', f'opening/{target["id"]}/confirm/', {'empty': True})
        transfer = source_services.write(counting.model('GrayStorageAdjust'), {
            '_entry': 'GrayStorageAdjust', 'old_ware_house_id': 'IT00', 'old_to_ware_house_id': 'IT01',
            'old_sheet_date': self.floor + timedelta(days=1),
        }, actor=self.actor)
        source_services.write(counting.model('GrayStorageAdjustDetail'), {
            'source_parent_1': transfer, 'old_rece_sheet_no': detail.old_rece_sheet_no, 'old_lot_no': origin.old_sheet_series,
            'old_storage_unit_ids': 'BIN-A', 'old_to_storage_unit_ids': 'BIN-B', 'old_weight_qty': 12,
        }, actor=self.actor)
        source_services.approve(transfer, self.actor)
        self.assertEqual(Decimal(self.balance('gray', 'IT00')[0]['amounts']['WeightQty']), 50)
        received = self.balance('gray', 'IT01')[0]
        self.assertEqual(received['dimensions']['StorageUnitIDs'], 'BIN-B')
        self.assertEqual(Decimal(received['amounts']['WeightQty']), 12)
        detail.refresh_from_db()
        stock.refresh_from_db()
        self.assertEqual((detail.old_weight_qty, stock.old_in_weight_qty), (70, 70))
        consumed = self.stock('gray', 9501, 'IT01', self.floor + timedelta(days=1, hours=1),
                              GrayID='COUNT-GRAY', CustomerID='COUNT-C', StorageUnitIDs='BIN-B',
                              ReceSheetNo='COUNT-ROLL', OutWeightQty=1)
        with self.assertRaisesMessage(ValidationError, '已有后续出库'):
            source_services.reopen(transfer, self.actor, '目标仓有后续出库')
        consumed.delete()
        source_services.reopen(transfer, self.actor, '反审测试移仓')
        self.assertEqual(Decimal(self.balance('gray', 'IT00')[0]['amounts']['WeightQty']), 62)
        self.assertEqual(self.balance('gray', 'IT01'), [])
