from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from openpyxl import load_workbook
from rest_framework.test import APIClient

from system.excel_fields import UPDATE_KEY
from system.models import DownloadCenter, Users
from system.tasks import export_file
from .models import PurchaseLinePricing, SourceDyePurDetail, SourceDyePurMain
from .pricing import origin


def cells(stream):
    book = load_workbook(stream, read_only=True)
    try:
        return list(book['数据'].values)
    finally:
        book.close()


class PurchaseExportTests(TestCase):
    client_class = APIClient
    url = '/api/system/erp_purchase_sourcedyepurdetail/'

    def setUp(self):
        self.client.force_authenticate(Users.objects.create(username='excel-pricing', is_superuser=True))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        settings = self.settings(MEDIA_ROOT=folder.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def test_export_snapshot_and_update_at_batch_boundary(self):
        head = SourceDyePurMain.objects.create(old_sheet_series='XLS-1')
        SourceDyePurDetail.objects.create(old_detail_no='EXCLUDED')
        lines = SourceDyePurDetail.objects.bulk_create([
            SourceDyePurDetail(source_parent_2=head, old_detail_no=f'D-{i:04d}') for i in range(2001)
        ])
        for line in (lines[0], *lines[-3:]):
            PurchaseLinePricing.objects.create(**origin(line), pricing_unit='kg')
        for size in (1999, 2000, 2001):
            with self.subTest(size=size):
                params = f'?ordering=id&id__gte={lines[0].pk}&id__lte={lines[size - 1].pk}'
                for action in ('export', 'update_template', 'async_export'):
                    path = self.url + action + '/' + params
                    with patch('application.celery.app.send_task') as send, CaptureQueriesContext(connection) as queries:
                        send.return_value.id = 'snapshot-test'
                        response = self.client.post(path) if action == 'async_export' else self.client.get(path)
                    self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
                    lookups = sum(PurchaseLinePricing._meta.db_table in q['sql'] for q in queries)
                    self.assertEqual(lookups, 1 if size <= 2000 else 2)
                    if action == 'async_export':
                        pk, snapshot = send.call_args.kwargs['args']
                        item = DownloadCenter.objects.get(pk=pk)
                        self.assertTrue(item.url.storage.exists(snapshot))
                        export_file.run(pk, snapshot)
                        item.refresh_from_db()
                        self.assertEqual(item.task_status, 2)
                        self.assertFalse(item.url.storage.exists(snapshot))
                        with item.url.open('rb') as stream:
                            self.assertEqual(cells(stream), exported)
                        continue
                    with BytesIO(b''.join(response.streaming_content)) as stream:
                        values = cells(stream)
                    self.assertEqual(len(values), size + 1)
                    if action == 'export':
                        exported = values
                        for i in (0, size - 1):
                            self.assertIn(lines[i].old_detail_no, values[i + 1])
                            self.assertIn('kg', values[i + 1])
                    else:
                        index = values[0].index(UPDATE_KEY)
                        self.assertEqual([str(row[index]) for row in values[1:]], [str(x.pk) for x in lines[:size]])

    def test_failed_delivery_discards_snapshot(self):
        with patch('application.celery.app.send_task', side_effect=RuntimeError('offline')) as send:
            with self.assertRaisesRegex(RuntimeError, 'offline'):
                self.client.post(self.url + 'async_export/')
        pk, snapshot = send.call_args.kwargs['args']
        item = DownloadCenter.objects.get(pk=pk)
        self.assertEqual(item.task_status, 3)
        self.assertFalse(item.url.storage.exists(snapshot))
