from datetime import datetime
from io import BytesIO

from django.apps import apps
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook

from plugins.erp_base import source_services
from plugins.erp_base.source_excel_history import columns
from plugins.erp_base.tests.source_fixtures import historical_batch

from .automatic import after_business, after_import
from .models import AccountingPeriod, AccountPeriodBalance, Voucher
from .test_period_end import PeriodChainCase


class AutomaticVoucherTests(PeriodChainCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.material = cls.partner('material', 'AUTO-ARTICLE')
        apps.get_model('erp_base.SourceDyePArticle').objects.create(
            old_article_id=cls.material.code, old_name='测试机物料', old_unit='件',
        )

    def receipt(self, number):
        return self.receipt_source('article-in', number, old_article_id=self.material.code, old_detail_no=number + '-1')

    def upload_original(self, label, values, status=200):
        model = apps.get_model(label)
        output = BytesIO()
        book = Workbook()
        sheet = book.active
        sheet.title = '数据'
        known = [column for column in columns(model) if column['key'] in values]
        sheet.append([column['title'] for column in known])
        sheet.append([values[column['key']] for column in known])
        settings = book.create_sheet('导入设置')
        settings.append(['配置', '值'])
        settings.append(['导入方式', '原值导入'])
        settings.append(['资料批次号', 'auto-voucher-integration'])
        book.save(output)
        self.client.force_authenticate(self.maker)
        path = '/api/system/' + model._meta.label_lower.replace('.', '_') + '/import/'
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(path, {'file': SimpleUploadedFile('原值.xlsx', output.getvalue())}, format='multipart')
        self.assertEqual(response.status_code, status, response.data)

    def test_original_excel_posts_only_after_linked_tables_commit(self):
        number = 'ARTICLE-XLSX'
        self.upload_original('erp_warehouse.SourceDyeArticleIn', {
            'old_sheet_series': number, 'old_sheet_no': number, 'old_sheet_date': datetime(2026, 1, 10, 9),
            'old_supplier_id': self.supplier.code, 'old_right_status': 10, 'old_sheet_kind': 11,
        })
        self.upload_original('erp_warehouse.SourceDyeArticleInDetail', {
            'old_sheet_series': number, 'old_detail_no': number + '-1', 'old_article_id': self.material.code,
            'old_in_qty': '10', 'old_amount': '150.00',
        })
        self.assertFalse(Voucher.objects.filter(book=self.book).exists())
        ledger = {'old_book_no': 9000001, 'old_sheet_series': number, 'old_detail_no': number + '-1',
                  'old_book_kind': 11, 'old_in_qty': '10'}
        self.upload_original('erp_warehouse.SourceDyeArticleStockBook', ledger)
        self.upload_original('erp_warehouse.SourceDyeArticleStockBook', ledger, status=400)
        voucher = Voucher.objects.get(book=self.book, generation_rows__source_number=number)
        self.assertEqual(voucher.status, Voucher.Status.DRAFT)
        self.assertEqual(sum(voucher.lines.values_list('debit', flat=True)), 150)

    def test_monthly_confirmation_only_generates_selected_delivery(self):
        from .automatic_facts import confirm_delivery
        from .source_adapters import SOURCES

        self.end('cost-config', settings={'methods': {'stuff': 'monthly'}})
        head = self.head('delivery', 'CONF', old_sheet_kind=22)
        rows = []
        for number in ('C1', 'C2'):
            line = apps.get_model(SOURCES['delivery'].detail).objects.create(
                source_parent_1=head, old_sheet_series='CONF', old_weight_qty=10, old_detail_no=number)
            self.stock('delivery', head, old_detail_no=number, old_customer_id=self.customer.code,
                       old_out_weight_qty=10)
            rows.append(line)
        evidence = dict(net=100, tax=13, confirmed_at=self.source_day, trade='processing')
        self.book.auto_voucher = False
        self.book.save()
        confirm_delivery(rows[0], self.maker, reference='C1', **evidence)
        self.book.auto_voucher = True
        self.book.save()
        with self.captureOnCommitCallbacks(execute=True):
            after_business([head], self.maker)
        self.assertFalse(Voucher.objects.filter(book=self.book).exists())
        result = confirm_delivery(rows[1], self.maker, reference='C2', **evidence)
        self.assertIn('已生成凭证草稿', result['voucher_message'])
        draft = Voucher.objects.get(book=self.book)
        self.assertEqual(draft.status, Voucher.Status.DRAFT)
        self.assertEqual(draft.generation_rows.get().source_line_pk, rows[1].pk)

    def test_switch_default_manual_generation_and_automatic_draft(self):
        self.assertTrue(self.call('settings/', method='get')['book']['auto_voucher'])
        self.call('settings/', {'auto_voucher': False}, method='put')
        paused = self.receipt('AUTO-PAUSED')
        with self.captureOnCommitCallbacks(execute=True):
            after_business([paused.source_parent_1], self.maker)
        self.assertFalse(Voucher.objects.filter(book=self.book).exists())
        manual = self.make('article-in', self.item(self.supplier, 'AUTO-PAUSED', source_id=paused.pk, net='1000.00', tax='0'))
        self.call('settings/', {'auto_voucher': True}, method='put')
        line = self.receipt('AUTO-ACTIVE')
        with self.captureOnCommitCallbacks(execute=True):
            after_business([line.source_parent_1], self.maker)
            after_business([line.source_parent_1], self.maker)
        draft = Voucher.objects.get(book=self.book, generation_rows__source_line_pk=line.pk,
                                    generation_rows__rule__code='article-in')
        self.assertEqual(draft.status, Voucher.Status.DRAFT)
        self.assertEqual(sum(draft.lines.values_list('debit', flat=True)), 1000)
        self.assertEqual(Voucher.objects.filter(book=self.book).count(), 2)
        self.assertEqual(Voucher.objects.get(pk=manual['id']).status, Voucher.Status.DRAFT)
        self.assertFalse(AccountPeriodBalance.objects.filter(book=self.book).exists())

    def test_live_receipt_from_normal_business_save_generates_a_draft(self):
        head_model = apps.get_model('erp_warehouse.SourceDyeArticleIn')
        child_model = apps.get_model('erp_warehouse.SourceDyeArticleInDetail')
        head = source_services.write(head_model, {
            '_entry': 'ArticleIn', 'old_supplier_id': self.supplier.code,
            'old_sheet_kind': 11, 'old_sheet_date': self.source_day,
        }, actor=self.maker)
        self.assertFalse(Voucher.objects.filter(book=self.book).exists())
        with self.captureOnCommitCallbacks(execute=True):
            line = source_services.write(child_model, {
                'source_parent_1': head, 'old_article_id': self.material.code, 'old_in_qty': 10, 'old_price': 15,
            }, actor=self.maker)
            if not apps.get_model('erp_warehouse.SourceDyeArticleStockBook').objects.filter(
                old_sheet_series=head.old_sheet_series,
            ).exists():
                source_services.approve(head, self.maker)
        voucher = Voucher.objects.get(book=self.book, generation_rows__source_line_pk=line.pk)
        self.assertEqual(voucher.status, Voucher.Status.DRAFT)
        self.assertEqual(sum(voucher.lines.values_list('debit', flat=True)), 150)

    def test_priced_purchase_foreign_receipt_and_return_use_local_currency(self):
        from decimal import Decimal
        from plugins.erp_purchase.models import PurchasePrice, SourceDyeArticlePurMain, SourceDyePurDetail
        from plugins.erp_base.source_purchase_flow import receive_material, return_purchase
        from .models import VoucherGenerationLog

        material = apps.get_model('erp_base.SourceDyePArticle').objects.get(old_article_id=self.material.code)
        apps.get_model('erp_base.SourceDyePCustomer').objects.get_or_create(
            old_customer_id=self.supplier.code, defaults={'old_cust_kind_id': '1'},
        )
        PurchasePrice.objects.create(archive_type='article', archive_id=material.pk, supplier_id=self.supplier.code,
                                     currency='USD', unit_group='件', quote_unit='件', price=Decimal('2'),
                                     effective_date=self.source_day.date())
        order = source_services.write(SourceDyeArticlePurMain, {
            '_entry': 'ArticlePurMain', 'old_sheet_series': 'AUTO-PRICED-PO', 'old_sheet_date': self.source_day,
            'supplier_id': self.supplier.code, 'old_currency_id': 'USD', 'old_exchange_rate': Decimal('7.125'),
        }, actor=self.maker)
        line = source_services.write(SourceDyePurDetail, {
            '_entry': 'ArticlePurDetail', 'source_parent_1': order, 'old_detail_no': 'AUTO-PRICED-PO-D',
            'old_article_id': self.material.code, 'pricing_unit': '件', 'old_qty': Decimal('10'),
        }, actor=self.maker)
        source_services.approve(order, self.maker)
        with self.captureOnCommitCallbacks(execute=True):
            head = receive_material(line, self.maker, 'ArticleIn', Decimal('10'), 'W', None, 11, self.source_day, '核价入库')
            receipt = apps.get_model('erp_warehouse.SourceDyeArticleInDetail').objects.get(source_parent_1=head)
            if not apps.get_model('erp_warehouse.SourceDyeArticleStockBook').objects.filter(
                old_sheet_series=head.old_sheet_series,
            ).exists():
                source_services.approve(head, self.maker)
        origin = VoucherGenerationLog.objects.get(rule__code='article-in', source_line_pk=receipt.pk)
        self.assertEqual(origin.allocated_amount, Decimal('142.50'))
        with self.captureOnCommitCallbacks(execute=True):
            returned = return_purchase(receipt, self.maker, Decimal('4'), 'W', None, self.source_day, '部分退货')
            if not apps.get_model('erp_warehouse.SourceDyeArticleStockBook').objects.filter(
                old_sheet_series=returned.old_sheet_series,
            ).exists():
                source_services.approve(returned, self.maker)
        reversal = VoucherGenerationLog.objects.get(rule__code='purchase-return', source_pk=returned.pk)
        self.assertEqual(reversal.allocated_amount, Decimal('57.00'))

    def test_stuff_and_own_fabric_receipts_use_the_relevant_account_and_material(self):
        dye = self.partner('material', 'AUTO-DYE')
        apps.get_model('erp_base.SourceDyePStuff').objects.create(
            old_stuff_id=dye.code, old_name='测试染化料', old_stock_unit='K',
        )
        stuff = self.receipt_source('stuff-in', 'AUTO-STUFF', old_stuff_id=dye.code)
        purchase = apps.get_model('erp_purchase.SourceDyeFabricPurMain').objects.create(
            old_sheet_series='AUTO-PUR-FABRIC', old_sheet_no='AUTO-PUR-FABRIC',
            old_supplier_id=self.supplier.code, old_right_status=10,
        )
        cloth = self.partner('material', 'AUTO-CLOTH')
        apps.get_model('erp_base.SourceDyePGray').objects.create(old_gray_id=cloth.code, old_name_c='测试坯料')
        fabric = self.receipt_source('fabric-in', 'AUTO-FABRIC', old_purchase_orders=purchase.old_sheet_no,
                                     old_gray_id=cloth.code)
        type(fabric.source_parent_1).objects.filter(pk=fabric.source_parent_1_id).update(old_stock_unit=1)
        with self.captureOnCommitCallbacks(execute=True):
            after_business([stuff.source_parent_1, fabric.source_parent_1], self.maker)
        for record, rule, account, material in (
            (stuff, 'stuff-in', '140302', dye), (fabric, 'fabric-in', '140301', cloth),
        ):
            voucher = Voucher.objects.get(book=self.book, generation_rows__source_line_pk=record.pk,
                                          generation_rows__rule__code=rule)
            entry = voucher.lines.get(debit__gt=0)
            self.assertEqual((entry.account.code, entry.quantity), (account, 100))
            self.assertEqual(voucher.generation_rows.get().material_id, material.pk)

    def test_historical_batch_waits_for_stock_and_can_coexist_with_opening(self):
        line = self.receipt('AUTO-HISTORY')
        head = line.source_parent_1
        batch = historical_batch()
        head.source_batch = batch
        head.save(update_fields=['source_batch'])
        line.source_batch = batch
        line.save(update_fields=['source_batch'])
        model = apps.get_model('erp_warehouse.SourceDyeArticleStockBook')
        model.objects.filter(old_sheet_series=head.old_sheet_series).delete()
        with self.captureOnCommitCallbacks(execute=True):
            after_import(type(line), batch, self.maker)
        self.assertFalse(Voucher.objects.filter(book=self.book).exists())
        self.stock('article-in', head, source_batch=batch, old_detail_no=line.old_detail_no, old_in_qty=line.old_in_qty)
        with self.captureOnCommitCallbacks(execute=True):
            after_import(model, batch, self.maker)
        draft = Voucher.objects.get(book=self.book, generation_rows__source_line_pk=line.pk)
        self.assertFalse(draft.is_history_reference)
        february, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2026, month=2)
        self.end('opening', period=february, trial=False, rows=[
            {'account': self.account('1601').pk, 'prior_debit': '100.00'},
            {'account': self.account('4001').pk, 'prior_credit': '100.00'},
        ])
        draft.refresh_from_db()
        self.assertTrue(draft.is_history_reference)
        self.call(f'vouchers/{draft.pk}/audit/', {}, status=400, user=self.reviewer)
        self.assertFalse(Voucher.objects.filter(book=self.book, is_opening=True, is_history_reference=True).exists())

    def test_missing_amount_stays_pending_with_specific_reason(self):
        line = self.receipt('AUTO-MISSING')
        line.old_amount = None
        line.save(update_fields=['old_amount'])
        with self.captureOnCommitCallbacks(execute=True):
            after_business([line.source_parent_1], self.maker)
        self.assertFalse(Voucher.objects.filter(book=self.book).exists())
        rows = self.call('pending-documents/', {'rule': 'article-in', 'search': 'AUTO-MISSING'}, method='get')
        self.assertIn('不含税金额', rows[0]['pending_reason'])
