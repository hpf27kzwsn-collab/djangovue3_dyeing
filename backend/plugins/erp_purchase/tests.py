from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import load_workbook
from rest_framework.test import APIClient

from plugins.erp_base import source_services as documents
from plugins.erp_base.source_models import SourceDyePArticle, SourceDyePCook, SourceDyePCustomer, SourceDyePGray, SourceDyePStuff
from plugins.erp_base.source_purchase_flow import receive, receive_material, return_purchase, return_raw_purchase
from plugins.erp_finance.models import AccountBook
from plugins.erp_finance.source_adapters import pending_rows
from plugins.erp_warehouse.source_models import (
    SourceDyeArticleInDetail, SourceDyeArticleStockBook, SourceDyeCookInDetail, SourceDyeGrayInDetail,
)
from system.models import Users

from . import pricing
from .models import (PurchasePrice, SourceDyeArticlePurDetail, SourceDyeArticlePurMain, SourceDyeFabricPurDetail, SourceDyeFabricPurMain,
                     SourceDyePurDetail, SourceDyePurMain, SourceDyeStuffPurDetail, SourceDyeStuffPurMain)


class PurchasePricingTests(TestCase):
    def setUp(self):
        self.actor = Users.objects.create(username='purchase-pricing-test', is_superuser=True)
        self.client = APIClient()
        self.client.force_authenticate(self.actor)
        self.day = timezone.make_aware(datetime(2026, 12, 10, 10))
        self.gray = SourceDyePGray.objects.create(old_gray_id='ZZ-PR-G', old_name_c='试用坯纱', old_stock_unit=1)
        self.vendor = SourceDyePCustomer.objects.create(old_customer_id='ZZ-PR-S', old_cust_kind_id='1')
        self.prices = '/api/system/erp_purchase_purchaseprice/'
        self.lines = '/api/system/erp_purchase_sourcedyepurdetail/'

    def quote(self, price, *, supplier=None, unit='kg', day=date(2026, 12, 1), expires=None, archive='fabric', material=None,
              currency='CNY'):
        return PurchasePrice.objects.create(
            supplier_id=supplier, archive_type=archive, archive_id=(material or self.gray).pk, currency=currency,
            quote_unit=unit, unit_group=pricing.group(unit), price=Decimal(price), effective_date=day, expires_on=expires,
        )

    def order(self, supplier=None, **updates):
        return documents.write(SourceDyePurMain, {
            '_entry': 'PurMain', 'old_sheet_series': 'ZZ-PR-ORDER', 'old_sheet_date': self.day,
            'old_supplier_id': supplier, **updates,
        }, actor=self.actor)

    def line(self, head, unit='kg', qty='500', **updates):
        return documents.write(SourceDyePurDetail, {
            'source_parent_2': head, 'old_detail_no': 'ZZ-PR-LINE', 'old_gray_id': self.gray.old_gray_id,
            'old_qty': Decimal(qty), 'pricing_unit': unit, **updates,
        }, actor=self.actor)

    def test_page_summary_matches_individual_amounts_and_excludes_cancelled(self):
        from plugins.erp_base.source_context import SourceDocumentContext

        for table, (_, children) in pricing.HEADS.items():
            model = pricing.purchase_model(table)
            with self.subTest(table=table):
                heads = [model.objects.create(old_sheet_series=f'PAGE-{i}') for i in range(4)]
                for child, field in children:
                    for index, amount in enumerate([None, 0, -3, 3, 77]):
                        line = pricing.purchase_model(child).objects.create(
                            **{field: heads[0 if index else 1]}, old_detail_no=f'P-{table}-{index}',
                            old_amount=amount)
                    SourceDocumentContext.objects.create(
                        entity=line._meta.label, object_id=line.pk, entry_name=table,
                        effects={'chain_cancelled': {'active': True}})
                    for i, value in enumerate([None, Decimal('-1.25')]):
                        pricing.purchase_model(child).objects.create(
                            **{field: heads[3]}, old_detail_no=f'MIX-{i}', old_amount=value)
                with self.assertNumQueries(len(children)):
                    pricing.load_page_pricing(model, heads)
                for head in heads:
                    expected = pricing.summary(head)
                    for key in ('known_subtotal', 'unpriced_count'):
                        self.assertEqual(head._page_purchase_summary[key], expected[key])
                self.assertEqual(heads[0]._page_purchase_summary['known_subtotal'], Decimal(0))
                self.assertIsNone(heads[1]._page_purchase_summary['known_subtotal'])
                self.assertEqual(heads[1]._page_purchase_summary['unpriced_count'], len(children))
                self.assertEqual(heads[2]._page_purchase_summary['unpriced_count'], 0)
                self.assertEqual(heads[3]._page_purchase_summary['known_subtotal'], Decimal('-1.25') * len(children))
                self.assertEqual(heads[3]._page_purchase_summary['unpriced_count'], len(children))

    def test_restricted_page_and_export_match_single_record_fallback(self):
        from system.models import Dept, Menu, MenuButton, MenuField, Role, RoleMenuButtonPermission

        dept = Dept.objects.create(name='采购部')
        user = Users.objects.create(username='price-department', dept=dept)
        role = Role.objects.create(key='purchase-scope', name='采购查询')
        user.role.add(role)
        head = self.order()
        line = self.line(head)
        SourceDyePurDetail.objects.filter(pk=line.pk).update(dept_belong=dept)
        SourceDyePurDetail.objects.create(source_parent_2=head, old_detail_no='OUT-OF-SCOPE')
        self.client.force_authenticate(user)
        self.assertEqual(self.client.get(self.lines).status_code, 403)
        menu = Menu.objects.create(component_name='erp_purchase_sourcedyepurdetail')
        for action in ('', 'export/'):
            button = MenuButton.objects.create(menu=menu, value='purchase-scope:' + action, api=self.lines + action)
            RoleMenuButtonPermission.objects.create(role=role, menu_button=button, data_range=2)
        for key in ('old_price', 'old_amount', 'purchase_price_status'):
            MenuField.objects.create(menu=menu, model=line._meta.label, field_name=key, title=key)
        for params in ({'ordering': '-id'}, {'_fields': 'id,old_price,old_amount,purchase_price_status'},
                       {'source_parent_2': head.pk}, {'search': 'ZZ-PR-LINE'}, {'id__in': str(line.pk)}):
            with self.subTest(params=params):
                result = self.client.get(self.lines, params)
                with patch.object(pricing, 'load_page_pricing'):
                    fallback = self.client.get(self.lines, params)
                self.assertEqual(result.status_code, 200, result.data)
                self.assertEqual(result.content, fallback.content)
                self.assertEqual(result.data['total'], 1)
                row = result.data['data'][0]
                self.assertEqual(row['id'], line.pk)
                self.assertTrue({'old_price', 'old_amount', 'purchase_price_status'}.isdisjoint(row))

        def export():
            response = self.client.get(self.lines + 'export/')
            self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
            book = load_workbook(BytesIO(b''.join(response.streaming_content)), read_only=True)
            try:
                return list(book['数据'].values)
            finally:
                book.close()

        values = export()
        with patch.object(pricing, 'load_page_pricing'):
            self.assertEqual(values, export())
        self.assertEqual(len(values), 2)

    def test_page_has_one_pricing_lookup_even_for_unadopted_lines(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        head = self.order()
        quote = self.quote('3')
        lines = [SourceDyePurDetail.objects.create(source_parent_2=head, old_detail_no=f'P-{i}')
                 for i in range(3)]
        for line, price in zip(lines, [quote, None]):
            pricing.PurchaseLinePricing.objects.create(
                **pricing.origin(line), pricing_unit='kg', purchase_price=price)
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(self.lines, {'id__in': ','.join(str(line.pk) for line in lines),
                                                    'ordering': 'id'})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row['purchase_price_status'] for row in response.data['data']],
                         ['已取价', '暂无匹配价格', ''])
        self.assertEqual(sum(pricing.PurchaseLinePricing._meta.db_table in q['sql'] for q in captured), 1)
        for params, status in [({'id': -1}, 200), ({'page': 99}, 404)]:
            with CaptureQueriesContext(connection) as captured:
                result = self.client.get(self.lines, params)
            self.assertEqual(result.status_code, status)
            self.assertFalse(any(pricing.PurchaseLinePricing._meta.db_table in q['sql'] for q in captured))

    def test_quoted_lines_follow_header_and_recalculate_negative_and_changed_quantities(self):
        self.quote('3')
        article = SourceDyePArticle.objects.create(old_article_id='PR-UNIT', old_unit='件')
        self.quote('3', archive='article', material=article, unit='件')
        for entry, parent, link, fields in [
            ('PurDetail', self.order(), 'source_parent_2', {'old_gray_id': self.gray.old_gray_id, 'pricing_unit': 'kg'}),
            ('ArticlePurDetail', documents.write(SourceDyeArticlePurMain, {
                '_entry':'ArticlePurMain', 'old_sheet_series':'PR-ARTICLE', 'old_sheet_date':self.day,
                'old_currency_id':'CNY'}, actor=self.actor), 'source_parent_1',
                {'old_article_id':article.old_article_id, 'pricing_unit':'件'}),
        ]:
            with self.subTest(entry=entry):
                line = documents.write(SourceDyePurDetail, {
                    '_entry':entry, link:parent, 'old_qty':Decimal('-2'), 'old_detail_no':entry, **fields,
                }, actor=self.actor)
                self.assertEqual(pricing.parent(line), parent)
                self.assertEqual((line.old_price, line.old_amount), (3, -6))
                line = documents.write(type(line), {'old_qty':Decimal('5')}, line, self.actor)
                self.assertEqual(line.old_amount, 15)
                line = documents.write(type(line), {'old_qty':None}, line, self.actor)
                self.assertIsNone(line.old_amount)

    def test_empty_supplier_and_zero_follow_the_header_and_missing_blocks_approval(self):
        self.quote('0')
        head = self.order('   ')
        line = self.line(head)
        self.assertIsNone(head.old_supplier_id)
        self.assertEqual(self.client.get(self.lines).data['data'][0]['purchase_price_status'], '已取价')
        self.assertEqual((line.old_price, line.old_amount), (Decimal(0), Decimal(0)))
        self.assertTrue(pricing.state(line).purchase_price_id)
        documents.write(type(head), {'old_supplier_id': 'ZZ-PR-S'}, head, self.actor)
        line.refresh_from_db()
        self.assertEqual((line.old_price, line.old_amount), (None, None))
        self.assertEqual(self.client.get(self.lines).data['data'][0]['purchase_price_status'], '暂无匹配价格')
        with self.assertRaises(ValidationError):
            documents.approve(head, self.actor)
        self.quote('12', supplier='ZZ-PR-S')
        line = pricing.reprice(line, self.actor)
        self.assertEqual(line.old_amount, Decimal('6000'))
        self.assertEqual(pricing.supplier_for_line(line), 'ZZ-PR-S')
        response = self.client.get(self.lines, {'purchase_supplier': 'ZZ-PR-S'})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['data'][0]['purchase_supplier'], 'ZZ-PR-S')

    def test_latest_effective_unit_and_no_expired_fallback(self):
        self.quote('12')
        latest = self.quote('13000', unit='吨', day=date(2026, 12, 8), expires=date(2026, 12, 11))
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.quote('13', day=date(2026, 12, 8))
        line = self.line(self.order())
        self.assertEqual(line.old_price, Decimal('13'))
        self.assertEqual(pricing.state(line).purchase_price_id, latest.pk)
        line = documents.write(type(line), {'pricing_unit': '吨'}, line, self.actor)
        self.assertEqual((line.old_qty, line.old_price, line.old_amount), (Decimal('0.5'), Decimal('13000'), Decimal('6500')))
        head = pricing.parent(line)
        documents.write(type(head), {'old_sheet_date': timezone.make_aware(datetime(2026, 12, 11))}, head, self.actor)
        line.refresh_from_db()
        self.assertIsNone(line.old_price)

    def test_quote_api_search_preview_and_protection(self):
        data = {'archive_type': 'fabric', 'archive_id': self.gray.pk, 'currency': 'CNY', 'supplier_id': None,
                'quote_unit': '公斤', 'price': '12', 'effective_date': '2026-12-01'}
        response = self.client.post(self.prices, data, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        key = response.data['data']['id']
        search = self.client.get(self.prices, {'search': '试用坯纱'})
        self.assertEqual(search.status_code, 200, search.data)
        self.assertIn(key, [row['id'] for row in search.data['data']])
        head = self.order()
        line = self.line(head)
        result = self.client.post(self.lines + 'preview_purchase/', {
            'id': line.pk, 'line': {'source_parent_2': head.pk, 'pricing_unit': '吨'}, 'head': {},
        }, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(Decimal(str(result.data['data']['amount'])), Decimal('6000'))
        self.assertEqual(self.client.patch(f'{self.prices}{key}/', {'price': '10'}, format='json').status_code, 400)

    def test_metadata_and_normal_excel_use_purchase_quantity_unit(self):
        for entity in ['purchaseprice', 'sourcedyefabricpurdetail', 'sourcedyepurdetail']:
            response = self.client.get(f'/api/meta/erp_purchase_{entity}/')
            self.assertEqual(response.status_code, 200, response.data)
        self.quote('80')
        head = self.order(old_sheet_no='ZZ-PR-EXCEL-HEAD')
        downloaded = self.client.get(self.lines + 'import_template/')
        self.assertEqual(downloaded.status_code, 200)
        template = load_workbook(BytesIO(b''.join(downloaded.streaming_content)))
        options = template['选项']
        selected_head = f'{head.old_sheet_no} [{head.pk}]'
        self.assertIn(selected_head, [value for row in options.values for value in row])
        sheet = template['数据']
        headers = [cell.value for cell in sheet[1]]
        self.assertNotIn('单价', headers)
        values = {'原关系：PurMain': selected_head, '采购明细号': 'ZZ-PR-XLSX',
                  '本厂规格': self.gray.old_gray_id, '采购数量': 500, '计价单位': 'g'}
        for title, value in values.items():
            sheet.cell(2, headers.index(title) + 1, value)
        buffer = BytesIO()
        template.save(buffer)
        template.close()
        response = self.client.post(self.lines + 'import/', {
            'file': SimpleUploadedFile('test.xlsx', buffer.getvalue()),
        }, format='multipart')
        self.assertEqual(response.status_code, 200, response.data)
        line = SourceDyePurDetail.objects.get(old_detail_no='ZZ-PR-XLSX', source_parent_2=head)
        self.assertEqual((line.old_price, line.old_amount), (Decimal('0.08'), Decimal('40')))

    def test_quote_excel_resolves_material_code_and_preserves_zero_and_dates(self):
        archive = SourceDyePGray.objects.create(old_gray_id='0000971', old_name_c='保留前导零')
        SourceDyePCook.objects.create(old_cook_id=archive.old_gray_id, old_name='同编码不同档案')
        template = self.client.get(self.prices + 'import_template/')
        self.assertEqual(template.status_code, 200)
        book = load_workbook(BytesIO(b''.join(template.streaming_content)))
        sheet = book['数据']
        fields = {cell.value: cell.column for cell in sheet[1]}
        self.assertIn('物料编码', fields)
        self.assertNotIn('档案记录', fields)
        data = {'物料档案': '坯纱坯料', '物料编码': archive.old_gray_id, '币别': 'CNY', '报价单位': '公斤',
                '报价单价': 0, '生效日期': date(2026, 12, 1), '最后可用日期': date(2026, 12, 10)}
        for key, value in data.items():
            sheet.cell(2, fields[key], value)
        buffer = BytesIO()
        book.save(buffer)
        response = self.client.post(self.prices + 'import/', {
            'file': SimpleUploadedFile('quotes.xlsx', buffer.getvalue()),
        }, format='multipart')
        self.assertEqual(response.status_code, 200, response.data)
        quote = PurchasePrice.objects.get(archive_type='fabric', archive_id=archive.pk)
        self.assertEqual((quote.supplier_id, quote.price, quote.quote_unit, quote.expires_on),
                         (None, Decimal(0), 'kg', date(2026, 12, 11)))
        update = self.client.get(self.prices + 'update_template/', {'id': quote.pk})
        book = load_workbook(BytesIO(b''.join(update.streaming_content)))
        sheet = book['数据']
        fields = {cell.value: cell.column for cell in sheet[1]}
        self.assertEqual(sheet.cell(2, fields['物料编码']).value, '0000971')
        self.assertEqual(sheet.cell(2, fields['报价单价']).value, 0)
        sheet.cell(2, fields['最后可用日期'], '#NULL')
        buffer = BytesIO()
        book.save(buffer)
        response = self.client.post(self.prices + 'import/', {
            'file': SimpleUploadedFile('quote-update.xlsx', buffer.getvalue()),
        }, format='multipart')
        self.assertEqual(response.status_code, 200, response.data)
        quote.refresh_from_db()
        self.assertIsNone(quote.expires_on)
        self.assertEqual(quote.archive_id, archive.pk)

    def test_independent_inherits_supplier_and_formal_cook_uses_its_own_archive(self):
        stuff = SourceDyePStuff.objects.create(old_stuff_id='ZZ-PR-ST', old_stock_unit='K')
        self.quote('3', archive='stuff', material=stuff, supplier='ZZ-PR-S')
        head = documents.write(SourceDyeStuffPurMain, {
            '_entry': 'StuffPurMain', 'old_sheet_series': 'ZZ-PR-STOCK', 'supplier_id': 'ZZ-PR-S', 'old_sheet_date': self.day,
        }, actor=self.actor)
        detail = documents.write(SourceDyeStuffPurDetail, {
            'source_parent_1': head, 'old_detail_no': 'ZZ-PR-STOCK-D', 'old_stuff_id': stuff.old_stuff_id,
            'old_qty': Decimal('3'),
        }, actor=self.actor)
        self.assertEqual((detail.old_supplier_id, detail.old_amount), ('ZZ-PR-S', Decimal('9')))
        documents.write(type(head), {'supplier_id': None}, head, self.actor)
        detail.refresh_from_db()
        self.assertEqual((detail.old_supplier_id, detail.old_price), (None, None))

        cook = SourceDyePCook.objects.create(old_cook_id=self.gray.old_gray_id, old_name='试用厨房用品', old_unit='件')
        self.quote('90', unit='件')
        self.quote('5', archive='cook', material=cook, unit='件')
        head = documents.write(SourceDyeFabricPurMain, {
            'old_sheet_series': 'ZZ-PR-COOK', 'old_sheet_date': self.day, 'old_right_status': 0,
        }, actor=self.actor)
        detail = documents.write(SourceDyeFabricPurDetail, {
            'source_parent_1': head, 'old_detail_no': 'ZZ-PR-COOK-D', 'material_archive_type': 'cook',
            'material_archive_id': cook.pk, 'old_qty': Decimal('3'), 'pricing_unit': '件',
        }, actor=self.actor)
        self.assertEqual(detail.old_amount, Decimal('15'))
        documents.approve(head, self.actor)
        receipt = receive_material(detail, self.actor, 'CookIn', Decimal('3'), 'W', None, 11, self.day, '实际入库')
        line = SourceDyeCookInDetail.objects.get(source_parent_1=receipt)
        self.assertEqual((line.old_cook_id, line.old_amount), (cook.old_cook_id, 15))

    def test_packed_quantity_and_confirmed_receipt_are_separate(self):
        material = SourceDyePArticle.objects.create(old_article_id='ZZ-PR-BOX', old_unit='件')
        self.quote('120', archive='article', material=material, unit='箱')
        order = documents.write(SourceDyeArticlePurMain, {
            '_entry': 'ArticlePurMain', 'old_sheet_series': 'ZZ-PR-BOX', 'old_sheet_date': self.day,
        }, actor=self.actor)
        line = documents.write(SourceDyeArticlePurDetail, {
            'source_parent_1': order, 'old_detail_no': 'ZZ-PR-BOX-D', 'old_article_id': material.old_article_id,
            'old_qty': Decimal('24'), 'old_pack_qty': Decimal('2'), 'old_pack_unit': '箱', 'pricing_unit': '箱',
        }, actor=self.actor)
        self.assertEqual(line.old_amount, Decimal('240'))
        documents.approve(order, self.actor)
        with self.assertRaises(ValidationError):
            receive_material(line, self.actor, 'ArticleIn', Decimal('24'), 'W', None, 11, self.day, '缺包装实际数')
        receipt = receive_material(line, self.actor, 'ArticleIn', Decimal('24'), 'W', None, 11, self.day,
                                   '本批实收两箱', pricing_quantity=Decimal('2'))
        detail = SourceDyeArticleInDetail.objects.get(source_parent_1=receipt)
        self.assertEqual((detail.old_price, detail.old_amount), (Decimal('10'), Decimal('240')))
        response = self.client.post(f'/api/system/erp_warehouse_sourcedyearticleindetail/{detail.pk}/return_purchase/',
                                    {'at': self.day.isoformat(), 'reason': '未录入实退数量'}, format='json')
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('请填写本次实退库存数量', str(response.data))
        returned = return_purchase(detail, self.actor, Decimal('12'), 'W', None, self.day,
                                   '实际退一箱', pack_quantity=Decimal('1'), pack_unit='箱')
        self.assertEqual(SourceDyeArticleInDetail.objects.get(source_parent_1=returned).old_amount, Decimal('120'))

    def test_whole_document_and_department_transfer_select_current_price(self):
        from plugins.erp_base.source_phase3_operations import model

        self.quote('20')
        head = self.order()
        response = self.client.post(f'/api/system/erp_purchase_sourcedyepurmain/{head.pk}/save_document/', {
            'head': {}, 'children': {'erp_purchase_sourcedyepurdetail': {
                'upsert': [{'old_detail_no': 'ZZ-PR-WHOLE', 'old_gray_id': self.gray.old_gray_id,
                            'old_qty': '500', 'pricing_unit': 'g'}],
            }},
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(SourceDyePurDetail.objects.get(source_parent_2=head).old_amount, Decimal('10'))
        stuff = SourceDyePStuff.objects.create(old_stuff_id='ZZ-PR-DPT', old_stock_unit='K')
        self.quote('7', archive='stuff', material=stuff)
        target = documents.write(SourceDyeStuffPurMain, {
            '_entry': 'StuffPurMain', 'old_sheet_date': self.day, 'old_sheet_series': 'ZZ-PR-DEST',
        }, actor=self.actor)
        application = model('StuffDeptApply').objects.create(old_sheet_series='ZZ-PR-DEPT')
        applied = model('StuffDeptApplyDetail').objects.create(old_sheet_series=application.old_sheet_series,
            old_detail_no='ZZ-PR-DEPT-D', old_stuff_id=stuff.old_stuff_id, old_unit='kg')
        entity = applied._meta.label_lower.replace('.', '_')
        response = self.client.post(f'/api/system/{entity}/{applied.pk}/phase6_department_apply_to_purchase/', {
            'application': application.pk, 'head': target.pk, 'quantity': '3',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(SourceDyePurDetail.objects.get(source_parent_3=target).old_amount, Decimal('21'))

    def test_weight_and_length_receipts_and_partial_returns_keep_original_price(self):
        self.quote('12000', unit='吨')
        self.quote('5', unit='米')
        for index, purchase_unit in enumerate(('吨', '米')):
            with self.subTest(unit=purchase_unit):
                head = self.order(old_sheet_series=f'ZZ-PR-ORDER-{index}')
                line = self.line(head, purchase_unit, '0.5' if index == 0 else '300', old_detail_no=f'ZZ-PR-LINE-{index}')
                documents.approve(head, self.actor)
                result = receive(line, self.actor, 'PurGrayIn', self.day, Decimal('500'), None,
                                 'W', '1', length=Decimal('300'), receipt_number=f'ZZ-PR-REC-{index}')
                receipt = SourceDyeGrayInDetail.objects.get(source_parent_1=result)
                original = Decimal('6000') if index == 0 else Decimal('1500')
                self.assertEqual(receipt.old_amount, original)
                self.assertIsNone(result.old_supplier_id)
                for part in range(2):
                    returned = return_raw_purchase(receipt, self.actor, Decimal('250'), Decimal('150'), None, 'W', '1',
                                                   None, self.day, '验收退货', receipt_number=f'ZZ-PR-RET-{index}-{part}')
                    self.assertEqual(SourceDyeGrayInDetail.objects.get(source_parent_1=returned).old_amount, original / 2)
                with self.assertRaises(ValidationError):
                    return_raw_purchase(receipt, self.actor, Decimal('1'), Decimal('1'), None, 'W', '1', None, self.day, '超退')

    def test_foreign_currency_material_receipt_with_empty_supplier(self):
        material = SourceDyePArticle.objects.create(old_article_id='ZZ-PR-A', old_unit='件')
        self.quote('2', archive='article', material=material, unit='件', currency='USD')
        order = documents.write(SourceDyeArticlePurMain, {
            '_entry': 'ArticlePurMain', 'old_sheet_series': 'ZZ-PR-ART', 'old_sheet_date': self.day,
            'old_currency_id': 'USD', 'old_exchange_rate': Decimal('7.125'),
        }, actor=self.actor)
        line = documents.write(SourceDyePurDetail, {
            '_entry': 'ArticlePurDetail', 'source_parent_1': order, 'old_detail_no': 'ZZ-PR-ART-D',
            'old_article_id': material.old_article_id, 'old_qty': Decimal('10'), 'pricing_unit': '件',
        }, actor=self.actor)
        self.assertEqual(line.old_amount, Decimal('20'))
        documents.approve(order, self.actor)
        receipt = receive_material(line, self.actor, 'ArticleIn', Decimal('3'), 'W', None, 11, self.day, '实际入库')
        detail = SourceDyeArticleInDetail.objects.get(source_parent_1=receipt)
        self.assertEqual((detail.old_price, detail.old_amount), (Decimal('14.25'), Decimal('42.75')))
        self.assertIsNone(receipt.old_supplier_id)
        book = AccountBook.objects.get_or_create(code='GENERAL', defaults={'name': '测试账套'})[0]
        self.assertFalse(pending_rows(book, 'article-in', None).filter(pk=detail.pk).exists())

    def test_zero_quote_receives_stock_but_is_ineligible_for_automatic_payable(self):
        material = SourceDyePArticle.objects.create(old_article_id='ZZ-PR-ZERO', old_unit='件')
        self.quote('0', archive='article', material=material, unit='件', supplier=self.vendor.old_customer_id)
        order = documents.write(SourceDyeArticlePurMain, {
            '_entry': 'ArticlePurMain', 'old_sheet_series': 'ZZ-PR-ZERO', 'old_sheet_date': self.day,
            'supplier_id': self.vendor.old_customer_id,
        }, actor=self.actor)
        line = documents.write(SourceDyePurDetail, {
            '_entry': 'ArticlePurDetail', 'source_parent_1': order, 'old_detail_no': 'ZZ-PR-ZERO-D',
            'old_article_id': material.old_article_id, 'old_qty': Decimal('3'), 'pricing_unit': '件',
        }, actor=self.actor)
        documents.approve(order, self.actor)
        receipt = receive_material(line, self.actor, 'ArticleIn', Decimal('3'), 'W', None, 11, self.day, '收到免费样品')
        moves = SourceDyeArticleStockBook.objects.filter(old_sheet_series=receipt.old_sheet_series)
        if not moves.exists():
            documents.approve(receipt, self.actor)
        move = moves.get()
        self.assertEqual((move.old_in_qty, move.old_in_money), (Decimal('3'), Decimal('0')))
        detail = SourceDyeArticleInDetail.objects.get(source_parent_1=receipt)
        book = AccountBook.objects.get_or_create(code='GENERAL', defaults={'name': '测试账套'})[0]
        self.assertFalse(pending_rows(book, 'article-in', None).filter(pk=detail.pk).exists())
