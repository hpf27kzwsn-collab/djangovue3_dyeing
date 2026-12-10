from django.test import TestCase
from rest_framework.test import APIClient

from plugins.erp_base import source_services
from plugins.erp_sales.source_models import SourceDyeOrderColor, SourceDyeOrderMain
from system.field_display import DOCUMENT_MODE, MENU_COMPONENT, ORDER_ENTRY
from system.models import FieldPermission, Menu, MenuField, Role, RoleMenuPermission, Users


ADMIN_URL = '/api/management/page-field-display/'
DETAIL = 'erp_sales_sourcedyeordercolor'


class PageFieldDisplayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Users.objects.create_superuser(username='field-display-admin', password='field-display-test')
        cls.operator = Users.objects.create_user(username='field-display-operator', password='field-display-test')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def settings(self, region='head', enabled=True, fields=None):
        return {'entry': ORDER_ENTRY, 'mode': DOCUMENT_MODE, 'region': region,
                'enabled': enabled, 'required_fields': ['old_remarks'] if fields is None else fields}

    def metadata(self, entity=ORDER_ENTRY, **params):
        response = self.client.get(f'/api/meta/{entity}/', params)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def test_admin_lists_and_saves_only_supported_regions_and_fields(self):
        response = self.client.get(ADMIN_URL)
        self.assertEqual(response.status_code, 200, response.data)
        regions = {row['region']: row for row in response.data['data']}
        for key in ('head', DETAIL):
            self.assertFalse(regions[key]['enabled'])
            self.assertIn('old_remarks', {field['key'] for field in regions[key]['fields']})
        for invalid in (self.settings(region='unregistered'), self.settings(fields=['id']),
                        {**self.settings(), 'mode': 'list'}):
            self.assertEqual(self.client.put(ADMIN_URL, invalid, format='json').status_code, 400)
        response = self.client.put(ADMIN_URL, self.settings(fields=['old_remarks', 'old_remarks']), format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['data']['required_fields'], ['old_remarks'])
        self.client.force_authenticate(self.operator)
        self.assertEqual(self.client.get(ADMIN_URL).status_code, 403)
        self.assertEqual(self.client.put(ADMIN_URL, self.settings(), format='json').status_code, 403)

    def test_metadata_scopes_rules_and_honors_field_query_permission(self):
        for data in (self.settings(enabled=False), self.settings(region=DETAIL)):
            response = self.client.put(ADMIN_URL, data, format='json')
            self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn('field_display', self.metadata())
        self.assertNotIn('field_display', self.metadata(field_display_entry='other-entry'))
        self.assertNotIn('field_display', self.metadata(DETAIL))
        self.assertNotIn('field_display', self.metadata(DETAIL, field_display_entry=ORDER_ENTRY))
        head = self.metadata(field_display_entry=ORDER_ENTRY)['field_display']
        self.assertFalse(head['enabled'])
        self.assertEqual(head['required_fields'], ['old_remarks'])
        detail = self.metadata(DETAIL, field_display_entry=ORDER_ENTRY, field_display_region=DETAIL)['field_display']
        self.assertTrue(detail['enabled'])
        self.assertEqual(detail['required_fields'], ['old_remarks'])

        menu = Menu.objects.create(name='染整订单', component_name=ORDER_ENTRY)
        role = Role.objects.create(name='字段显示测试角色')
        self.operator.role.add(role)
        field = MenuField.objects.create(menu=menu, model=SourceDyeOrderMain._meta.label, field_name='old_remarks')
        FieldPermission.objects.create(role=role, field=field, is_query=False)
        self.client.force_authenticate(self.operator)
        head = self.metadata(field_display_entry=ORDER_ENTRY)['field_display']
        self.assertEqual(head['required_fields'], [])

    def test_config_menu_is_visible_only_to_superusers_even_when_granted(self):
        menu = Menu.objects.create(name='页面字段显示', component_name=MENU_COMPONENT)
        role = Role.objects.create(name='系统设置测试角色', key='field-display-settings')
        self.operator.role.add(role)
        RoleMenuPermission.objects.create(role=role, menu=menu)
        self.assertIn(menu.pk, {item['id'] for item in self.client.get('/api/account/').data['data']['menus']})
        self.client.force_authenticate(self.operator)
        self.assertNotIn(menu.pk, {item['id'] for item in self.client.get('/api/account/').data['data']['menus']})
        self.assertEqual(self.client.get(ADMIN_URL).status_code, 403)

    def test_document_validation_identifies_existing_and_submitted_detail_rows(self):
        order = source_services.write(SourceDyeOrderMain, {'_entry': 'OrderMain', 'old_sheet_series': 'DISPLAY-TEST'}, actor=self.admin)
        row = source_services.write(SourceDyeOrderColor, {'source_parent_1': order}, actor=self.admin)
        url = f'/api/system/{ORDER_ENTRY}/{order.pk}/save_document/'
        for data, location in (
            ({'id': row.pk, 'old_order_qty': 'invalid'}, {'row_id': row.pk}),
            ({'old_order_qty': 'invalid'}, {'submitted_index': 0}),
        ):
            response = self.client.post(url, {'head': {}, 'children': {DETAIL: {'upsert': [data]}}}, format='json')
            self.assertEqual(response.status_code, 400, response.data)
            self.assertIn('old_order_qty', response.data['data'])
            self.assertEqual(response.data['document_location'], {'region': DETAIL, **location})
