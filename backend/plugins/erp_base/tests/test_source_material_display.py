from io import BytesIO

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from openpyxl import load_workbook
from rest_framework.test import APIClient

from types import SimpleNamespace

from plugins.erp_base.source_material_display import MaterialNames
from system.models import ApiWhiteList, FieldPermission, Menu, MenuField, Role, Users
from .test_phase_report_audit import create


class MaterialDisplayTests(TestCase):
    client_class = APIClient
    receipt_url = '/api/system/erp_warehouse_sourcedyegrayindetail/'

    @classmethod
    def setUpTestData(cls):
        cls.actor = Users.objects.create(username='material-display-admin', is_superuser=True)
        create('p_Gray', GrayID='MD00040', NameC='轻网涤纶', FatherGrayID='涤纶')
        cls.receipt = create('GrayInDetail', ReceSheetNo='MD-RECEIPT-1', GrayID='MD00040')

    def setUp(self):
        self.client.force_authenticate(self.actor)

    def test_details_and_excel_share_names_without_changing_templates(self):
        column = 'old_gray_id__display_name'
        second = create('GrayInDetail', ReceSheetNo='MD-RECEIPT-2', GrayID='md00040 ')
        ids = {'id__in': f'{self.receipt.pk},{second.pk}'}
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.receipt_url, ids)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([line[column] for line in response.data['data']], ['轻网涤纶'] * 2)
        self.assertEqual(sum('src_dye_p_gray' in query['sql'] for query in queries), 1)
        self.assertEqual(response.data['data'][0]['material_father_name'], '涤纶')
        detail = self.client.get(f'{self.receipt_url}{self.receipt.pk}/', {'_fields': column})
        self.assertEqual(detail.data['data'][column], '轻网涤纶')
        self.assertNotIn('old_gray_id', detail.data['data'])
        for action in ('export', 'update_template'):
            download = self.client.get(self.receipt_url + action + '/', ids)
            self.assertEqual(download.status_code, 200, getattr(download, 'data', None))
            with BytesIO(b''.join(download.streaming_content)) as output:
                book = load_workbook(output, read_only=True)
                headers, *rows = book['数据'].values
                if action == 'export':
                    self.assertIn('本厂规格名称', headers)
                    self.assertEqual(rows[0][headers.index('本厂规格名称')], '轻网涤纶')
                else:
                    self.assertNotIn('本厂规格名称', headers)
                book.close()

    def test_unreadable_archive_does_not_block_receipt_or_expose_its_name(self):
        actor = Users.objects.create(username='receipt-reader')
        ApiWhiteList.objects.create(method=0, url=self.receipt_url, enable_datasource=False)
        role = Role.objects.create(key='material-display-test', name='物料名称测试岗位')
        actor.role.add(role)
        model = type(self.receipt)._meta.label
        menu, _ = Menu.objects.get_or_create(component_name='erp_warehouse_sourcedyegrayindetail')
        field, _ = MenuField.objects.get_or_create(menu=menu, model=model, field_name='old_gray_id',
                                                 defaults={'title': '本厂规格'})
        FieldPermission.objects.create(role=role, field=field, is_query=True)
        self.client.force_authenticate(actor)
        response = self.client.get(self.receipt_url, {'id': self.receipt.pk})
        self.assertEqual(response.status_code, 200, response.data)
        row = response.data['data'][0]
        self.assertEqual(row['old_gray_id'], 'MD00040')
        self.assertIsNone(row['old_gray_id__display_name'])
        self.assertIsNone(row['material_father_name'])

    def test_same_code_in_other_archive_and_conflicting_old_names(self):
        create('p_Cook', CookID='MD00040', Name='原食材品名', Status=1)
        create('p_Cook', CookID='MD00040 ', Name='另一食材', Status=0)
        create('p_Cook', CookID='MATCH', Name='食材名称', Spec='规格一')
        create('p_Cook', CookID='match ', Name='食材名称', Spec='规格二')
        material = MaterialNames(SimpleNamespace(user=self.actor))
        self.assertEqual(material.names('cook', ['MD00040', 'match']), {'MATCH': '食材名称'})
        self.assertEqual(material.names('gray', ['MD00040']), {'MD00040': '轻网涤纶'})

    def test_customer_original_name_has_precedence_over_archive(self):
        head = create('OrderMain', SheetSeries='ORDER1', CustomerID='C1')
        create('p_Fabric_Cust', FabricID='MD00040', CustomerID='C1', Kind='G', CustFabricName='当前客户对照')
        known = create('OrderColor', SheetSeries='ORDER1', CheckNo='LINE1',
                       ProdID='MD00040', CustFabricName='原单客户品名')
        absent = create('OrderColor', SheetSeries='ORDER1', CheckNo='LINE2', ProdID='MD00040')
        type(known).objects.filter(id__in=[known.pk, absent.pk]).update(source_parent_1=head)
        response = self.client.get('/api/system/erp_sales_sourcedyeordercolor/', {'id__in': f'{known.pk},{absent.pk}'})
        self.assertEqual(response.status_code, 200, response.data)
        lines = {row['id']: row for row in response.data['data']}
        self.assertEqual(lines[known.pk]['old_cust_fabric_name'], '原单客户品名')
        self.assertNotIn('material_customer_name', lines[known.pk])
        self.assertEqual(lines[absent.pk]['material_customer_name'], '当前客户对照')
        self.assertEqual(lines[absent.pk]['material_customer_name_origin'], 'master_current')
