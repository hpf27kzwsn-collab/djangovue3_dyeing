from decimal import Decimal
from unittest.mock import patch

from django.db import transaction
from django.test import TestCase

from plugins.erp_base import source_services as services, source_stuff_prices as prices
from plugins.erp_base.document_services import save_document
from plugins.erp_base.models import BusinessAction
from plugins.erp_base.source_context import SourceDocumentContext
from plugins.erp_base.source_phase3_operations import model
from plugins.erp_base.source_phase3_triggers import latest_stuff_price
from system.models import Users

from .test_phase_report_audit import at, create


class StuffPriceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = Users.objects.create_superuser(username='price-tests', password=None)

    def test_bulk_codes_activity_positive_date_and_ties(self):
        create('StuffIn', SheetSeries='a ', SheetKind=13, SheetDate=at(2))
        create('StuffIn', SheetSeries='b', SheetKind=13, SheetDate=at(2))
        create('StuffIn', SheetSeries='bad', SheetKind=11, SheetDate=at(4))
        create('StuffIn', SheetSeries='next', SheetKind=13, SheetDate=at(3))
        create('StuffIn', SheetSeries='none', SheetKind=13, SheetDate=None)
        cancelled = create('StuffIn', SheetSeries='cancel', SheetKind=13, SheetDate=at(4))
        for series, price in [('B ', 2), ('b', 3), ('A', 9), ('next', -3), ('bad', 10),
                              ('none', 11), ('cancel', 15), (None, 99)]:
            create('StuffInDetail', SheetSeries=series, StuffID='X ', Price=price)
        create('StuffInDetail', SheetSeries='none', StuffID='Y', Price=4)
        create('StuffInDetail', SheetSeries='next', StuffID='Y', Price=5)
        hidden = create('StuffInDetail', SheetSeries='next', StuffID='X', Price=7)
        for item in (hidden, cancelled):
            SourceDocumentContext.objects.create(entity=item._meta.label, object_id=item.pk,
                entry_name='test', effects={'chain_cancelled': {'active': True}})
        with self.assertNumQueries(1):
            self.assertEqual(prices.latest_stuff_prices(['x', 'x ', None, 'Y', 'missing']), {'X': 3, 'Y': 5})
        self.assertEqual(prices.latest_stuff_prices(['Y'], as_of=at(2)), {})
        self.assertEqual(latest_stuff_price('x', positive=False), -3)
        create('StuffIn', SheetSeries='A', SheetKind=13, SheetDate=at(2))
        self.assertEqual(latest_stuff_price('x'), 9)
        with self.assertNumQueries(0):
            self.assertIsNone(latest_stuff_price(None))

    def document(self):
        return services.write(model('StuffIn'), {'_entry': 'StuffIn', 'old_sheet_kind': 13,
                                                'old_ware_house_id': '13'}, actor=self.actor)

    def add_line(self, head, number, code, price):
        return services.write(model('StuffInDetail'), {'source_parent_1': head, 'old_detail_no': number,
            'old_stuff_id': code, 'old_price': price, 'old_qty': 1, 'old_amount': price}, actor=self.actor)

    def test_changed_material_delete_latest_and_clear_last_automatic_price(self):
        a = create('p_Stuff', StuffID='A')
        b = create('p_Stuff', StuffID='B')
        first = self.document()
        self.add_line(first, 'ONE', 'a ', 3)
        second = self.document()
        line = self.add_line(second, 'TWO', 'A', 5)
        a.refresh_from_db()
        self.assertEqual(a.old_price, 5)
        services.write(type(line), {'old_stuff_id': 'B'}, line, self.actor)
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.old_price, b.old_price), (3, 5))
        services.delete_documents(type(second).objects.filter(pk=second.pk), self.actor)
        b.refresh_from_db()
        self.assertIsNone(b.old_price)
        a.old_price = Decimal('37')
        a.save(update_fields=['old_price'])
        services.delete_documents(type(first).objects.filter(pk=first.pk), self.actor)
        a.refresh_from_db()
        self.assertEqual(a.old_price, 37)

    def test_one_refresh_for_document_and_transaction_rollback(self):
        head = self.document()
        material = create('p_Stuff', StuffID='D')
        lines = [{'instance': None, 'data': {'old_detail_no': f'D-{i}', 'old_stuff_id': 'D',
                 'old_price': i, 'old_amount': i, 'old_qty': 1}} for i in (2, 3, 4)]
        with patch.object(prices, 'latest_stuff_prices', wraps=prices.latest_stuff_prices) as lookup:
            save_document(head, self.actor, {}, {model('StuffInDetail'): {'upsert': lines, 'delete': []}})
            self.assertEqual(lookup.call_count, 1)
        material.refresh_from_db()
        self.assertEqual(material.old_price, 4)
        self.assertEqual(BusinessAction.objects.filter(entity=material._meta.label, object_id=material.pk,
                                                      action='original_warehouse_trigger').count(), 1)
        with self.assertRaises(RuntimeError), transaction.atomic():
            self.add_line(head, 'EXTRA', 'D', 9)
            raise RuntimeError('abort')
        material.refresh_from_db()
        self.assertEqual(material.old_price, 4)
        self.assertEqual(model('StuffStockBook').objects.count(), 3)

    def test_manual_override_survives_with_older_purchase_candidate(self):
        material = create('p_Stuff', StuffID='P')
        self.add_line(self.document(), 'P-1', 'P', 6)
        head = self.document()
        self.add_line(head, 'P-2', 'P', 10)
        material.old_price = Decimal('23')
        material.save(update_fields=['old_price'])
        services.delete_documents(type(head).objects.filter(pk=head.pk), self.actor)
        material.refresh_from_db()
        self.assertEqual(material.old_price, 23)

    def test_non_purchase_does_not_refresh_or_replace_manual_price(self):
        item = create('p_Stuff', StuffID='X', Price=42)
        create('StuffIn', SheetSeries='P', SheetKind=13)
        create('StuffInDetail', SheetSeries='P', StuffID='X', Price=7)
        head = services.write(model('StuffOut'), {'_entry': 'StuffOut', 'old_sheet_kind': 22,
                                                 'old_ware_house_id': '13'}, actor=self.actor)
        with patch.object(prices, 'latest_stuff_prices') as lookup:
            services.write(model('StuffOutDetail'), {'source_parent_1': head, 'old_detail_no': 'O-1',
                           'old_stuff_id': 'X', 'old_qty': 1, 'old_price': 3}, actor=self.actor)
            lookup.assert_not_called()
        item.refresh_from_db()
        self.assertEqual(item.old_price, 42)

    def test_small_receipt_keeps_its_own_last_price_and_duplicate_candidates(self):
        from plugins.erp_base.source_phase6_hooks import saved
        head = create('StuffIn', SheetSeries='SM', SheetKind=11)
        SourceDocumentContext.objects.create(entity=head._meta.label, object_id=head.pk, entry_name='SmallStuffIn')
        for code in ('X', 'x '):
            create('p_Stuff', StuffID=code, Price=12)
        for price in (15, 18, 0):
            create('StuffInDetail', SheetSeries='SM', StuffID='X', Price=price)
        saved(head, self.actor)
        for item in model('p_Stuff').objects.all():
            self.assertEqual((item.old_last_price, item.old_price), (12, 18))
        self.assertEqual(BusinessAction.objects.filter(action='entry_price_candidates').count(), 2)
