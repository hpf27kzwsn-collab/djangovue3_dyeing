import csv
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient
from system.models import Users
from plugins.erp_warehouse.source_models import SourceDyeStuffStockBook


class OriginalInventoryReportTests(TestCase):
    def setUp(self):
        actor = Users.objects.create_superuser(username='original-stock-reader', password='test-password')
        self.client = APIClient(); self.client.force_authenticate(actor)

    def test_raw_signs_null_and_missing_quantity_remain_distinguishable(self):
        SourceDyeStuffStockBook.objects.create(old_book_no=1, old_stuff_id='CHEM', old_ware_house_id='13', old_in_qty=10)
        SourceDyeStuffStockBook.objects.create(old_book_no=2, old_stuff_id='CHEM', old_ware_house_id='13', old_out_qty=-2)
        SourceDyeStuffStockBook.objects.create(old_book_no=3, old_stuff_id='CHEM', old_ware_house_id='13')
        SourceDyeStuffStockBook.objects.create(old_book_no=4, old_stuff_id='CHEM', old_ware_house_id='13', old_supplier_id='')
        # 染化料按物料和仓库汇总，供应商缺失或留空不拆分库存。
        SourceDyeStuffStockBook.objects.create(old_book_no=5, old_stuff_id='CHEM', old_ware_house_id='14')
        response = self.client.get('/api/plugins/erp/reports/source_stock_stuff/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['data']['count'], 2)
        rows = response.data['data']['rows']
        row = next(row for row in rows if row['WareHouseID'] == '13')
        self.assertEqual(row['row_count'], 4)
        self.assertEqual(Decimal(row['Qty_in']), 10)
        self.assertEqual(Decimal(row['Qty_out']), -2)
        self.assertEqual(Decimal(row['Qty_net']), 12)
        self.assertEqual(row['Qty_unknown'], 2)
        self.assertIsNone(row['Money_net'])
        empty = next(row for row in rows if row['WareHouseID'] == '14')
        self.assertIsNone(empty['Qty_net'])
        exported = self.client.get('/api/plugins/erp/reports/source_stock_stuff/export/')
        self.assertEqual(exported.status_code, 200)
        self.assertIn('CHEM', exported.content.decode('utf-8-sig'))

    def test_each_original_stock_family_has_its_own_query_without_unit_adoption(self):
        for family in ['stuff', 'article', 'gray', 'semi', 'product']:
            response = self.client.get('/api/plugins/erp/reports/source_stock_' + family + '/')
            self.assertEqual(response.status_code, 200, response.data)

    def test_ungranted_reader_cannot_obtain_original_stock_values(self):
        user = Users.objects.create_user(username='ungranted-stock', password='test-password')
        self.client.force_authenticate(user)
        response = self.client.get('/api/plugins/erp/reports/source_stock_stuff/')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get('/api/plugins/erp/reports/source_stock_stuff/export/').status_code, 403)

    def test_export_matches_pages_across_chunk_boundary(self):
        url = '/api/plugins/erp/reports/source_stock_stuff/'
        previous = 0
        for size in (0, 5, 200, 201):
            SourceDyeStuffStockBook.objects.bulk_create([
                SourceDyeStuffStockBook(old_book_no=i + 1, old_stuff_id=f'X{i}', old_ware_house_id='13',
                                        old_in_qty=0 if i % 2 else None, old_out_money=-i if i % 3 else None)
                for i in range(previous, size)
            ])
            previous = size
            expected = StringIO(newline='')
            writer = csv.writer(expected)
            for page in range(1, max(1, (size + 199) // 200) + 1):
                data = self.client.get(url, {'page': page, 'page_size': 200}).data['data']
                self.assertEqual(data['count'], size)
                if page == 1:
                    writer.writerow(c['title'] for c in data['columns'])
                for row in data['rows']:
                    writer.writerow(row.get(c['key']) for c in data['columns'])
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(url + 'export/')
            self.assertEqual(response.content, expected.getvalue().encode('utf-8-sig'))
            self.assertIn('erp_source_stock_stuff.csv', response['Content-Disposition'])
            table = SourceDyeStuffStockBook._meta.db_table
            self.assertEqual(sum(table in q['sql'] for q in queries), 1)

    def test_export_respects_department_source_fields_and_archive_access(self):
        from plugins.erp_base.source_models import SourceDyePStuff
        from system.models import ApiWhiteList, Dept, FieldPermission, Menu, MenuButton, MenuField, Role, RoleMenuButtonPermission

        url = '/api/plugins/erp/reports/source_stock_stuff/export/'
        source = '/api/system/erp_warehouse_sourcedyestuffstockbook/'
        dept = Dept.objects.create(name='仓库')
        user = Users.objects.create(username='stuff-report-reader', dept=dept)
        role = Role.objects.create(key='report-scope', name='汇总查询')
        user.role.add(role)
        menu = Menu.objects.create(component_name='erp_warehouse_sourcedyestuffstockbook')
        button = MenuButton.objects.create(menu=menu, value='stuff-scope:list', api=source)
        RoleMenuButtonPermission.objects.create(role=role, menu_button=button, data_range=2)
        ApiWhiteList.objects.create(method=0, url=url)
        SourceDyePStuff.objects.create(old_stuff_id='MAT1', old_name='不可见名称')
        SourceDyeStuffStockBook.objects.create(old_book_no=1, old_stuff_id='MAT1', dept_belong=dept)
        SourceDyeStuffStockBook.objects.create(old_book_no=2, old_stuff_id='MAT2')
        self.client.force_authenticate(user)
        for key in ('old_stuff_id', 'old_ware_house_id', 'old_in_qty', 'old_out_qty',
                    'old_in_money', 'old_out_money', 'old_book_date'):
            field = MenuField.objects.create(menu=menu, model=SourceDyeStuffStockBook._meta.label,
                                             field_name=key, title=key)
            if key == 'old_book_date':
                self.assertEqual(self.client.get(url).status_code, 403)
            FieldPermission.objects.create(role=role, field=field, is_query=True)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8-sig')
        self.assertIn('MAT1', content)
        self.assertNotIn('MAT2', content)
        self.assertNotIn('不可见名称', content)

    def test_interrupted_export_closes_cursor(self):
        if connection.vendor != 'postgresql' or connection.settings_dict.get('DISABLE_SERVER_SIDE_CURSORS'):
            self.skipTest('需要 PostgreSQL 服务端游标')
        SourceDyeStuffStockBook.objects.create(old_book_no=1, old_stuff_id='CHEM')
        with connection.cursor() as cursor:
            cursor.execute('SELECT name FROM pg_cursors')
            before = set(cursor.fetchall())
            with patch('plugins.erp_base.reports.display_rows', side_effect=RuntimeError('interrupted')):
                with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                    self.client.get('/api/plugins/erp/reports/source_stock_stuff/export/')
            cursor.execute('SELECT name FROM pg_cursors')
            self.assertEqual(set(cursor.fetchall()), before)
