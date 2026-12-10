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
        self.assertIn('批号', columns)
        self.assertIn('染化料编码', columns)
        sheet.cell(1, columns.index('染化料编码') + 1, 'StuffID')
        column = columns.index('实盘 原库存数量') + 1
        sheet.cell(2, column, 62)
        sheet.cell(1, column, '实盘 Qty')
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
        source_services.reopen(transfer, self.actor, '反审测试移仓')
        self.assertEqual(Decimal(self.balance('gray', 'IT00')[0]['amounts']['WeightQty']), 62)
        self.assertEqual(self.balance('gray', 'IT01'), [])
