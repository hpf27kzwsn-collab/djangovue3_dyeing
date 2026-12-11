import csv
from importlib import import_module
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.exceptions import ValidationError
from openpyxl import load_workbook

from system.catalog import ENTITIES
from system.excel_fields import resolve_headers
from system.models import ApiWhiteList, FieldPermission, Menu, MenuButton, MenuField, Role, RoleMenuButtonPermission
from ..pdf_forms import (DOCUMENTS, GRAY_RECEIPT, PURCHASE_ORDER, PURCHASE_ORDER_NUMBER, QUOTE, RECEIPT_UNIT,
                         REPORT_OUTPUTS, STUFF_RECEIPT)
from ..pdf_output import DISPATCH
from ..models import PdfDocumentShare, PdfPrintSettings


class PdfOutputTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create(username='pdf-admin', is_superuser=True))

    def test_lot_defaults_keep_saved_dispatch_layout_and_receipt_permissions(self):
        apply_lot_defaults = import_module(
            'plugins.erp_base.migrations.0048_stock_lot_output_defaults',
        ).apply_lot_defaults
        setting = PdfPrintSettings.objects.create(
            entry=DISPATCH, settings={'regions': {'columns': ['ColorNum', 'NetKG'], 'slots': ['qr']}},
        )
        menu = Menu.objects.create(name='坯料收货')
        stock_field = MenuField.objects.create(menu=menu, model='erp_warehouse.SourceDyeGrayInDetail',
                                              field_name='old_lot_no', title='库存批号')
        role = Role.objects.create(name='收货', key='receipt-lot')
        FieldPermission.objects.create(field=stock_field, role=role, is_query=True, is_create=False, is_update=True)
        for _ in range(2):
            apply_lot_defaults(apps, SimpleNamespace(connection=connection))
        setting.refresh_from_db()
        self.assertEqual(setting.settings['regions'], {'columns': ['ColorNum', 'LotNo', 'NetKG'], 'slots': ['qr']})
        supplier_grant = FieldPermission.objects.get(
            role=role, field__menu=menu, field__model=stock_field.model, field__field_name='supplier_lot_no',
        )
        self.assertEqual((supplier_grant.is_query, supplier_grant.is_create, supplier_grant.is_update), (True, False, True))

    def test_supplier_lots_follow_receipt_reference_into_issue_pdf(self):
        from ..pdf_layout import pdf_response

        receipt = ENTITIES['erp_warehouse_sourcedyegrayindetail'].objects.create(
            old_rece_sheet_no='RECEIPT-A', supplier_lot_no='SUP-A',
        )
        entry = 'erp_warehouse_sourcedyegrayout'
        head = ENTITIES[entry].objects.create()
        model = ENTITIES['erp_warehouse_sourcedyegrayoutdetail']
        model.objects.create(source_parent_1=head, old_rece_sheet_no=receipt.old_rece_sheet_no, old_lot_no='STOCK-A')
        model.objects.create(source_parent_1=head, old_rece_sheet_no='')
        with patch('plugins.erp_base.pdf_output.pdf_response', wraps=pdf_response) as render:
            response = self.client.get(f'/api/plugins/erp/pdf/documents/{entry}/{head.pk}/', {'download': 'true'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))
        rows = render.call_args.args[2]
        self.assertEqual([(row['old_lot_no'], row['supplier_lot_no']) for row in rows],
                         [('STOCK-A', 'SUP-A'), (None, None)])

    def test_derived_lot_column_requires_source_access_in_page_and_pdf(self):
        from ..pdf_layout import pdf_response

        entry = 'erp_warehouse_sourcedyegrayout'
        detail_entry = entry + 'detail'
        receipt_entry = 'erp_warehouse_sourcedyegrayindetail'
        head = ENTITIES[entry].objects.create()
        line = ENTITIES[detail_entry].objects.create(source_parent_1=head, old_rece_sheet_no='R-ACCESS')
        ENTITIES[receipt_entry].objects.create(old_rece_sheet_no=line.old_rece_sheet_no, supplier_lot_no='SUP-ACCESS')
        user = get_user_model().objects.create(username='derived-lot-reader')
        role = Role.objects.create(name='批号查询', key='derived-lot-reader')
        user.role.add(role)
        self.client.force_authenticate(user)
        menu = Menu.objects.create(name='派生批号')
        detail_url = f'/api/system/{detail_entry}/'
        for url in (f'/api/system/{entry}/{head.pk}/', f'/api/system/{entry}/export/', detail_url):
            ApiWhiteList.objects.create(method=0, url=url, enable_datasource=False)
        for entity, name in ((detail_entry, 'old_rece_sheet_no'), (receipt_entry, 'old_rece_sheet_no')):
            field = MenuField.objects.create(menu=menu, model=ENTITIES[entity]._meta.label, field_name=name, title=name)
            FieldPermission.objects.create(role=role, field=field, is_query=True)
        supplier = MenuField.objects.create(menu=menu, model=ENTITIES[receipt_entry]._meta.label,
                                            field_name='supplier_lot_no', title='供应商批号')
        for can_query, can_read_lot in ((False, True), (True, False), (True, True)):
            with self.subTest(can_query=can_query, can_read_lot=can_read_lot):
                request_url = f'/api/system/{receipt_entry}/'
                if can_query:
                    ApiWhiteList.objects.get_or_create(method=0, url=request_url, defaults={'enable_datasource': False})
                FieldPermission.objects.update_or_create(role=role, field=supplier, defaults={'is_query': can_read_lot})
                expected = can_query and can_read_lot
                metadata = self.client.get(f'/api/meta/{detail_entry}/')
                self.assertEqual(metadata.status_code, 200, metadata.data)
                self.assertEqual('receipt_supplier_lot_no' in {field['key'] for field in metadata.data['data']['fields']},
                                 expected)
                detail = self.client.get(detail_url, {'id': line.pk})
                self.assertEqual(detail.status_code, 200, detail.data)
                self.assertEqual(detail.data['data'][0].get('receipt_supplier_lot_no'), 'SUP-ACCESS' if expected else None)
                with patch('plugins.erp_base.pdf_output.pdf_response', wraps=pdf_response) as render:
                    pdf = self.client.get(f'/api/plugins/erp/pdf/documents/{entry}/{head.pk}/')
                    self.assertEqual(pdf.status_code, 200, getattr(pdf, 'data', None))
                    self.assertEqual('supplier_lot_no' in dict(render.call_args.args[1]), expected)
                    self.assertEqual(render.call_args.args[2][0].get('supplier_lot_no'), 'SUP-ACCESS' if expected else None)
                    b''.join(pdf.streaming_content)

    def test_job_card_styles_follow_history_and_saved_entry(self):
        from ..legacy_models import LegacyImportBatch
        from ..pdf_job_cards import JOB_DOCUMENT
        from ..source_context import SourceDocumentContext

        now = timezone.now()
        batch = LegacyImportBatch.objects.create(number='card-print', started_at=now, finished_at=now,
                                                  row_count=4, byte_count=0)
        model = ENTITIES[JOB_DOCUMENT]

        def create(number, kind, *, source=None, entry=None):
            card = model.objects.create(source_batch=source, source_row=number, old_sheet_series=str(number),
                                        old_sheet_no=f'0026{number}', old_bar_code=f'000{number}', old_job_sheet_type=kind,
                                        old_sheet_kind=200)
            if entry:
                SourceDocumentContext.objects.create(entity=model._meta.label, object_id=card.pk, entry_name=entry)
            return f'/api/plugins/erp/pdf/documents/{JOB_DOCUMENT}/{card.pk}/'

        for number, kind, source, entry, expected in (
            (1, ' 0 ', batch, None, ['', 'H001']),
            (2, '1', batch, None, ['', 'H005', 'H005-1']),
            (3, '2', batch, None, ['', 'H006', 'H006-1', 'H011', 'H012']),
            (4, None, batch, None, ['']),
            (5, None, None, 'JobSheet', ['', 'H001']),
            (6, '1', None, 'PrintJobSheet', ['', 'H005', 'H005-1']),
            (7, '0', None, 'PrintJobSheet', ['']),
            (8, '2', None, 'TwiJobSheet', ['', 'H006', 'H006-1', 'H011', 'H012']),
        ):
            url = create(number, kind, source=source, entry=entry)
            result = self.client.get(url + 'styles/').data['data']
            self.assertEqual([style['id'] for style in result['styles']], expected)
            if number == 7:
                self.assertIn('不一致', result['notice'])
            rejected = 'H005' if 'H001' in expected else 'H001'
            self.assertEqual(self.client.get(url, {'style': rejected, 'download': 'true'}).status_code, 400)
            for style in expected[1:]:
                size = {'H001': ('105.0', '135.0'), 'H005': ('210.0', '297.0'), 'H005-1': ('80.0', '120.0'),
                        'H006': ('210.0', '297.0'), 'H006-1': ('80.0', '105.0'), 'H011': ('83.8', '32.0'),
                        'H012': ('102.0', '19.0')}[style]
                for download in ('false', 'true'):
                    response = self.client.get(url, {'style': style, 'download': download, 'paper': 'a5'})
                    self.assertEqual(response.status_code, 200, response)
                    self.assertEqual((response['X-PDF-Width-Mm'], response['X-PDF-Height-Mm']), size)
                    self.assertEqual(response['Content-Disposition'].startswith('attachment;'), download == 'true')
                    self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))
            if number == 2:
                self.assertEqual(self.client.get(url, {'style': 'H005', 'business_entry': 'JobSheet'}).status_code, 400)
                self.assertEqual(self.client.get(url, {'style': 'H012'}).status_code, 400)

    def test_twisting_labels_keep_original_text_sources_and_repeated_positions(self):
        from datetime import date
        from ..pdf_job_cards import JOB_DOCUMENT, text_box
        from ..source_context import SourceDocumentContext

        model = ENTITIES[JOB_DOCUMENT]
        card = model.objects.create(old_job_sheet_type='2', old_lot_no='RAW-0001', old_new_lot_no='NEW-0009',
                                    old_new_prod_id='21支加捻纱', old_jobattes1='S / A', old_dlv_date=timezone.now())
        SourceDocumentContext.objects.create(entity=model._meta.label, object_id=card.pk, entry_name='TwiJobSheet')
        url = f'/api/plugins/erp/pdf/documents/{JOB_DOCUMENT}/{card.pk}/'
        for style, lot, count, day in (
            ('H011', 'RAW-0001', 2, timezone.localdate().isoformat()),
            ('H012', 'NEW-0009', 3, '2026-12-12'),
        ):
            with patch('plugins.erp_base.pdf_job_cards.timezone.localdate', return_value=date(2026, 12, 12)), \
                 patch('plugins.erp_base.pdf_job_cards.text_box', wraps=text_box) as render:
                response = self.client.get(url, {'style': style, 'download': 'true'})
                self.assertEqual(response.status_code, 200, response)
                response.close()
            rendered = [call.args[1] for call in render.call_args_list]
            self.assertEqual(rendered.count(lot), count)
            self.assertEqual(rendered.count('21支加捻纱'), count)
            self.assertEqual(rendered.count(day), count)
            self.assertEqual(rendered.count('S / A'), 3 if style == 'H012' else 0)
        self.assertEqual(self.client.get(url, {'style': 'H006'}).status_code, 400)

    def test_job_card_setting_and_sample_are_independent(self):
        from ..pdf_job_cards import style_key
        from ..pdf_output import settings_for

        url = '/api/management/print-columns/'
        entry = style_key('H005-1')
        config = {'entry': entry, 'enabled': True, 'printing': False, 'regions': {'slots': []}}
        self.assertEqual(self.client.put(url, config, format='json').status_code, 200)
        self.assertEqual(settings_for(entry)['regions'], {'slots': []})
        self.assertTrue(settings_for(style_key('H005'))['printing'])
        sample = self.client.post(url, config, format='json')
        self.assertEqual(sample['X-PDF-Width-Mm'], '80.0')
        sample.close()
        self.assertEqual(self.client.delete(url + '?entry=' + entry).data['data']['regions'], {'slots': ['pack']})

    def test_weigh_labels_keep_source_grade_and_text_only_external_layout(self):
        from ..pdf_job_cards import JOB_DOCUMENT, WEIGH_DOCUMENT, WEIGH_STYLES, code_box, text_box

        job = ENTITIES[JOB_DOCUMENT].objects.create(old_sheet_no='00000901', old_sheet_series='TEST-WEIGH',
                                                   old_cust_self_product='客户规格')
        weigh = ENTITIES[WEIGH_DOCUMENT].objects.create(source_parent_1=job, old_job_sheet_no=job.old_sheet_no,
                                                      old_roll_no='01')
        url = f'/api/plugins/erp/pdf/documents/{WEIGH_DOCUMENT}/{weigh.pk}/'
        choices = self.client.get(url + 'styles/').data['data']['styles']
        self.assertEqual([style['id'] for style in choices], list(WEIGH_STYLES))
        for customer, grade, expected in (
            ('000C01', None, '000C01'), ('000C01', 'A', '000C01'), (None, None, '00000901'), (None, 'A', '00000901A'),
        ):
            ENTITIES[JOB_DOCUMENT].objects.filter(pk=job.pk).update(old_cust_job_no=customer)
            ENTITIES[WEIGH_DOCUMENT].objects.filter(pk=weigh.pk).update(old_grade_id=grade)
            with patch('plugins.erp_base.pdf_job_cards.code_box', wraps=code_box) as render:
                output = self.client.get(url, {'style': 'H009', 'download': 'true'})
                self.assertEqual(output.status_code, 200, output)
                output.close()
                self.assertEqual([call.args[2] for call in render.call_args_list], [expected] * 3)
        with patch('plugins.erp_base.pdf_job_cards.code_box', wraps=code_box) as code, \
             patch('plugins.erp_base.pdf_job_cards.text_box', wraps=text_box) as text:
            output = self.client.get(url, {'style': 'H010'})
            self.assertEqual(output.status_code, 200, output)
            output.close()
            self.assertEqual([call.args[1] for call in text.call_args_list].count('00000901A'), 3)
            code.assert_not_called()

    def test_batch_label_keeps_selected_row_order_and_own_code(self):
        from ..pdf_job_cards import TUBE_DOCUMENT, code_box, text_box
        from plugins.erp_production.source_models import SourceDyeTightTubePlan

        SourceDyeTightTubePlan.objects.create(old_sheet_series='LT-TEST', old_sheet_no='PLAN-01')
        model = ENTITIES[TUBE_DOCUMENT]
        first = model.objects.create(old_sheetseries='LT-TEST', old_ltsheet_no='00LT001')
        second = model.objects.create(old_sheetseries='LT-TEST', old_ltsheet_no='00LT002')
        url = f'/api/plugins/erp/pdf/documents/{TUBE_DOCUMENT}/batch/'
        ids = f'{second.pk},{first.pk}'
        with patch('plugins.erp_base.pdf_job_cards.code_box', wraps=code_box) as codes, \
             patch('plugins.erp_base.pdf_job_cards.text_box', wraps=text_box) as text:
            response = self.client.get(url, {'style': 'H020', 'ids': ids, 'download': 'true'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual([call.args[2] for call in codes.call_args_list], ['00LT002', '00LT001'])
            self.assertEqual([call.args[1] for call in text.call_args_list].count('PLAN-01'), 2)
            response.close()
        response = self.client.get(url, {'style': 'H020', 'ids': f'{first.pk},{first.pk}'})
        self.assertEqual(response.status_code, 400)
        first.old_ltsheet_no = None
        first.save(update_fields=['old_ltsheet_no'])
        response = self.client.get(url, {'style': 'H020', 'ids': ids})
        self.assertEqual(response.status_code, 400)
        self.assertIn('第 2 条', str(response.data))

    def test_package_label_appendix_and_front_yarn_styles(self):
        from ..pdf_job_cards import JOB_DOCUMENT, WEIGH_DOCUMENT, code_box, style_key
        from ..source_context import SourceDocumentContext

        model = ENTITIES[WEIGH_DOCUMENT]
        job_model = ENTITIES[JOB_DOCUMENT]
        records = []
        for number, entry, choice in (('2', 'TwiJobSheet', 'QC05'), ('1', 'PrintJobSheet', 'QC06')):
            job = job_model.objects.create(old_sheet_no=number, old_job_sheet_type=number)
            SourceDocumentContext.objects.create(entity=job_model._meta.label, object_id=job.pk, entry_name=entry)
            row = model.objects.create(source_parent_1=job, old_job_sheet_no=number, old_bar_code='00PACK' + number)
            records.append(row)
            root = f'/api/plugins/erp/pdf/documents/{WEIGH_DOCUMENT}/{row.pk}/'
            self.assertEqual([style['id'] for style in self.client.get(root + 'styles/').data['data']['styles']
                              if style['id'] in ('QC05', 'QC06')], [choice])
        url = f'/api/plugins/erp/pdf/documents/{WEIGH_DOCUMENT}/batch/'
        ids = ','.join(str(row.pk) for row in records)
        self.assertEqual(self.client.get(url, {'style': 'QC05', 'ids': ids}).status_code, 400)
        root = f'/api/plugins/erp/pdf/documents/{WEIGH_DOCUMENT}/{records[0].pk}/'
        settings = '/api/management/print-columns/'
        for style in ('H022', 'QC02'):
            with patch('plugins.erp_base.pdf_job_cards.code_box', wraps=code_box) as codes:
                response = self.client.get(root, {'style': style})
                self.assertEqual(response.status_code, 200)
                codes.assert_not_called()
                response.close()
                self.assertEqual(self.client.put(settings, {'entry': style_key(style), 'enabled': True,
                    'printing': True, 'regions': {'slots': ['qr_page']}}, format='json').status_code, 200)
                response = self.client.get(root, {'style': style, 'download': True})
                self.assertEqual(response.status_code, 200)
                self.assertEqual([call.args[2] for call in codes.call_args_list], ['00PACK2'])
                response.close()
        for style in ('K086', 'R06'):
            config = {'entry': style_key(style), 'printing': False, 'regions': {'slots': []}}
            self.assertEqual(self.client.put(settings, {**config, 'enabled': True}, format='json').status_code, 400)
            sample = self.client.post(settings, {**config, 'enabled': False}, format='json')
            self.assertEqual(sample.status_code, 200)
            sample.close()

    def test_material_card_selects_entry_and_keeps_details_across_pages(self):
        import re
        from plugins.erp_production.source_models import SourceDyeStuffWeightDetail, SourceDyeStuffWeightPhase
        from ..pdf_job_cards import WEIGHT_DOCUMENT, code_box, text_box
        from ..source_context import SourceDocumentContext

        model = ENTITIES[WEIGHT_DOCUMENT]
        item = model.objects.create(old_sheet_series='MAT-LONG', old_sheet_no='00MAT001')
        url = f'/api/plugins/erp/pdf/documents/{WEIGHT_DOCUMENT}/{item.pk}/'
        self.assertEqual([style['id'] for style in self.client.get(url + 'styles/').data['data']['styles']], [''])
        SourceDocumentContext.objects.create(entity=model._meta.label, object_id=item.pk, entry_name='NormalStuffWeight')
        self.assertEqual([style['id'] for style in self.client.get(url + 'styles/').data['data']['styles']],
                         ['', 'K010', 'K088'])
        self.assertEqual(self.client.get(url, {'style': 'K011'}).status_code, 400)
        phase = SourceDyeStuffWeightPhase.objects.create(source_parent_1=item, old_sheet_series='MAT-LONG',
                                                        old_phase_no=1, old_phase_id='02')
        codes = [f'MAT{number:03d}' for number in range(30)]
        SourceDyeStuffWeightDetail.objects.bulk_create([
            SourceDyeStuffWeightDetail(source_parent_1=phase, old_sheet_series='MAT-LONG', old_phase_no=1,
                                       old_stuff_no=index, old_stuff_type='D', old_stuff_id=code, old_need_qty=2,
                                       old_recipe_unit=1, old_weight_unit='K')
            for index, code in enumerate(codes, 1)
        ])
        with patch('plugins.erp_base.pdf_job_cards.code_box', wraps=code_box) as qr, \
             patch('plugins.erp_base.pdf_job_cards.text_box', wraps=text_box) as text:
            response = self.client.get(url, {'style': 'K088', 'download': 'true'})
            self.assertEqual(response.status_code, 200)
            pages = len(re.findall(rb'/Type /Page\b', b''.join(response.streaming_content)))
            self.assertGreater(pages, 1)
            self.assertEqual([call.args[2] for call in qr.call_args_list], ['00MAT001'] * pages)
            self.assertEqual([call.args[1] for call in text.call_args_list if call.args[1] in codes], codes)

    def test_business_detail_has_numbers_and_aligned_totals(self):
        from decimal import Decimal
        from reportlab.platypus import Table
        from ..pdf_layout import pdf_response

        columns = [('code', '编号'), ('qty', '数量'), ('old_price', '单价'), ('old_amount', '金额')]
        rows = [{'code': '0001', 'qty': Decimal('21.000000'), 'old_price': Decimal('0.003800'),
                 'old_amount': Decimal('12.5'), 'old_line_number': '09'}]
        with patch('plugins.erp_base.pdf_layout.Table', wraps=Table) as table:
            response = pdf_response('测试业务单', columns, rows, business_detail=True,
                                    totals={'qty': Decimal('21.000000'), 'old_amount': Decimal('12.5')})
            self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))
            cells = [[cell.getPlainText() for cell in line] for line in table.call_args.args[0]]
            self.assertEqual(cells, [['序号', '编号', '数量', '单价', '金额'],
                                     ['1', '0001', '21', '0.0038', '12.50'], ['合计', '', '21', '', '12.50']])
            response = pdf_response('已有行号测试', [*columns[:1], ('old_line_number', '行号'), *columns[1:]],
                                    rows, business_detail=True, totals={'qty': Decimal('21')})
            response.close()
            cells = [[cell.getPlainText() for cell in line] for line in table.call_args.args[0]]
            self.assertEqual(cells[-1], ['', '合计', '21', '', ''])
            self.assertNotIn('序号', cells[0])

    def test_quote_print_settings_drop_legacy_currency_selection(self):
        from ..models import PdfPrintSettings
        from ..pdf_output import settings_for

        settings = settings_for(QUOTE)
        settings['regions']['head'] = ['CurrencyID', 'SheetNo', 'Linker']
        PdfPrintSettings.objects.create(entry=QUOTE, settings=settings)
        entry = next(row for row in self.client.get('/api/management/print-columns/').data['data'] if row['entry'] == QUOTE)
        self.assertEqual(entry['regions']['head'], ['SheetNo', 'Linker'])
        self.assertNotIn('CurrencyID', dict(entry['fields']['head']))
        self.assertEqual(self.client.put('/api/management/print-columns/', entry, format='json').status_code, 200)

    def test_dispatch_preview_and_a4_download(self):
        dispatch = ENTITIES[DISPATCH].objects.create(old_sheet_series='PDF-1', old_sheet_no='PDF-100',
                                                     old_customer_code='测试客户')
        detail = ENTITIES['erp_warehouse_sourcedyeprodoutdetail']
        detail.objects.create(source_parent_1=dispatch, old_detail_no='PDF-L1', old_net_kg=20,
                              old_remarks='很长的中文备注 <A&B> ' * 300)
        url = f'/api/plugins/erp/pdf/documents/{DISPATCH}/{dispatch.pk}/'
        preview = self.client.get(url, {'paper': 'a5', 'orientation': 'landscape'})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview['X-PDF-Paper'], 'a5')
        self.assertEqual(preview['X-PDF-Orientation'], 'landscape')
        self.assertTrue(b''.join(preview.streaming_content).startswith(b'%PDF'))
        export = self.client.get(url, {'download': 'true', 'paper': 'a5'})
        self.assertEqual(export['X-PDF-Paper'], 'a4')
        self.assertTrue(export['Content-Disposition'].startswith('attachment;'))
        self.assertTrue(b''.join(export.streaming_content).startswith(b'%PDF'))
        self.assertIsNone(ENTITIES[DISPATCH].objects.get(pk=dispatch.pk).old_print_times)

    def test_delivery_pdf_uses_confirmed_contact_and_company(self):
        from ..source_services import update_receipt_contact

        dispatch_model = ENTITIES[DISPATCH]
        contact_model = ENTITIES['erp_base_sourcedyepcustlinker']
        contact = contact_model.objects.create(old_customer_id='TEST-CUST', old_row_no=1,
                                               old_name='收货员', old_mobile='10000000000')
        ENTITIES['erp_base_sourcedyescorptitle'].objects.create(old_code='FACT', old_title='测试印染有限公司')
        actor = get_user_model().objects.get(username='pdf-admin')
        data = {'old_customer_id': 'TEST-CUST', 'receipt_contact': contact}
        update_receipt_contact(dispatch_model(), data, actor)
        dispatch = dispatch_model.objects.create(old_sheet_no='OUT-C', old_business_unit_id='FACT', **data)
        contact_model.objects.filter(pk=contact.pk).update(old_mobile='10000000001')

        from ..pdf_layout import pdf_response
        with patch('plugins.erp_base.pdf_output.pdf_response', wraps=pdf_response) as render:
            response = self.client.get(f'/api/plugins/erp/pdf/documents/{DISPATCH}/{dispatch.pk}/')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(render.call_args.kwargs['company'], '测试印染有限公司')
            self.assertIn(('收货手机', '10000000000'), render.call_args.kwargs['header'])
            self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))

        values = {'old_customer_id': 'OTHER'}
        update_receipt_contact(dispatch, values, actor)
        self.assertIsNone(values['receipt_contact'])
        self.assertEqual(values['receipt_mobile'], '')

    @override_settings(PUBLIC_BASE_URL='https://erp-test.example.com')
    def test_quote_share_omits_currency_from_new_and_existing_snapshots(self):
        from ..pdf_sharing import shared_document

        quote = ENTITIES[QUOTE].objects.create(old_sheet_no='Q-TEST', old_currency_id='CNY')
        response = self.client.post(f'/api/plugins/erp/pdf/share/{QUOTE}/{quote.pk}/', {'days': 1}, format='json')
        self.assertEqual(response.status_code, 200)
        share = PdfDocumentShare.objects.get(entry=QUOTE, document_id=quote.pk)
        self.assertNotIn('old_currency_id', {item['key'] for item in share.content['header']})
        share.content['header'].extend([{'key': 'old_currency_id', 'value': 'CNY'}, ['币别', 'CNY']])
        self.assertNotIn('币别', dict(shared_document(share)['header']))

    def test_receipt_totals_are_independent_of_other_quantities_and_respect_units(self):
        master = ENTITIES['erp_base_sourcedyepstuff']
        master.objects.create(old_stuff_id='PDF-KG', old_stock_unit='K')
        master.objects.create(old_stuff_id='PDF-G', old_stock_unit='g')
        receipt = ENTITIES[STUFF_RECEIPT].objects.create(old_sheet_no='MIXED-STUFF')
        detail = ENTITIES[DOCUMENTS[STUFF_RECEIPT]['detail']]
        detail.objects.create(source_parent_1=receipt, old_stuff_id='PDF-KG', old_qty=24,
                              old_pack_qty=2, old_pack_unit='箱')
        second = detail.objects.create(source_parent_1=receipt, old_stuff_id='PDF-KG', old_qty=12,
                                       old_pack_qty=3, old_pack_unit='袋')

        from ..pdf_layout import pdf_response
        url = f'/api/plugins/erp/pdf/documents/{STUFF_RECEIPT}/{receipt.pk}/'
        with patch('plugins.erp_base.pdf_output.pdf_response', wraps=pdf_response) as render:
            self.assertEqual(self.client.get(url).status_code, 200)
            self.assertEqual(render.call_args.kwargs['totals'], {'old_qty': 36})
            self.assertEqual([row[RECEIPT_UNIT] for row in render.call_args.args[2]], ['kg', 'kg'])
            detail.objects.filter(pk=second.pk).update(old_stuff_id='PDF-G', old_pack_unit='箱')
            self.assertEqual(self.client.get(url, {'download': 'true'}).status_code, 200)
            self.assertEqual(render.call_args.kwargs['totals'], {'old_pack_qty': 5})

    def test_orders_report_and_denied_output(self):
        order_line = ENTITIES['erp_sales_sourcedyeordercolor']
        order_line.objects.create(old_check_no='PDF-CHECK', old_dlv_date=timezone.now())
        url = '/api/plugins/erp/pdf/reports/orders/'
        report_url = '/api/plugins/erp/reports/orders/'
        web_columns = {item['key']: item['title'] for item in self.client.get(report_url).data['data']['columns']}
        export = self.client.get(report_url + 'export/')
        self.assertEqual(next(csv.reader(StringIO(export.content.decode('utf-8-sig')))), list(web_columns.values()))
        self.assertEqual(web_columns['Price'], str(order_line._meta.get_field('old_price').verbose_name))
        from ..pdf_layout import pdf_response
        with patch('plugins.erp_base.pdf_output.pdf_response', wraps=pdf_response) as render:
            response = self.client.get(url, {'paper': 'a5', 'orientation': 'landscape'})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))
            self.assertEqual(dict(render.call_args.args[1]), {key: web_columns[key] for key, _ in render.call_args.args[1]})
        self.client.force_authenticate(get_user_model().objects.create(username='pdf-no-permission'))
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_rejects_more_than_a_full_export(self):
        model = ENTITIES['erp_sales_sourcedyeordercolor']
        model.objects.bulk_create([model(old_check_no=f'ROW-{i}') for i in range(1001)])
        response = self.client.get('/api/plugins/erp/pdf/reports/orders/', {'download': 'true'})
        self.assertEqual(response.status_code, 400)

    def test_report_configuration_changes_preview_only_and_can_be_reset(self):
        url = '/api/management/print-columns/'
        config = next(item for item in self.client.get(url).data['data'] if item['entry'] == 'report:orders')
        config.update(paper='a5', orientation='landscape')
        self.assertEqual(self.client.put(url, config, format='json').status_code, 200)
        output = '/api/plugins/erp/pdf/reports/orders/'
        preview = self.client.get(output)
        self.assertEqual(preview['X-PDF-Paper'], 'a5')
        self.assertTrue(b''.join(preview.streaming_content).startswith(b'%PDF'))
        file = self.client.get(output, {'download': 'true'})
        self.assertEqual(file['X-PDF-Paper'], 'a4')
        self.assertTrue(b''.join(file.streaming_content).startswith(b'%PDF'))
        self.assertEqual(self.client.delete(url + '?entry=report:orders').data['data']['paper'], 'a4')

    def test_document_needs_source_and_export_scope_and_omits_denied_fields(self):
        user = get_user_model().objects.create(username='pdf-limited')
        role = Role.objects.create(name='PDF 查询', key='pdf-limited')
        user.role.add(role)
        menu = Menu.objects.create(name='PDF 测试菜单')
        detail_entry = 'erp_warehouse_sourcedyeprodoutdetail'
        for leaf, path, scope in [
            ('export', f'/api/system/{DISPATCH}/export/', 3),
            ('detail', f'/api/system/{DISPATCH}/{{id}}/', 0),
            ('lines', f'/api/system/{detail_entry}/', 3),
        ]:
            button = MenuButton.objects.create(menu=menu, name=leaf, value=leaf, api=path)
            RoleMenuButtonPermission.objects.create(role=role, menu_button=button, data_range=scope)
        model = ENTITIES[DISPATCH]
        for name, allowed in [('old_sheet_no', True), ('old_customer_code', False)]:
            field = MenuField.objects.create(menu=menu, model=model._meta.label, field_name=name, title=name)
            FieldPermission.objects.create(role=role, field=field, is_query=allowed)
        visible = model.objects.create(creator=user, old_sheet_no='ALLOW', old_customer_code='PRIVATE')
        hidden = model.objects.create(old_sheet_no='DENY')
        self.client.force_authenticate(user)
        base = f'/api/plugins/erp/pdf/documents/{DISPATCH}/'
        self.assertEqual(self.client.get(f'{base}{hidden.pk}/').status_code, 404)
        from ..pdf_layout import pdf_response
        with patch('plugins.erp_base.pdf_output.pdf_response', wraps=pdf_response) as render:
            response = self.client.get(f'{base}{visible.pk}/')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(render.call_args.kwargs['header'], [('出库单号', 'ALLOW')])
            self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))

    def test_pilot_models_pdf_and_excel_use_the_same_business_captions(self):
        def create(entity, **values):
            return ENTITIES[entity].objects.create(**values)

        sales = create('erp_sales_sourcedyeordermain', old_sheet_series='SALE-SERIES', old_sheet_no='SALE-1')
        create('erp_sales_sourcedyeordercolor', old_sheet_series=sales.old_sheet_series, old_check_no='SALE-LINE')
        dispatch = create(DISPATCH, old_sheet_no='OUT-1')
        create(DOCUMENTS[DISPATCH]['detail'], source_parent_1=dispatch, old_check_no='sale-line',
               old_contract_no='CUSTOMER-1', old_detail_no='D-01')
        receipt = create(GRAY_RECEIPT, old_sheet_no='IN-1')
        for i, field in enumerate(('old_pur_detail_no', 'old_purchase_orders'), 1):
            order = create(PURCHASE_ORDER, old_sheet_series=f'PUR-SERIES-{i}', old_sheet_no=f'PUR-{i}')
            create('erp_purchase_sourcedyepurdetail', source_parent_2=order, old_sheet_series=order.old_sheet_series,
                   old_detail_no=f'P-LINE-{i}')
            create(DOCUMENTS[GRAY_RECEIPT]['detail'], source_parent_1=receipt, old_rece_sheet_no=f'R-LINE-{i}',
                   **{field: f'p-line-{i}'})

        from ..pdf_layout import pdf_response
        for entry, item, title, reference, values in [
            (DISPATCH, dispatch, '出库单号', 'old_order_sheet_no', ['SALE-1']),
            (GRAY_RECEIPT, receipt, '入库单号', PURCHASE_ORDER_NUMBER, ['PUR-1', 'PUR-2']),
        ]:
            with self.subTest(entry=entry), patch('plugins.erp_base.pdf_output.pdf_response', wraps=pdf_response) as render:
                meta = self.client.get(f'/api/meta/{entry}/').data['data']
                self.assertEqual(next(field['title'] for field in meta['fields'] if field['key'] == 'old_sheet_no'), title)
                book = self.client.get(f'/api/system/{entry}/export/')
                self.assertEqual(book.status_code, 200)
                sheet = load_workbook(BytesIO(b''.join(book.streaming_content)), read_only=True)['数据']
                self.assertIn(title, next(sheet.values))
                for parameters, paper in [({'paper': 'a5'}, 'a5'), ({'download': 'true'}, 'a4')]:
                    response = self.client.get(f'/api/plugins/erp/pdf/documents/{entry}/{item.pk}/', parameters)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response['X-PDF-Paper'], paper)
                    self.assertIn((title, item.old_sheet_no), render.call_args.kwargs['header'])
                    self.assertEqual([row[reference] for row in render.call_args.args[2]], values)
                    self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))
                if entry == DISPATCH:
                    self.assertEqual(dict(render.call_args.args[1])['old_contract_no'], '客户单号')
                else:
                    self.assertIn(('外部送货单号', None), render.call_args.kwargs['header'])

    def test_excel_legacy_and_current_headers_cannot_remap_a_column_silently(self):
        columns = [{'key': 'receipt', 'title': '入库单号', 'aliases': ('表单编号', 'SheetNo')},
                   {'key': 'upstream', 'title': '采购订单号', 'aliases': ('入库单号',)}]
        self.assertEqual(resolve_headers(['表单编号', '采购订单号'], columns, check_title_collision=True), columns)
        with self.assertRaisesRegex(ValidationError, '该表头对应多个字段'):
            resolve_headers(['入库单号'], columns, check_title_collision=True)
        self.assertEqual(resolve_headers(['SheetNo'], columns, check_title_collision=True), [columns[0]])

    def test_registered_forms_export_a4(self):
        for entry, spec in DOCUMENTS.items():
            with self.subTest(entry=entry):
                item = ENTITIES[entry].objects.create()
                response = self.client.get(f'/api/plugins/erp/pdf/documents/{entry}/{item.pk}/', {'download': 'true'})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['X-PDF-Paper'], 'a4')
                self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))
        for report in REPORT_OUTPUTS:
            with self.subTest(report=report):
                response = self.client.get(f'/api/plugins/erp/pdf/reports/{report}/', {'download': 'true'})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))

    def test_lot_schedule_and_purchase_use_their_own_detail_relations(self):
        from ..pdf_layout import pdf_response
        long_lot = 'TUBE-LOT-' + 'A' * 65
        for entry, head_values, line_values in [
            ('erp_production_sourcedyetighttubeplan', {'old_sheet_series': 'SCHEDULE'},
             {'old_sheetseries': 'SCHEDULE', 'old_ltsheet_no': 'TUBE-001', 'old_rolls': 4, 'old_lot_no': long_lot}),
            ('erp_purchase_sourcedyepurmain', {}, {'old_detail_no': 'PURCHASE-001', 'old_qty': 8}),
        ]:
            with self.subTest(entry=entry):
                item = ENTITIES[entry].objects.create(**head_values)
                spec = DOCUMENTS[entry]
                parent = spec['parent']
                if parent != 'series':
                    line_values[parent] = item
                ENTITIES[spec['detail']].objects.create(**line_values)
                with patch('plugins.erp_base.pdf_output.pdf_response', wraps=pdf_response) as render:
                    result = self.client.get(f'/api/plugins/erp/pdf/documents/{entry}/{item.pk}/', {'download': 'true'})
                    self.assertEqual(result.status_code, 200)
                    self.assertEqual(len(render.call_args.args[2]), 1)
                    if entry == 'erp_production_sourcedyetighttubeplan':
                        self.assertEqual(render.call_args.args[2][0]['old_lot_no'], long_lot)
                    self.assertTrue(b''.join(result.streaming_content).startswith(b'%PDF'))

    @override_settings(PUBLIC_BASE_URL='https://erp-test.kyonnagato.net', API_LOG_METHODS='ALL')
    def test_web_qr_employee_access_and_customer_snapshot(self):
        dispatch = ENTITIES[DISPATCH].objects.create(old_sheet_no='SHIP-SHARE',
                                                     old_customer_code='签发时客户', old_dlv_address='内部地址')
        detail = ENTITIES['erp_warehouse_sourcedyeprodoutdetail']
        detail.objects.create(source_parent_1=dispatch, old_fabric_id='SHARE-FABRIC',
                              old_remarks='内部备注', old_net_kg=12, old_lot_no='SHIP-LOT')
        root = '/api/plugins/erp/pdf/'
        staff_url = f'{root}read/{DISPATCH}/{dispatch.pk}/'
        pdf_url = f'{root}documents/{DISPATCH}/{dispatch.pk}/'
        share_api = f'{root}share/{DISPATCH}/{dispatch.pk}/'
        anonymous = APIClient()
        self.assertEqual(anonymous.get(staff_url).status_code, 401)
        self.assertEqual(self.client.get(staff_url).status_code, 200)
        staff_pdf = self.client.get(pdf_url)
        self.assertIn(f'/s/{DISPATCH}/{dispatch.pk}'.encode(), b''.join(staff_pdf.streaming_content))
        self.assertFalse(PdfDocumentShare.objects.exists())

        signed = self.client.post(share_api, {'days': 1}, format='json')
        self.assertEqual(signed.status_code, 200)
        url = signed.data['data']['url']
        token = url.rsplit('/', 1)[-1]
        self.assertGreaterEqual(len(token), 22)
        from system.models import OperationLog
        self.assertFalse(OperationLog.objects.filter(json_result__icontains=token).exists())
        public = f'{root}shared/?token={token}'
        result = anonymous.get(public)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result['Cache-Control'], 'private, no-store')
        self.assertContains(result, 'SHARE-FABRIC')
        self.assertContains(result, 'SHIP-LOT')
        self.assertNotContains(result, '内部地址')
        self.assertNotContains(result, '内部备注')
        share = PdfDocumentShare.objects.get(token=token)
        self.assertEqual(share.content['header'][0]['key'], 'old_sheet_no')
        self.assertIn(('送货单号', 'SHIP-SHARE'), result.data['data']['header'])
        share.content['header'] = [['单号', 'SHIP-SHARE'], ['收货单位', '签发时客户']]
        share.save(update_fields=['content'])
        self.assertIn(('送货单号', 'SHIP-SHARE'), anonymous.get(public).data['data']['header'])
        from ..pdf_layout import pdf_response
        ENTITIES[DISPATCH].objects.filter(pk=dispatch.pk).update(old_customer_code='签发后的客户名')
        with patch('plugins.erp_base.pdf_output.pdf_response', wraps=pdf_response) as render:
            customer_pdf = self.client.get(pdf_url, {'customer_share': 'true'})
            self.assertIn(url.encode(), b''.join(customer_pdf.streaming_content))
            self.assertIn(('收货单位', '签发时客户'), render.call_args.kwargs['header'])
            self.assertNotIn('收货地址', dict(render.call_args.kwargs['header']))
            self.assertNotIn('old_remarks', dict(render.call_args.args[1]))
            self.assertEqual(render.call_args.args[2][0]['old_lot_no'], 'SHIP-LOT')
        other = ENTITIES[DISPATCH].objects.create(old_sheet_no='OTHER')
        self.assertEqual(self.client.get(f'{root}documents/{DISPATCH}/{other.pk}/',
                                         {'customer_share': 'true'}).status_code, 404)
        PdfDocumentShare.objects.filter(entry=DISPATCH, document_id=dispatch.pk).update(expires_at=timezone.now())
        self.assertEqual(anonymous.get(public).status_code, 404)
        signed = self.client.post(share_api, {'days': 7}, format='json')
        new_token = signed.data['data']['url'].rsplit('/', 1)[-1]
        self.assertNotEqual(token, new_token)
        self.assertEqual(self.client.delete(share_api).status_code, 200)
        self.assertEqual(anonymous.get(public).status_code, 404)
        self.assertEqual(anonymous.get(f'{root}shared/?token={new_token}').status_code, 404)
