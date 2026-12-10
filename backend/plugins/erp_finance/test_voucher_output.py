import re
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from unittest.mock import patch
from zipfile import ZipFile

from django.apps import apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from openpyxl import load_workbook
from PIL import Image
from rest_framework.test import APIClient

from plugins.erp_base.models import BusinessAction, SourceDyeAttachment
from system.catalog import ENTITIES
from system.models import FieldPermission, Menu, MenuButton, MenuField, Role, RoleMenuButtonPermission, Users

from . import archive, period_end, posting
from .attachments import SOURCE_FIELDS
from .initialize import load
from .models import Account, AuxCategory, AuxItem, CashBankAccount, Voucher, VoucherAttachment, VoucherGenerationLog, VoucherRule
from .source_adapters import SOURCES
from .tests import ROOT, document, finance_access, master


class OutputFixture:
    client_class = APIClient

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.files = Path(directory, 'finance')
        self.source_files = Path(directory, 'source')
        self.enterContext(self.settings(FINANCE_FILES_ROOT=self.files, FINANCE_SOURCE_FILES_ROOT=self.source_files))
        load()
        self.book, self.period, self.word = master()
        self.maker = Users.objects.create(username='p7-maker', name='制单测试', is_superuser=True)
        self.reviewer = Users.objects.create(username='p7-reviewer', name='审核测试', is_superuser=True)
        self.other = Users.objects.create(username='p7-other')
        self.cash = Account.objects.get(book=self.book, code='1001')
        self.equity = Account.objects.get(book=self.book, code='4001')

    def call(self, method, path, data=None, *, actor=None, status=200, multipart=False):
        self.client.force_authenticate(actor or self.maker)
        response = getattr(self.client, method)(ROOT + path, data, format='multipart' if multipart else 'json')
        self.assertEqual(response.status_code, status, getattr(response, 'data', response))
        return response

    def make(self, **details):
        return self.call('post', 'vouchers/', {
            **document(self.period, self.word, self.cash, self.equity, amount='120.50'), **details,
        }).data['data']['id']

    def upload(self, pk, name, content, status=200):
        return self.call('post', f'vouchers/{pk}/attachments/', {'file': SimpleUploadedFile(name, content)},
                         multipart=True, status=status)

    def post(self, pk):
        for action in ('audit', 'post'):
            self.call('post', f'vouchers/{pk}/{action}/', {}, actor=self.reviewer)

    def stream(self, response):
        return b''.join(response.streaming_content)

    def assert_voucher_a5_landscape(self, content):
        self.assertTrue(content.startswith(b'%PDF'))
        page_count = len(re.findall(rb'/Type /Page\b', content))
        boxes = re.findall(rb'/MediaBox\s*\[([^\]]+)\]', content)
        self.assertGreater(page_count, 0)
        self.assertEqual([box.split() for box in boxes], [[b'0', b'0', b'595.2756', b'419.5276']] * page_count)
        return page_count


class VoucherOutputTests(OutputFixture, TestCase):
    def test_finance_statement_has_a4_pdf_download_through_existing_export(self):
        response = self.call('get', 'reports/balance-sheet-2019/export/',
                             {'period': self.period.pk, 'file': 'pdf'})
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response['Content-Disposition'].startswith('attachment;'))
        self.assertRegex(self.stream(response), rb'/MediaBox\s*\[\s*0\s+0\s+595\.2756\s+841\.8898\s*\]')

    def test_upload_extension_allowlist_preserves_preview_and_original_download(self):
        pk = self.make()
        with patch('plugins.erp_finance.attachments.storage') as storage:
            for name in ('文件.HTML', '文件.svg', '文件.pdf.exe', '文件.sh', '无后缀'):
                with self.subTest(name=name):
                    response = self.upload(pk, name, b'attachment fixture', status=400)
                    self.assertIn('不支持该凭证附件扩展名', str(response.data))
            storage.assert_not_called()
        self.assertFalse(VoucherAttachment.objects.filter(voucher_id=pk).exists())

        image = BytesIO()
        Image.new('RGB', (1, 1), 'white').save(image, format='PNG')
        for suffix, content, media in (
            ('PDF', b'%PDF-1.4\n% preview sample', 'application/pdf'),
            ('PNG', image.getvalue(), 'image/png'),
            ('ofd', b'ofd attachment fixture', 'application/octet-stream'),
            ('xml', b'<doc/>', 'application/octet-stream'),
        ):
            with self.subTest(suffix=suffix):
                item = self.upload(pk, f'原件.{suffix}', content).data['data']
                response = self.call('get', f'vouchers/{pk}/attachments/{item["id"]}/', {'preview': '1'})
                self.assertEqual(response['Content-Type'], media)
                self.assertEqual(self.stream(response), content)

    def test_archive_reports_postgresql_requirement(self):
        with patch.object(archive.connection, 'vendor', 'sqlite'):
            response = self.call('get', 'period-end/archive/', {'period': self.period.pk}, status=400)
        self.assertIn('归档需要 PostgreSQL 数据库', str(response.data))

    def test_attachment_scope_private_storage_and_editable_state(self):
        pk, other_pk = self.make(attachment_count=3), self.make()
        path = f'vouchers/{pk}/attachments/'
        with self.settings(ATTACHMENT_UPLOAD_MAX_MB=0):
            self.upload(pk, '超限.pdf', b'%PDF-1.4', status=400)
        content = b'%PDF-1.4\n% sample upload'
        row = self.upload(pk, '纸质原件.pdf', content).data['data']
        attachment = VoucherAttachment.objects.get(pk=row['id'])
        file_path = path + str(attachment.pk) + '/'
        self.assertEqual((attachment.creator_id, attachment.voucher.attachment_count), (self.maker.pk, 3))
        self.assertEqual(self.call('get', path).data['data']['electronic_count'], 1)
        response = self.call('get', file_path, {'preview': '1'})
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertEqual(self.stream(response), content)
        self.assertNotIn('erp_finance_voucherattachment', ENTITIES)
        self.assertEqual(self.client.get(f'/media/{attachment.storage_key}').status_code, 404)
        self.call('get', f'vouchers/{other_pk}/attachments/{attachment.pk}/', status=404)
        finance_access(self.other, 'finance_vouchers:detail', 'finance_vouchers:attachments')
        self.call('get', path, actor=self.other)
        self.call('get', file_path, actor=self.other, status=403)
        self.call('delete', file_path, actor=self.other, status=403)
        self.post(pk)
        self.upload(pk, '额外.xml', b'<xml/>', status=400)
        self.call('delete', file_path, status=400)
        self.call('post', f'vouchers/{pk}/unpost/', {'reason': '复核原件'})
        self.call('delete', file_path, status=400)
        self.call('post', f'vouchers/{pk}/unaudit/', {})
        with self.captureOnCommitCallbacks(execute=True):
            self.call('delete', file_path)
        self.assertFalse((self.files / attachment.storage_key).exists())
        self.assertEqual(self.call('get', path).data['data']['electronic_count'], 0)
        xml = self.upload(pk, '原始.xml', b'<xml/>').data['data']
        response = self.call('get', path + str(xml['id']) + '/', {'preview': 1})
        self.assertTrue(response['Content-Disposition'].startswith('attachment'))
        self.assertEqual(self.stream(response), b'<xml/>')

    def test_source_original_checks_business_detail_data_and_field_grants(self):
        pk = self.make()
        Voucher.objects.filter(pk=pk).update(is_readonly_source=True)
        delivery = apps.get_model(SOURCES['delivery'].head)
        head = delivery.objects.create(old_sheet_series='P7-1')
        VoucherGenerationLog.objects.create(
            voucher_id=pk, rule=VoucherRule.objects.get(book=self.book, code='delivery'),
            source_model=delivery._meta.label, source_pk=head.pk, idempotency_key='p7-test', allocated_amount='120.50',
        )
        old_file = SourceDyeAttachment.objects.create(
            old_id='p7-file', old_data_table_name='dye.ProdOut', old_field_values='P7-1',
            old_file_path='原单.xml', old_file_name='原单.xml', old_file_size=6, creator=self.maker,
        )
        original = self.source_files / 'local' / 'dye' / delivery.SOURCE_TABLE / 'P7-1' / '原单.xml'
        original.parent.mkdir(parents=True)
        original.write_bytes(b'<x/>\r\n')
        self.upload(pk, '禁止.pdf', b'%PDF-1.4', status=400)
        listing = f'vouchers/{pk}/attachments/'
        download = f'vouchers/{pk}/source-attachments/{old_file.pk}/'
        self.assertEqual(self.call('get', listing).data['data']['source_files'][0]['name'], '原单.xml')
        self.assertEqual(self.stream(self.call('get', download)), b'<x/>\r\n')
        finance_access(self.other, 'finance_vouchers:detail', 'finance_vouchers:attachments',
                       'finance_vouchers:attachment-source')
        self.call('get', download, actor=self.other, status=404)
        role = Role.objects.create(key='p7-source', name='原业务查看')
        self.other.role.add(role)
        menu = Menu.objects.create(name='原业务权限验收')
        for model in (delivery, SourceDyeAttachment):
            entity = f'{model._meta.app_label}_{model._meta.model_name}'
            button, _ = MenuButton.objects.get_or_create(value=entity + ':detail', defaults={
                'menu': menu, 'name': '详情', 'api': f'/api/system/{entity}/{{id}}/', 'method': 0,
            })
            RoleMenuButtonPermission.objects.create(role=role, menu_button=button, data_range=3 if model == delivery else 0)
            fields = ('old_sheet_series',) if model == delivery else SOURCE_FIELDS
            for item in MenuField.objects.filter(model=model._meta.label, field_name__in=fields).exclude(field_name='old_file_name'):
                FieldPermission.objects.create(role=role, field=item, is_query=True)
        label = SourceDyeAttachment._meta.label
        field = MenuField.objects.filter(model=label, field_name='old_file_name').first()
        if field is None:
            field = MenuField.objects.create(menu=menu, model=label, field_name='old_file_name')
        self.call('get', download, actor=self.other, status=404)
        FieldPermission.objects.create(role=role, field=field, is_query=True)
        self.call('get', download, actor=self.other, status=404)
        SourceDyeAttachment.objects.filter(pk=old_file.pk).update(creator=self.other)
        self.assertEqual(self.stream(self.call('get', download, actor=self.other)), original.read_bytes())
        SourceDyeAttachment.objects.filter(pk=old_file.pk).update(old_file_path='../../其他凭证.xml')
        self.call('get', download, actor=self.other, status=404)

    def test_single_batch_pdf_dimension_pagination_and_formal_status(self):
        items = [AuxItem.objects.create(category=category, code='长编码', name='核算项目长名称' * 13)
                 for category in AuxCategory.objects.filter(book=self.book)]
        doc = document(self.period, self.word, self.cash, self.equity, amount='-123.45', items=[item.pk for item in items])
        doc['summary'] = '染色加工车间产量及材料归集的中文摘要' * 9
        doc['lines'] *= 4
        pk = self.call('post', 'vouchers/', doc).data['data']['id']
        pdf = f'vouchers/{pk}/pdf/'
        self.call('get', pdf, status=400)
        preview = self.stream(self.call('get', pdf + 'preview/', {'paper': 'a4', 'orientation': 'portrait'}))
        pages = self.assert_voucher_a5_landscape(preview)
        self.assertGreater(pages, 1)
        self.post(pk)
        formal = self.stream(self.call('get', pdf))
        batch = self.stream(self.call('get', 'vouchers/pdf/', {'period': self.period.pk}))
        self.assertEqual(self.assert_voucher_a5_landscape(formal), pages)
        self.assertEqual(self.assert_voucher_a5_landscape(batch), pages)
        self.call('post', f'vouchers/{pk}/unpost/', {'reason': '反过账后停止正式套打'})
        self.call('get', pdf, status=400)


class PeriodArchiveTests(OutputFixture, TransactionTestCase):
    def test_archive_permissions_deduplication_and_consistent_concurrent_reopen(self):
        pk = self.make(attachment_count=2)
        contents = b'<xml>original</xml>'
        first = self.upload(pk, '=原件.xml', contents).data['data']
        self.upload(pk, '同内容.xml', contents)
        missing = self.upload(pk, '遗失.ofd', b'lost').data['data']
        (self.files / VoucherAttachment.objects.get(pk=missing['id']).storage_key).unlink()
        self.post(pk)
        query = {'period': self.period.pk}
        self.call('get', 'period-end/archive/', query, status=400)
        cash = CashBankAccount.objects.get(book=self.book, account=self.cash)
        self.call('post', 'cash-journals/import/', {**query, 'cash_account': cash.pk})
        self.call('post', 'period-end/close/', query)
        self.call('get', 'period-end/archive/', query, actor=self.other, status=403)
        finance_access(self.other, archive.ARCHIVE, 'finance_chronology:query', 'finance_chronology:export',
                       'finance_vouchers:detail', 'finance_vouchers:pdf-print')
        restricted = self.stream(self.call('get', 'period-end/archive/', query, actor=self.other))
        with ZipFile(BytesIO(restricted)) as bundle:
            self.assertEqual(set(bundle.namelist()), {'账表/凭证序时账.xlsx', archive.PDF_NAME, '归档清单.xlsx'})
            self.assertEqual(self.assert_voucher_a5_landscape(bundle.read(archive.PDF_NAME)), 1)
            workbook = load_workbook(BytesIO(bundle.read('归档清单.xlsx')))
            names = list(workbook.active.values)
            self.assertNotIn(first['name'], str(names))
            self.assertNotIn(missing['name'], str(names))

        read_period = archive.read_period

        def reopen_and_unpost():
            try:
                period_end.reopen(self.book.pk, self.reviewer, {**query, 'reason': '归档期间并发反月结'})
                self.assertEqual(Voucher.objects.get(pk=pk).status, 'posted')
                posting.transition(self.book.pk, pk, 'unpost', self.reviewer, '独立反过账')
            finally:
                connections.close_all()

        def after_snapshot(*args):
            self.assertTrue(connection.in_atomic_block)
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('transaction_isolation'), current_setting('transaction_read_only')")
                self.assertEqual(cursor.fetchone(), ('repeatable read', 'on'))
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(reopen_and_unpost).result(timeout=15)
            return read_period(*args)

        files = []

        def track_file(*args, **kwargs):
            stream = TemporaryFile(*args, **kwargs)
            files.append(stream)
            return stream

        with patch.object(archive, 'read_period', side_effect=after_snapshot), \
                patch.object(archive, 'TemporaryFile', side_effect=track_file):
            response = self.call('get', 'period-end/archive/', query)
            self.assertFalse(files[0].closed)
            exported = self.stream(response)
            self.assertTrue(all(stream.closed for stream in files))
        self.assertEqual(Voucher.objects.get(pk=pk).status, 'audited')
        self.call('get', 'period-end/archive/', query, status=400)
        with ZipFile(BytesIO(exported)) as bundle:
            paths = bundle.namelist()
            self.assertEqual(len([path for path in paths if path.startswith('账表/')]), 6)
            originals = [path for path in paths if path.startswith('原件/')]
            self.assertEqual(len(originals), 1)
            self.assertEqual(bundle.read(originals[0]), contents)
            self.assertEqual(self.assert_voucher_a5_landscape(bundle.read(archive.PDF_NAME)), 1)
            manifest = load_workbook(BytesIO(bundle.read('归档清单.xlsx'))).active
            records = [row for row in manifest.values if row[0] == '原件']
            self.assertEqual([row[7] for row in records], [originals[0], originals[0], None])
            self.assertIn('缺失', records[-1][8])
            self.assertEqual(next(cell.data_type for row in manifest for cell in row if cell.value == first['name']), 's')
            chronology = load_workbook(BytesIO(bundle.read('账表/凭证序时账.xlsx'))).active
            header, first_entry, *_ = list(chronology.values)
            self.assertEqual(first_entry[header.index('状态')], 'posted')
            debit = chronology.cell(2, header.index('借方') + 1)
            self.assertEqual((debit.value, debit.number_format), (120.5, '0.00'))
        log = BusinessAction.objects.filter(entity=self.period._meta.label, object_id=self.period.pk,
                                            action='period_archive').latest('pk')
        self.assertEqual((log.after['vouchers'], log.after['reports'], log.after['originals']), (1, 6, 1))
