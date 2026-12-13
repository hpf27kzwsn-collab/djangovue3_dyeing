"""通过实际xlsx接口验证入口、编号、父子保存、空值及整批回滚。"""
import json
from importlib import import_module
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
from django.apps import apps
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from openpyxl import load_workbook
from rest_framework.test import APIClient
from plugins.erp_base.source_phase3_operations import model
from plugins.erp_base.source_entry_services import save_context
from plugins.erp_base.source_context import SourceDocumentContext
from plugins.erp_base.source_sequences import SourceIdentitySequence
from plugins.erp_base.models import BusinessAction
from plugins.erp_base import source_services
from system.excel_fields import UPDATE_KEY, SERIAL, source_excel_titles
from system.models import Menu, MenuField
from .test_phase_report_audit import create

class SourceExcelTests(TestCase):

    def setUp(self):
        self.actor = get_user_model().objects.create(username='excel-entry', is_superuser=True)
        self.client = APIClient()
        self.client.force_authenticate(self.actor)

    def url(self, table, action):
        return '/api/system/' + model(table)._meta.label_lower.replace('.', '_') + '/' + action + '/'

    def template(self, table, entry=None, update=False):
        response = self.client.get(self.url(table, 'update_template' if update else 'import_template'), {'_entry': entry} if entry else {})
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        return load_workbook(BytesIO(b''.join(response.streaming_content)))

    def fill(self, book, table, records):
        sheet = book['数据']
        headers = [c.value for c in sheet[1]]
        target = model(table)
        captions = source_excel_titles(target)
        titles = {name: captions[field] for name, field in target.SOURCE_FIELDS.items()}
        for number, record in enumerate(records, 2):
            values = {titles.get(k, k): v for k, v in record.items()}
            for col, title in enumerate(headers, 1):
                sheet.cell(number, col).value = values.get(title)
            self.assertFalse(set(values) - set(headers), set(values) - set(headers))
        return book

    def upload(self, table, book, entry=None):
        stream = BytesIO()
        book.save(stream)
        book.close()
        data = {'file': SimpleUploadedFile('录入.xlsx', stream.getvalue())}
        if entry:
            data['_entry'] = entry
        return self.client.post(self.url(table, 'import'), data, format='multipart')

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def test_dye_receipt_detail_excel_import_keeps_optional_supplier_lot(self):
        create('StuffIn', SheetSeries='LOT-EXCEL', SheetNo='LOT-EXCEL', SheetKind=15)
        book = self.fill(self.template('StuffInDetail', 'StuffInDetail'), 'StuffInDetail', [
            {'SheetSeries': 'LOT-EXCEL', 'StuffID': 'DYE-1', 'Qty': 1, '供应商批号': 'SUP-EXCEL'},
            {'SheetSeries': 'LOT-EXCEL', 'StuffID': 'DYE-2', 'Qty': 2},
        ])
        self.ok(self.upload('StuffInDetail', book))
        self.assertEqual(list(model('StuffInDetail').objects.order_by('pk').values_list('supplier_lot_no', 'old_lot_no')),
                         [('SUP-EXCEL', None), (None, None)])

    def test_customer_duplicate_original_codes_run_formula_and_preserve_text(self):
        book = self.fill(self.template('p_Customer'), 'p_Customer', [{'业务入口': 'p_Customer', 'CustomerID': '0012', 'ShortName': '  重复客户  ', 'CustKindID': '0'}, {'业务入口': 'p_Customer', 'CustomerID': '0012', 'ShortName': '#TEXT:#NULL', 'Num': '#NULL'}])
        result = self.ok(self.upload('p_Customer', book))
        rows = list(model('p_Customer').objects.order_by('pk'))
        self.assertEqual([(r.old_customer_id, r.old_short_name, r.old_num, r.entry_name) for r in rows], [('0012', '  重复客户  ', 'K0012', 'p_Customer'), ('0012', '#NULL', None, 'p_Customer')])
        self.assertEqual([r['id'] for r in result['rows']], [r.pk for r in rows])
        self.assertEqual(result['skipped'], 0)

    def test_customer_excel_rejects_old_headers_without_writing_rows(self):
        for title in ('客户编码', 'CustomerID'):
            with self.subTest(title=title):
                book = self.fill(self.template('p_Customer', 'p_Customer'), 'p_Customer', [{'CustomerID': 'OLD1'}])
                header = next(cell for cell in book['数据'][1] if cell.value == '往来单位编码')
                header.value = title
                response = self.upload('p_Customer', book)
                self.assertEqual(response.status_code, 400, response.data)
                self.assertEqual(response.data['data']['field'], title)
                self.assertFalse(model('p_Customer').objects.exists())

    def test_excel_keeps_current_titles_when_old_header_aliases_are_removed(self):
        cases = {
            'PurMain': {'old_supplier_id': '供应商编码'},
            'ArticleStockBook': {'old_article_id': '辅料编码', 'old_book_no': '库存流水号'},
            'ProdOutDetail': {'old_in_sheet_no': '入库单号'},
            'StuffOutDetail': {'old_in_detail_no': '入库明细号'},
        }
        for table in ('ArticleStockBook', 'GrayStockBook', 'ProdStockBook', 'SemiStockBook', 'StuffStockBook'):
            cases.setdefault(table, {})['old_stock_flag'] = '原库存标志'
        for table, expected in cases.items():
            with self.subTest(table=table):
                captions = source_excel_titles(model(table))
                self.assertEqual({key: captions[key] for key in expected}, expected)

    def test_menu_caption_migration_updates_only_matching_system_defaults(self):
        customer = model('p_Customer')
        menu = Menu.objects.create(name='往来单位', component_name=customer._meta.label_lower.replace('.', '_'))
        other_menu = Menu.objects.create(name='自定义菜单', component_name='custom_customers')
        field = {'model': customer._meta.label, 'field_name': 'old_customer_id'}
        legacy = MenuField.objects.create(menu=menu, title='客户编码', **field)
        edited = MenuField.objects.create(menu=menu, title='客户编码', modifier=self.actor, **field)
        custom = MenuField.objects.create(menu=menu, title='自定义客户编码', **field)
        other = MenuField.objects.create(menu=other_menu, title='客户编码', **field)
        migrate = import_module('system.migrations.0024_normalize_default_menu_captions')
        for _ in range(2):
            migrate.normalize_default_menu_captions(apps, SimpleNamespace(connection=connection))
        for row, expected in [(legacy, '往来单位编码'), (edited, '客户编码'),
                              (custom, '自定义客户编码'), (other, '客户编码')]:
            row.refresh_from_db()
            self.assertEqual(row.title, expected)

    def test_template_entry_default_and_row_override_share_table_but_keep_own_rules(self):
        book = self.fill(self.template('p_Customer', 'p_Customer'), 'p_Customer', [{'CustomerID': 'C1'}, {'业务入口': 'p_Supplier', 'Num': 'SUP-1'}])
        self.ok(self.upload('p_Customer', book, entry='p_Supplier'))
        rows = list(model('p_Customer').objects.order_by('pk'))
        self.assertEqual([(r.entry_name, r.old_customer_id, r.old_num) for r in rows], [('p_Customer', 'C1', 'KC1'), ('p_Supplier', 'SUP-1', 'SUP-1')])

    def test_request_entry_and_automatic_numbers_are_persisted_per_row(self):
        book = self.fill(self.template('CookIn'), 'CookIn', [{SERIAL: 1, 'Remarks': '同内容'}, {SERIAL: 2, 'Remarks': '同内容'}])
        self.ok(self.upload('CookIn', book, 'CookIn'))
        rows = list(model('CookIn').objects.order_by('pk'))
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r.old_sheet_series for r in rows}), 2)
        self.assertEqual(len({r.old_sheet_no for r in rows}), 2)
        self.assertTrue(all((r.old_sheet_series and r.old_sheet_no and r.old_sheet_date and (r.entry_name == 'CookIn') for r in rows)))

    def test_missing_entry_rolls_back_prior_numbers_context_and_rows(self):
        numbers = dict(SourceIdentitySequence.objects.values_list('namespace','last_number'))
        book = self.fill(self.template('CookIn'), 'CookIn', [{'业务入口': 'CookIn', 'Remarks': '先执行'}, {'Remarks': '缺入口'}])
        response = self.upload('CookIn', book)
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(str(response.data['data']['row']), '3')
        self.assertFalse(model('CookIn').objects.exists())
        self.assertEqual(dict(SourceIdentitySequence.objects.values_list('namespace','last_number')), numbers)
        self.assertFalse(SourceDocumentContext.objects.exists())

    def test_explicit_null_empty_and_number_values_do_not_request_defaults(self):
        book = self.fill(self.template('CookIn', 'CookIn'), 'CookIn', [{'SheetSeries': 'DUP', 'SheetNo': '#NULL', 'SheetDate': '#NULL', 'Remarks': '#EMPTY', 'PrintTimes': 0}, {'SheetSeries': 'DUP', 'SheetNo': '#EMPTY', 'SheetDate': '#NULL', 'Remarks': '   ', 'PrintTimes': -2}])
        self.ok(self.upload('CookIn', book))
        rows = list(model('CookIn').objects.order_by('pk'))
        self.assertEqual([(r.old_sheet_no, r.old_sheet_date, r.old_remarks, r.old_print_times) for r in rows], [(None, None, '', 0), ('', None, '   ', -2)])

    def test_update_blank_keep_null_empty_and_duplicate_targets_execute_in_order(self):
        item = source_services.write(model('p_Customer'), {'_entry': 'p_Customer', 'old_customer_id': 'C', 'old_short_name': '原文', 'old_name_c': '名称', 'old_remarks': '旧备注'}, actor=self.actor)
        book = self.fill(self.template('p_Customer', 'p_Supplier', update=True), 'p_Customer', [{UPDATE_KEY: item.pk, 'ShortName': None, 'NameC': '#NULL', 'Remarks': '#EMPTY'}, {UPDATE_KEY: item.pk, 'ShortName': '#KEEP', 'Remarks': '#TEXT:#EMPTY'}])
        result = self.ok(self.upload('p_Customer', book, 'p_Supplier'))
        item.refresh_from_db()
        self.assertEqual((item.entry_name, item.old_short_name, item.old_name_c, item.old_remarks), ('p_Customer', '原文', None, '#EMPTY'))
        self.assertEqual(result['updated'], 2)
        self.assertEqual([r['id'] for r in result['rows']], [item.pk, item.pk])

    def test_update_template_roundtrips_null_empty_and_reserved_literal_text(self):
        item = source_services.write(model('p_Customer'), {'_entry': 'p_Customer', 'old_customer_id': 'C', 'old_short_name': '#KEEP', 'old_name_c': '', 'old_remarks': None}, actor=self.actor)
        book = self.template('p_Customer', update=True)
        values = dict(zip([c.value for c in book['数据'][1]], [c.value for c in book['数据'][2]]))
        self.assertIn('#TEXT:#KEEP', values.values())
        self.assertIn('#NULL', values.values())
        self.assertIn('#EMPTY', values.values())
        self.ok(self.upload('p_Customer', book))
        item.refresh_from_db()
        self.assertEqual((item.old_short_name, item.old_name_c, item.old_remarks), ('#KEEP', '', None))

    def test_cook_save_event_uses_all_original_receipt_candidates(self):
        for _ in range(2):
            create('ArticleIn', SheetSeries='COOK-X', SheetKind=13)
        lines = [create('ArticleInDetail', SheetSeries='COOK-X', ArticleID='MAT', TaxPrice=v) for v in [2, -3, None]]
        mats = [create('p_Article', ArticleID='MAT', Price=v) for v in [None, 0, 9]]
        book = self.fill(self.template('CookIn', 'CookIn'), 'CookIn', [{'SheetSeries': 'COOK-X', 'SheetNo': 'X'}])
        self.ok(self.upload('CookIn', book))
        for mat, price in zip(mats, [None, None, 9]):
            mat.refresh_from_db()
            self.assertEqual(mat.old_price, price)
            self.assertIsNone(mat.old_last_price)
            event = BusinessAction.objects.get(entity=mat._meta.label, object_id=mat.pk, action='entry_cook_price_candidates')
            self.assertEqual([c['detail_id'] for c in json.loads(event.reason)['candidates']], [r.pk for r in lines] * 2)

    def test_parent_detail_import_inherits_entry_and_updates_head_and_stock(self):
        head = source_services.write(model('ProdIn'), {'_entry': 'TwistingIn', 'old_sheet_series': 'TIN', 'old_sheet_no': 'TIN'}, actor=self.actor)
        book = self.template('ProdInRecord')
        field = model('ProdInRecord')._meta.get_field('source_parent_1')
        self.fill(book, 'ProdInRecord', [{str(field.verbose_name): f'{head.pk} [{head.pk}]', 'WeightQty': -5, 'InRolls': -2}, {str(field.verbose_name): f'{head.pk} [{head.pk}]', 'WeightQty': 2, 'InRolls': 1}])
        self.ok(self.upload('ProdInRecord', book))
        rows = list(model('ProdInRecord').objects.order_by('pk'))
        self.assertTrue(all((r.entry_name == 'TwistingInRecord' and r.old_sheet_series == 'TIN' for r in rows)))
        head.refresh_from_db()
        self.assertEqual((head.old_weight_qty, head.old_rolls), (-3, -1))
        stock = model('ProdStockBook').objects.get(old_sheet_series='TIN')
        self.assertEqual((stock.old_in_weight_qty, stock.old_in_rolls), (-3, -1))
        context = SourceDocumentContext.objects.get(entity=head._meta.label, object_id=head.pk)
        self.assertEqual(BusinessAction.objects.filter(entity=context._meta.label, object_id=context.pk,
                                                       action='refresh_stock').count(), 2)

    def test_interleaved_detail_rows_refresh_each_completed_document_once(self):
        heads = [source_services.write(model('ProdIn'), {'_entry': 'TwistingIn', 'old_sheet_series': number,
                  'old_sheet_no': number}, actor=self.actor) for number in ['IN-A', 'IN-B']]
        child = model('ProdInRecord')
        parent_title = str(child._meta.get_field('source_parent_1').verbose_name)
        rows = [{parent_title: f'{head.pk} [{head.pk}]', 'WeightQty': weight, 'InRolls': rolls}
                for head, weight, rolls in [(heads[0], -5, -2), (heads[1], 7, 1), (heads[0], 2, 1)]]
        result = self.ok(self.upload('ProdInRecord', self.fill(self.template('ProdInRecord'), 'ProdInRecord', rows)))
        self.assertEqual([child.objects.get(pk=row['id']).source_parent_1_id for row in result['rows']],
                         [heads[0].pk, heads[1].pk, heads[0].pk])
        for head, weight, rolls in [(heads[0], -3, -1), (heads[1], 7, 1)]:
            head.refresh_from_db()
            self.assertEqual((head.old_weight_qty, head.old_rolls), (weight, rolls))
            stock = model('ProdStockBook').objects.get(old_sheet_series=head.old_sheet_series)
            self.assertEqual((stock.old_in_weight_qty, stock.old_in_rolls), (weight, rolls))
            context = SourceDocumentContext.objects.get(entity=head._meta.label, object_id=head.pk)
            self.assertEqual(BusinessAction.objects.filter(entity=context._meta.label, object_id=context.pk,
                                                           action='refresh_stock').count(), 2)

    def test_dispatch_import_keeps_sql_null_and_default_and_posts_document_once(self):
        head = source_services.write(model('ProdOut'), {'_entry':'ProdOut','old_sheet_series':'OUT','old_sheet_no':'OUT'},actor=self.actor)
        parent_title = str(model('ProdOutDetail')._meta.get_field('source_parent_1').verbose_name)
        parent = {parent_title: f'{head.pk} [{head.pk}]', 'WeightQty': 8}
        inputs = [parent, dict(parent, Price='#NULL', LengthQty='#NULL'), dict(parent, Price=0, LengthQty=0)]
        self.ok(self.upload('ProdOutDetail', self.fill(self.template('ProdOutDetail','ProdOutDetail'), 'ProdOutDetail', inputs)))
        lines = model('ProdOutDetail').objects.filter(source_parent_1=head).order_by('pk')
        self.assertEqual(list(lines.values_list('old_length_qty','old_price','old_amount')), [(0,0,0),(None,None,0),(0,0,0)])
        books = model('ProdStockBook').objects.filter(old_sheet_series='OUT').order_by('pk')
        self.assertEqual(list(books.values_list('old_out_length_qty','old_price','old_storage_unit_ids')),
                         [(0,0,''),(None,None,''),(0,0,'')])
        context = SourceDocumentContext.objects.get(entity=head._meta.label, object_id=head.pk)
        self.assertEqual(BusinessAction.objects.filter(entity=context._meta.label, object_id=context.pk,
                                                       action='refresh_stock').count(), 2)

    def test_plain_job_import_preserves_plan_and_refreshes_only_for_assignments(self):
        values = {'业务入口':'JobSheet','SheetSeries':'PLAN','SheetNo':'PLAN','PreRolls':312,'PreVatQty':156}
        saved = self.ok(self.upload('JobSheet',self.fill(self.template('JobSheet'),'JobSheet',[values])))
        job = model('JobSheet').objects.get(pk=saved['rows'][0]['id'])
        self.assertEqual((job.old_pre_rolls,job.old_pre_vat_qty), (312,156))
        child = model('JobAssign')
        assigned = source_services.write(child, {'_entry':'JobAssign','source_parent_1':job,
                                                 'old_rolls':8,'old_weight_qty':20},actor=self.actor)
        job.refresh_from_db()
        self.assertEqual((job.old_pre_rolls,job.old_pre_vat_qty), (8,20))
        model('JobSheet').objects.filter(pk=job.pk).update(old_pre_vat_qty=19)
        source_services.write(child, {'old_remarks':'只改预配备注'},assigned,actor=self.actor)
        source_services.write(type(job), {'old_remarks':'只改工卡备注'},job,actor=self.actor)
        job.refresh_from_db()
        self.assertEqual((job.old_pre_rolls,job.old_pre_vat_qty), (8,19))
        source_services.write(child, {'old_rolls':9},assigned,actor=self.actor)
        job.refresh_from_db()
        self.assertEqual((job.old_pre_rolls,job.old_pre_vat_qty), (9,19))

    def test_job_process_workbook_refreshes_the_parent_after_all_its_steps(self):
        from plugins.erp_base import source_workflow_services
        job = source_services.write(model('JobSheet'), {'_entry':'JobSheet','old_sheet_series':'STEPS',
                                    'old_sheet_no':'STEPS','old_pre_rolls':20},actor=self.actor)
        parent_title = str(model('JobProcess')._meta.get_field('source_parent_1').verbose_name)
        inputs = [{parent_title: f'{job.pk} [{job.pk}]', 'ProcessNo':i, 'ProcessID':step, 'Status':'0'}
                  for i,step in enumerate(['GX07','GX08'],1)]
        book = self.fill(self.template('JobProcess','JobProcess'),'JobProcess',inputs)
        with patch.object(source_workflow_services,'refresh_job',wraps=source_workflow_services.refresh_job) as refresh:
            self.ok(self.upload('JobProcess',book))
            self.assertEqual(refresh.call_count,1)
        job.refresh_from_db()
        self.assertEqual(job.old_next_process_id,'GX07')
        self.assertEqual(job.old_pre_rolls,20)
        self.assertEqual(model('JobProcess').objects.filter(source_parent_1=job).count(),2)

    def test_nonempty_serial_only_row_is_processed_and_blank_row_is_reported(self):
        book = self.fill(self.template('CookIn', 'CookIn'), 'CookIn', [{SERIAL: 1}, {}, {SERIAL: 3}])
        result = self.ok(self.upload('CookIn', book))
        self.assertEqual((result['created'], result['skipped']), (2, 1))
        self.assertEqual([r['status'] for r in result['rows']], ['created', 'blank', 'created'])

    def test_uncached_formula_reports_cell_and_rolls_back_previous_rows(self):
        book = self.fill(self.template('CookIn', 'CookIn'), 'CookIn', [{'Remarks': '有效行'}, {'Remarks': '=1+1'}])
        response = self.upload('CookIn', book)
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(str(response.data['data']['row']), '3')
        self.assertIn('公式', str(response.data['data']))
        self.assertFalse(model('CookIn').objects.exists())

    def test_service_error_reports_row_and_rolls_back_prior_save_effects(self):
        mat = create('p_Article', ArticleID='M', Price=0)
        create('ArticleIn', SheetSeries='C', SheetKind=13)
        create('ArticleInDetail', SheetSeries='C', ArticleID='M', TaxPrice=-7)
        book = self.fill(self.template('CookIn', 'CookIn'), 'CookIn', [{'SheetSeries': 'C'}, {'业务入口': 'p_Customer', 'Remarks': '错误入口'}])
        response = self.upload('CookIn', book)
        self.assertEqual(response.status_code, 400, response.data)
        mat.refresh_from_db()
        self.assertEqual(mat.old_price, 0)
        self.assertFalse(model('CookIn').objects.exists())
        self.assertFalse(BusinessAction.objects.exists())

    def test_duplicate_original_captions_are_disambiguated_in_template(self):
        book = self.template('ProdIn')
        headers = [c.value for c in book['数据'][1]]
        self.assertEqual(len(headers), len(set(headers)))
        self.assertTrue(any('（第' in title and title.endswith('列）') for title in headers))

    def test_unknown_column_content_is_not_silently_dropped(self):
        book = self.fill(self.template('CookIn', 'CookIn'), 'CookIn', [{'Remarks': '主行'}])
        sheet = book['数据']
        sheet.cell(2, sheet.max_column + 1, '未命名异常数据')
        response = self.upload('CookIn', book)
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(model('CookIn').objects.exists())

    def test_update_downloaded_values_do_not_override_changed_source_formula(self):
        item = source_services.write(model('p_Customer'), {'_entry': 'p_Customer', 'old_customer_id': '001'}, actor=self.actor)
        book = self.template('p_Customer', update=True)
        title = str(type(item)._meta.get_field('old_customer_id').verbose_name)
        column = next((c.column for c in book['数据'][1] if c.value == title))
        book['数据'].cell(2, column, '002')
        self.ok(self.upload('p_Customer', book))
        item.refresh_from_db()
        self.assertEqual((item.old_customer_id, item.old_num), ('002', 'K002'))

    def test_cached_formula_zero_is_imported_and_not_treated_as_blank(self):
        book = self.fill(self.template('CookIn', 'CookIn'), 'CookIn', [{'Remarks': '公式缓存', 'PrintTimes': '=1-1'}])
        buffer = BytesIO()
        book.save(buffer)
        book.close()
        output = BytesIO()
        with ZipFile(buffer) as original, ZipFile(output, 'w') as result:
            for info in original.infolist():
                data = original.read(info.filename)
                if info.filename == 'xl/worksheets/sheet1.xml':
                    from xml.etree import ElementTree as ET
                    root = ET.fromstring(data)
                    ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
                    cell = next((c for c in root.iter(ns + 'c') if c.findtext(ns + 'f') == '1-1'))
                    cell.find(ns + 'v').text = '0'
                    data = ET.tostring(root)
                result.writestr(info, data)
        response = self.client.post(self.url('CookIn', 'import'), {'file': SimpleUploadedFile('公式.xlsx', output.getvalue())}, format='multipart')
        self.ok(response)
        self.assertEqual(model('CookIn').objects.get().old_print_times, 0)

    def test_business_service_error_has_row_field_and_rolls_back_updates(self):
        heads = []
        for series in ['FIRST', 'SECOND']:
            head = create('CookIn', SheetSeries=series, SheetNo=series, Remarks='原备注')
            head.old_right_status = 0
            head.save()
            save_context(head, self.actor, 'CookIn')
            heads.append(head)
        book = self.fill(self.template('CookIn', update=True), 'CookIn', [{UPDATE_KEY: heads[0].pk, 'Remarks': '不应保存'}, {UPDATE_KEY: heads[1].pk, 'SheetSeries': 'CHANGE'}])
        response = self.upload('CookIn', book)
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(str(response.data['data']['row']), '3')
        self.assertIn('表单流水号', str(response.data['data']['field']))
        for head in heads:
            head.refresh_from_db()
            self.assertEqual(head.old_remarks, '原备注')
        self.assertEqual(heads[1].old_sheet_series, 'SECOND')
