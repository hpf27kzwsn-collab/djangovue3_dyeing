from celery import shared_task
from contextlib import ExitStack
from gzip import open as gzip_open
from hashlib import md5
from django.core.files import File
from kombu.utils.json import loads
from tempfile import TemporaryFile
from .models import DownloadCenter
from .excel import write_workbook


@shared_task
def export_file(item_id, rows, columns=None):
    item = DownloadCenter.objects.get(pk=item_id)
    if item.task_status == 2:
        return item.url.url
    snapshot = rows if columns is None else None
    item.task_status = 1
    item.save(update_fields=['task_status'])
    try:
        with ExitStack() as stack:
            if snapshot is not None:
                source = stack.enter_context(item.url.storage.open(snapshot, 'rb'))
                data = stack.enter_context(gzip_open(source, 'rt', encoding='utf-8'))
                columns = loads(next(data))
                rows = map(loads, data)
            output = stack.enter_context(TemporaryFile())
            write_workbook(rows, columns, output)
            item.size = output.tell()
            output.seek(0)
            digest = md5()
            for chunk in iter(lambda: output.read(65536), b''):
                digest.update(chunk)
            item.md5sum = digest.hexdigest()
            output.seek(0)
            item.file_name = f'export-{item.pk}.xlsx'
            item.url.save(item.file_name, File(output), save=False)
        item.task_status = 2
        item.save()
    except Exception:
        item.task_status = 3
        item.save(update_fields=['task_status'])
        raise
    finally:
        if snapshot is not None:
            item.url.storage.delete(snapshot)
    return item.url.url
