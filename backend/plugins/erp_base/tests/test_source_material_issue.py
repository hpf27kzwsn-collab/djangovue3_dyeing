from decimal import Decimal
from datetime import timedelta
from django.apps import apps
from django.test import TestCase, override_settings
from django.utils import timezone
from django.core.exceptions import ValidationError
from system.models import Users
from plugins.erp_base import source_services as services
from plugins.erp_base.source_material_issue import issue
from plugins.erp_base.source_context import SourceDocumentContext


class OriginalMaterialIssueTests(TestCase):
    def setUp(self):
        self.actor = Users.objects.create_superuser(username='original-material-issue', password='test-password')
        material = apps.get_model('erp_base.SourceDyePStuff')
        self.material = material.objects.create(old_stuff_id='S1', old_price=30, old_wof=2)
        material.objects.create(old_stuff_id='S2', old_price=40, old_wof=1)
        ledger = apps.get_model('erp_warehouse.SourceDyeStuffStockBook')
        for index, (code, warehouse, quantity, amount) in enumerate([
            ('S1', '13', 1, 2), ('S1', '13', 1, 4), ('S1', '12', 1, 40), ('S2', '13', 2, 8),
        ], 1):
            ledger.objects.create(old_book_no=index, old_book_date=timezone.now(), old_ware_house_id=warehouse,
                                  old_stuff_id=code, old_in_qty=quantity, old_in_money=amount)
        self.weight = services.write(apps.get_model('erp_production.SourceDyeStuffWeight'),
            {'_entry': 'NormalStuffWeight', 'old_sheet_series': 'WEIGHT-1', 'old_sheet_no': 'WEIGHT-1',
             'old_job_sheet_no': 'JOB-1'}, actor=self.actor)
        self.phase = services.write(apps.get_model('erp_production.SourceDyeStuffWeightPhase'),
            {'source_parent_1': self.weight, 'old_phase_no': 1}, actor=self.actor)
        detail = apps.get_model('erp_production.SourceDyeStuffWeightDetail')
        self.measured = services.write(detail, {'source_parent_1': self.phase, 'old_stuff_no': 1,
            'old_stuff_id': 'S1', 'old_need_qty': 1000, 'old_real_qty': 0, 'old_weight_unit': 'G'}, actor=self.actor)
        self.planned = services.write(detail, {'source_parent_1': self.phase, 'old_stuff_no': 2,
            'old_stuff_id': 'S2', 'old_need_qty': 2, 'old_real_qty': 0, 'old_weight_unit': 'K'}, actor=self.actor)
        # 领料用例的已称量来源夹具；旧NormalStuffWeight页面称量后禁止编辑。
        self.measured.old_real_qty=500;self.measured.save(update_fields=['old_real_qty'])

    def execute(self):
        return issue(self.weight, self.actor, timezone.now(), 'weighing_finished', '原称量完成记录 W-1')

    @override_settings(ERP_FINANCE_BOOK='QA-WEIGH')
    def test_monthly_weighing_pending_then_once_without_price(self):
        from plugins.erp_finance.models import AccountBook,InventoryMode
        from plugins.erp_finance.book_scope import active_code
        book = AccountBook.objects.create(code=active_code(), name='称料测试')
        InventoryMode.objects.create(book=book, start=timezone.localdate().replace(day=1))
        self.execute()
        self.assertFalse(apps.get_model('erp_warehouse.SourceDyeStuffOut').objects.exists())
        context=SourceDocumentContext.objects.get(entity=self.weight._meta.label,object_id=self.weight.pk)
        self.assertIn('pending_weight',context.effects)
        self.planned.old_real_qty=2
        self.planned.save(update_fields=['old_real_qty'])
        self.execute()
        self.execute()
        self.assertEqual(apps.get_model('erp_warehouse.SourceDyeStuffOut').objects.count(),1)
        ledger=apps.get_model('erp_warehouse.SourceDyeStuffStockBook').objects.filter(old_out_qty__gt=0)
        self.assertEqual(sorted(ledger.values_list('old_out_qty',flat=True)),[Decimal('0.25'),2])
        self.assertFalse(ledger.filter(old_out_money__isnull=False).exists())

    def test_automatic_issue_and_allot_ignore_opening_lot_buckets(self):
        from plugins.erp_warehouse.models import InventoryCount, InventoryCountLine

        now = timezone.now()
        opening = InventoryCount.objects.create(
            number='DYE-LOT-OPENING', kind=InventoryCount.Kind.OPENING, status=InventoryCount.Status.CONFIRMED,
            family='stuff', warehouse='13', baseline_at=now - timedelta(minutes=1),
        )
        for stuff, lot, quantity in [('S1', 'A', '2'), ('S1', 'B', '2'), ('S2', 'C', '5')]:
            InventoryCountLine.objects.create(document=opening, dimensions={'StuffID': stuff, 'LotNo': lot},
                                              book={}, actual={'Qty': quantity})
        self.execute()
        ledger = apps.get_model('erp_warehouse.SourceDyeStuffStockBook')
        out = apps.get_model('erp_warehouse.SourceDyeStuffOut').objects.get()
        self.assertTrue(all(not row.old_lot_no for row in ledger.objects.filter(old_sheet_series=out.old_sheet_series)))
        allot = services.write(apps.get_model('erp_warehouse.SourceDyeStuffAllot'), {
            '_entry': 'StuffAllot', 'old_ware_house_id': '13', 'old_to_ware_house_id': '12',
            'old_sheet_date': timezone.now(),
        }, actor=self.actor)
        services.write(apps.get_model('erp_warehouse.SourceDyeStuffAllotDetail'), {
            'source_parent_1': allot, 'old_stuff_id': 'S2', 'old_qty': 1, 'old_price': 2,
        }, actor=self.actor)
        services.approve(allot, self.actor)
        moved_out = ledger.objects.get(old_ware_house_id='13', old_book_kind=24, old_stuff_id='S2')
        self.assertFalse(moved_out.old_lot_no)
        self.assertEqual(moved_out.old_out_qty, 1)

    def test_material_issue_preserves_plan_and_measured_and_posts_adopted_quantity_once(self):
        self.execute()
        out = apps.get_model('erp_warehouse.SourceDyeStuffOut').objects.get()
        self.assertEqual(out.old_sheet_kind, 21)
        self.assertEqual(out.old_ware_house_id, '13')
        self.assertEqual(out.old_dept_id, '08')
        rows = apps.get_model('erp_warehouse.SourceDyeStuffOutDetail').objects
        measured = rows.get(old_stuff_id='S1'); planned = rows.get(old_stuff_id='S2')
        self.assertEqual(measured.old_qty, Decimal('0.25'))
        self.assertEqual(measured.old_amount, Decimal('0.75'))
        self.assertIsNone(measured.old_in_detail_no)
        self.assertEqual(measured.old_stuff_no, 1)
        self.assertEqual(planned.old_qty, 2)
        self.assertEqual(planned.old_amount, 8)
        self.material.refresh_from_db()
        self.assertEqual(self.material.old_price, 30)
        self.assertEqual(type(self.material).objects.get(old_stuff_id='S2').old_price, 40)
        self.measured.refresh_from_db(); self.planned.refresh_from_db()
        self.assertEqual(self.measured.old_need_qty, 1000)
        self.assertEqual(self.measured.old_real_qty, 500)
        self.assertEqual(self.planned.old_real_qty, 0)
        self.execute()
        self.assertEqual(type(out).objects.count(), 1)
        ledger = apps.get_model('erp_warehouse.SourceDyeStuffStockBook')
        self.assertEqual(ledger.objects.filter(old_sheet_series=out.old_sheet_series).count(), 2)
        context = SourceDocumentContext.objects.get(entity=self.weight._meta.label, object_id=self.weight.pk)
        self.assertEqual([row['basis'] for row in context.effects['material_issue']['rows']], ['RealQty', 'NeedQty'])

    def test_unpriced_stock_preserves_physical_quantity(self):
        ledger = apps.get_model('erp_warehouse.SourceDyeStuffStockBook')
        ledger.objects.filter(old_stuff_id='S1', old_ware_house_id='13').update(old_in_money=None)

        self.execute()

        move = ledger.objects.get(old_stuff_id='S1', old_out_qty=Decimal('0.25'))
        self.assertIsNone(move.old_price)
        self.assertIsNone(move.old_out_money)
        context = SourceDocumentContext.objects.get(entity=self.weight._meta.label, object_id=self.weight.pk)
        self.assertEqual(context.effects['material_issue']['rows'][0]['valuation']['method'], 'pending')

    def test_zero_wof_rolls_back_automatic_issue_without_discarding_source(self):
        self.material.old_wof = 0; self.material.save(update_fields=['old_wof'])
        with self.assertRaisesMessage(ValidationError, '原WOF为0'):
            self.execute()
        self.assertFalse(apps.get_model('erp_warehouse.SourceDyeStuffOut').objects.exists())
        self.assertTrue(type(self.measured).objects.filter(pk=self.measured.pk).exists())

    def test_negative_quantity_is_saved_and_explicitly_reported_as_not_auto_generated(self):
        self.measured.old_real_qty=-500;self.measured.save(update_fields=['old_real_qty'])
        self.execute()
        self.measured.refresh_from_db(); self.assertEqual(self.measured.old_real_qty, -500)
        context = SourceDocumentContext.objects.get(entity=self.weight._meta.label, object_id=self.weight.pk)
        self.assertEqual(context.effects['material_issue']['not_generated'][0]['source_id'], self.measured.pk)
        self.assertEqual(apps.get_model('erp_warehouse.SourceDyeStuffOutDetail').objects.count(), 1)
