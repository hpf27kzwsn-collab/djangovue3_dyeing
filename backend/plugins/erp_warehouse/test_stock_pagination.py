from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from system.models import Menu, MenuButton, Role, RoleMenuButtonPermission, Users
from .source_models import SourceDyeStuffStockBook as Stock
from .stock_pagination import StockPaginator


class StockPageTests(TestCase):
    url = '/api/system/erp_warehouse_sourcedyestuffstockbook/'
    client_class = APIClient

    @classmethod
    def setUpTestData(cls):
        cls.admin = Users.objects.create(username='stock-admin', is_superuser=True)
        cls.reader = Users.objects.create(username='stock-reader')
        Stock.objects.bulk_create([
            Stock(old_book_no=i, old_stuff_id='A', creator=cls.reader if i % 2 else cls.admin)
            for i in range(1, 10)
        ])

    def setUp(self):
        self.client.force_authenticate(self.admin)

    def compare(self, expected, **params):
        with patch('plugins.erp_warehouse.stock_pagination.DEEP_OFFSET', 4), CaptureQueriesContext(connection) as sql:
            response = self.client.get(self.url, params)
        optimized = any(' IN (SELECT' in q['sql'] and ' OFFSET ' in q['sql'] for q in sql)
        self.assertEqual(optimized, expected and connection.vendor == 'postgresql', params)
        original = self.client.get(self.url, params)
        self.assertEqual((response.status_code, response.content), (original.status_code, original.content))
        return response

    def test_threshold_adjacent_pages_and_cap(self):
        ids = []
        for page in range(1, 6):
            result = self.compare(page >= 3, page=page, limit=2, _fields='id,old_book_no')
            self.assertEqual(result.status_code, 200)
            ids.extend(row['id'] for row in result.data['data'])
        self.assertEqual(ids, list(Stock.objects.order_by('-id').values_list('id', flat=True)))
        self.assertEqual(self.compare(False, page=6, limit=2).status_code, 404)
        self.assertEqual(self.compare(False, limit=500).data['limit'], 200)
        Stock.objects.all().delete()
        self.assertEqual(self.compare(False, page=1).data['total'], 0)

    def test_filter_ordering_and_unrecognized_parameters_never_opt_in(self):
        for params in ({'ordering': '-id'}, {'ordering': 'old_stuff_id'}, {'ordering': '-old_stuff_id'},
                       {'query': '{id}'}, {'_foundation': 'unknown'}, {'search': 'A'},
                       {'old_book_date__gte': '2000-01-01T00:00:00Z'}, {'old_stuff_id': 'A'}):
            with self.subTest(params=params):
                self.compare(False, page=3, limit=2, **params)
        qs = Stock.objects.order_by('-id')
        with patch('plugins.erp_warehouse.stock_pagination.DEEP_OFFSET', 4):
            for query in (qs.distinct(), qs.reverse(), qs.filter(old_stuff_id='A'), qs.order_by('id')):
                self.assertTrue(StockPaginator(query, 2).page(3).object_list.query.is_sliced)
            with patch.object(connection, 'vendor', 'other'):
                self.assertTrue(StockPaginator(qs, 2).page(3).object_list.query.is_sliced)

    def test_data_scope_before_pagination(self):
        self.client.force_authenticate(self.reader)
        self.assertEqual(self.compare(False, page=3, limit=2).status_code, 403)
        role = Role.objects.create(key='stock-scope', name='流水范围')
        self.reader.role.add(role)
        menu = Menu.objects.create(component_name='erp_warehouse_sourcedyestuffstockbook')
        button = MenuButton.objects.create(menu=menu, value='stock-scope:list', api=self.url, method=0)
        grant = RoleMenuButtonPermission.objects.create(role=role, menu_button=button, data_range=0)
        self.assertEqual(self.compare(False, page=3, limit=2).data['total'], 5)
        grant.data_range = 3
        grant.save()
        self.assertEqual(self.compare(True, page=3, limit=2).data['total'], 9)
