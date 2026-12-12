import json
from collections import defaultdict
from contextlib import ExitStack
from hashlib import sha256
from itertools import islice
from shutil import copyfileobj
from tempfile import TemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from django.db import connection, transaction
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils.timezone import localtime
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from rest_framework.exceptions import ValidationError

from . import period_end
from .access import FinanceDenied, access_record, access_value, grant_for
from .attachments import FILE, SOURCE, Original, local_original, open_original, source_originals
from .models import AccountingPeriod, Voucher, VoucherAttachment
from .phase4_api import PeriodInput
from .reports import REPORTS
from .views import FinanceView, Ledger, company_name, validated
from .voucher_pdf import PRINT, formal_vouchers, render_pdf, voucher_number, voucher_pdf_data


ARCHIVE = 'finance_period_end:archive'
ARCHIVE_REPORTS = ('chronology', 'general-ledger', 'account-balances', 'account-details',
                   'balance-sheet-2019', 'income-statement-2019')
PDF_NAME = '记账凭证.pdf'
BATCH_SIZE = 100


def read_period(spool, files, book, period, grant, user):
    """Write report files and the input for the PDF and manifest from the same snapshot."""
    reports = []
    for key in ARCHIVE_REPORTS:
        allowed = grant.allows(f'finance_{key}:export')
        if not allowed:
            reports.append((REPORTS[key], None))
            continue
        params = {'period': period.pk, 'status': Voucher.Status.POSTED}
        stream = files.enter_context(Ledger(report=key, export=True).produce(book, grant, params))
        reports.append((REPORTS[key], stream))

    counts = {'vouchers': 0, 'reports': sum(stream is not None for _, stream in reports)}
    may_print, may_read_files, may_read_source = (grant.allows(action) for action in (PRINT, FILE, SOURCE))
    if not (may_print or may_read_files or may_read_source):
        return reports, counts
    vouchers = formal_vouchers(book, period).iterator(chunk_size=BATCH_SIZE)
    while batch := list(islice(vouchers, BATCH_SIZE)):
        own = defaultdict(list)
        if may_read_files:
            rows = VoucherAttachment.objects.filter(voucher_id__in=[item.pk for item in batch])
            for row in rows:
                own[row.voucher_id].append(local_original(row))
        source, gaps = source_originals(batch, user) if may_read_source else ({}, {})
        for voucher in batch:
            issues = list(dict.fromkeys(gaps.get(voucher.pk, [])))
            if not may_read_files:
                issues.append('未授权读取凭证电子附件。')
            if voucher.is_readonly_source and not may_read_source:
                issues.append('未授权读取源单电子附件。')
            originals = [*own[voucher.pk], *source.get(voucher.pk, [])]
            if voucher.attachment_count and not originals and not issues:
                issues.append('有登记附件，未找到电子原件。')
            row = {
                'id': voucher.pk, 'number': voucher_number(voucher), 'date': voucher.voucher_date.isoformat(),
                'pdf': voucher_pdf_data(voucher) if may_print else None,
                'originals': [item.spool_record() for item in originals],
                'issues': issues,
            }
            spool.write(json.dumps(row, ensure_ascii=False) + '\n')
        counts['vouchers'] += len(batch)
    return reports, counts


def snapshot(spool, files, book, period_id, user):
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute('SELECT transaction_timestamp()')
            captured = localtime(cursor.fetchone()[0])
        record = None if user.is_superuser else access_record()
        grant = grant_for(user, access_value(record))
        if not grant or not grant.allows(ARCHIVE):
            raise FinanceDenied('当前角色没有期间归档权限。')
        book.refresh_from_db()
        period = get_object_or_404(AccountingPeriod, book=book, pk=period_id)
        if not period.is_closed:
            raise ValidationError('只能归档已结账期间。')
        reports, counts = read_period(spool, files, book, period, grant, user)
        if grant.allows('finance_period_end:cost-lines'):
            from .models import InventoryCostRun
            period.inventory_snapshot = InventoryCostRun.objects.filter(period=period,status='confirmed').values(
                'version','fingerprint','confirmed_at','confirmed_by_id','closing','snapshot').first()
        return period, captured, company_name(book), grant.allows(PRINT), reports, counts


def records(spool):
    spool.seek(0)
    return map(json.loads, spool)


def safe_zip_name(name):
    return ''.join('_' if ch in '<>:"/\\|?*' or ord(ch) < 32 else ch for ch in name).strip(' .') or '原件'


def add_original(archive, original, seen):
    digest = sha256()
    size = 0
    with TemporaryFile() as copy:
        try:
            with open_original(original) as stream:
                while data := stream.read(1024 * 1024):
                    digest.update(data)
                    size += len(data)
                    copy.write(data)
        except OSError:
            return '', '原件缺失或无法读取。'
        if original.size is not None and size != original.size:
            return '', '原件大小与登记不符，待核对。'
        key = digest.hexdigest()
        if key not in seen:
            link = f'原件/{len(seen) + 1:06d}-{safe_zip_name(original.name)}'
            copy.seek(0)
            with archive.open(link, 'w', force_zip64=True) as output:
                copyfileobj(copy, output)
            seen[key] = link
    return seen[key], ''


def append(sheet, values):
    cells = [WriteOnlyCell(sheet, value=value) for value in values]
    for cell in cells:
        if isinstance(cell.value, str):
            cell.data_type = 's'
    sheet.append(cells)


def package(output, spool, book, period, captured, company, may_print, reports):
    manifest = Workbook(write_only=True)
    sheet = manifest.create_sheet('归档清单')
    sheet.freeze_panes = 'A4'
    for column, width in zip('ABCDEFGHI', (14, 14, 20, 17, 17, 14, 33, 55, 50)):
        sheet.column_dimensions[column].width = width
    append(sheet, ['账套', book.code, book.name, '编制单位', company])
    append(sheet, ['会计期间', f'{period.year}-{period.month:02d}', '取数时间', captured.isoformat(timespec='seconds')])
    append(sheet, ['类别', '凭证 ID', '凭证字号', '凭证日期', '原件来源', '原件 ID', '原件名称', '包内路径', '说明'])
    seen = {}
    gaps = 0
    with ZipFile(output, mode='w', compression=ZIP_DEFLATED) as archive:
        if getattr(period,'inventory_snapshot',None):
            archive.writestr('月末库存计价与例外确认.json', json.dumps(period.inventory_snapshot,ensure_ascii=False,
                                                           default=str,indent=2).encode('utf-8'))
        for title, stream in reports:
            name = f'{title}.xlsx'
            link = f'账表/{name}' if stream is not None else ''
            if stream is not None:
                with archive.open(link, mode='w', force_zip64=True) as xlsx:
                    copyfileobj(stream, xlsx)
            else:
                gaps += 1
            append(sheet, ['账表', '', '', '', '', '', title, link, '' if stream is not None else '未获该账表查询或导出授权。'])
        if may_print:
            with archive.open(PDF_NAME, mode='w', force_zip64=True) as pdf:
                render_pdf(pdf, company, (row['pdf'] for row in records(spool)))
        for row in records(spool):
            voucher = [row['id'], row['number'], row['date']]
            append(sheet, ['凭证', *voucher, '', '', '', PDF_NAME if may_print else '', ''])
            for issue in row['issues']:
                gaps += 1
                append(sheet, ['缺口', *voucher, '', '', '', '', issue])
            for record in row['originals']:
                original = Original(**record)
                link, issue = add_original(archive, original, seen)
                gaps += bool(issue)
                source = '源单原件' if original.kind == 'source' else '凭证原件'
                append(sheet, ['原件', *voucher, source, original.id, original.name, link, issue])
        if not may_print:
            gaps += 1
            append(sheet, ['缺口', '', '', '', '', '', '', '', '未获凭证查询或正式套打授权。'])
        with archive.open('归档清单.xlsx', mode='w', force_zip64=True) as index:
            manifest.save(index)
    return {'originals': len(seen), 'gaps': gaps}


class PeriodArchive(FinanceView):
    def get(self, request):
        if connection.vendor != 'postgresql':
            raise ValidationError('已结账期间归档需要 PostgreSQL 数据库。')
        period_id = validated(PeriodInput, request.query_params)['period']
        book = self.book()
        output = TemporaryFile()
        try:
            with TemporaryFile(mode='w+', encoding='utf-8') as spool, ExitStack() as files:
                period, captured, company, may_print, reports, counts = snapshot(spool, files, book, period_id, request.user)
                result = package(output, spool, book, period, captured, company, may_print, reports)
            period_end.period_log(period, request.user, 'period_archive', {},
                                  {**counts, **result, 'as_of': captured.isoformat()})
            output.seek(0)
            filename = f'{book.code}-{period.year}-{period.month:02d}-归档.zip'
            response = FileResponse(output, as_attachment=True, filename=filename, content_type='application/zip')
        except Exception:
            output.close()
            raise
        response['Cache-Control'] = 'private, no-store'
        return response
