from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryFile

from django.db.models import Prefetch
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A5, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from rest_framework.exceptions import ValidationError

from core.responses import success

from .models import AccountingPeriod, Voucher, VoucherLine
from .phase4_api import PeriodInput
from .posting import ZERO
from .views import FinanceView, company_name, period_options, validated


PREVIEW = 'finance_vouchers:pdf-preview'
PRINT = 'finance_vouchers:pdf-print'
PAGE = landscape(A5)
FONT = 'NotoSansSC'
INK = HexColor('#16242b')
MUTED = HexColor('#455a64')
GRID = HexColor('#a7b4bb')
TINT = HexColor('#edf2f5')
RED = HexColor('#a32525')
MARGIN = 8 * mm
TOP = PAGE[1] - 93
BOTTOM = 42
LEADING = 12
BODY = 9
WIDTHS = tuple(width * mm for width in (49, 51, 47, 23.5, 23.5))
EDGE = PAGE[0] - MARGIN
CAPTIONS = ('摘要', '会计科目', '核算项目', '借方金额', '贷方金额')


def voucher_rows(book):
    lines = VoucherLine.objects.select_related('account').prefetch_related('aux_links__category')
    return Voucher.objects.filter(book=book).select_related(
        'voucher_word', 'period', 'creator', 'auditor', 'poster',
    ).prefetch_related(Prefetch('lines', queryset=lines))


def formal_vouchers(book, period):
    return voucher_rows(book).filter(period=period, status=Voucher.Status.POSTED, voided_at__isnull=True).order_by(
        'period__year', 'period__month', 'voucher_word_id', 'voucher_no', 'pk',
    )


def display_user(user):
    return (user.name or user.username) if user else ''


def voucher_number(voucher):
    number = voucher.voucher_no if voucher.voucher_no is not None else '草稿'
    return f'{voucher.voucher_word.name} {number}'


def voucher_pdf_data(voucher):
    rows = list(voucher.lines.all())
    return {
        'number': voucher_number(voucher), 'date': voucher.voucher_date.isoformat(),
        'draft': '已作废' if voucher.voided_at else (
            voucher.get_status_display() if voucher.status != Voucher.Status.POSTED else ''
        ),
        'attachment_count': voucher.attachment_count,
        'creator': display_user(voucher.creator), 'auditor': display_user(voucher.auditor),
        'poster': display_user(voucher.poster),
        'rows': [
            (row.summary or voucher.summary, f'{row.account.code} {row.account.name}',
             '\n'.join(f'{link.category.name} {link.code} {link.name}' for link in sorted(
                 row.aux_links.all(), key=lambda link: link.category_id
             )), f'{row.debit:.2f}', f'{row.credit:.2f}')
            for row in rows
        ],
        'debit': f'{sum((row.debit for row in rows), ZERO):.2f}',
        'credit': f'{sum((row.credit for row in rows), ZERO):.2f}',
    }


@lru_cache(maxsize=1)
def register_font():
    pdfmetrics.registerFont(TTFont(FONT, str(Path(__file__).parent / 'fonts' / 'NotoSansSC.ttf')))


def wrap(value, width, size):
    for paragraph in value.split('\n'):
        line = ''
        occupied = 0
        for character in paragraph:
            advance = pdfmetrics.stringWidth(character, FONT, size)
            if line and occupied + advance > width:
                yield line
                line, occupied = '', 0
            line += character
            occupied += advance
        yield line


def label(pdf, x, y, value, size=BODY, color=INK, align='left'):
    pdf.setFont(FONT, size)
    pdf.setFillColor(color)
    if align == 'right':
        pdf.drawRightString(x, y, value)
    elif align == 'center':
        pdf.drawCentredString(x, y, value)
    else:
        pdf.drawString(x, y, value)


def grid_row(pdf, top, height, cells, *, heading=False, tint=False):
    bottom = top - height
    if tint:
        pdf.setFillColor(TINT)
        pdf.rect(MARGIN, bottom, EDGE - MARGIN, height, fill=1, stroke=0)
    pdf.setStrokeColor(GRID)
    pdf.setLineWidth(0.45)
    x = MARGIN
    for column, (width, contents) in enumerate(zip(WIDTHS, cells)):
        pdf.line(x, top, x, bottom)
        for index, value in enumerate(contents):
            y = top - 12 - index * LEADING
            if column >= 3 and not heading:
                measured = pdfmetrics.stringWidth(value, FONT, BODY)
                size = BODY * min(1, (width - 10) / measured) if measured else BODY
                label(pdf, x + width - 5, y, value, size, RED if value.startswith('-') else INK, 'right')
            else:
                label(pdf, x + 5, y, value)
        x += width
    pdf.line(EDGE, top, EDGE, bottom)
    pdf.line(MARGIN, bottom, EDGE, bottom)
    return bottom


def page_header(pdf, company, voucher, page):
    label(pdf, PAGE[0] / 2, TOP + 59, '记账凭证', 20, align='center')
    if voucher['draft']:
        pdf.setFillColor(RED)
        pdf.roundRect(EDGE - 102, TOP + 50, 102, 20, 3, fill=1, stroke=0)
        label(pdf, EDGE - 51, TOP + 56, f'预览 · {voucher["draft"]}', 10, white, 'center')
    for index, line in enumerate(wrap(f'编制单位  {company}', 365, 9)):
        if index == 2:
            break
        label(pdf, MARGIN, TOP + 33 - index * 12, line, color=MUTED)
    label(pdf, EDGE, TOP + 33, f'凭证字号  {voucher["number"]}', align='right')
    label(pdf, EDGE, TOP + 21, f'日  期  {voucher["date"]}', align='right')
    label(pdf, MARGIN, TOP + 8, f'登记附件  {voucher["attachment_count"]} 张', color=MUTED)
    label(pdf, EDGE, TOP + 8, f'本凭证第 {page} 页', color=MUTED, align='right')
    label(pdf, MARGIN, 24, f'制单  {voucher["creator"]}', size=8)
    label(pdf, MARGIN + (EDGE - MARGIN) / 3, 24, f'审核  {voucher["auditor"]}', size=8)
    label(pdf, MARGIN + 2 * (EDGE - MARGIN) / 3, 24, f'过账  {voucher["poster"]}', size=8)
    pdf.setStrokeColor(GRID)
    pdf.line(MARGIN, TOP, EDGE, TOP)
    return grid_row(pdf, TOP, 19, [(caption,) for caption in CAPTIONS], heading=True, tint=True)


def draw_voucher(pdf, company, voucher):
    page = 1
    top = page_header(pdf, company, voucher, page)
    rows = voucher['rows']
    total_height = 19
    for index, row in enumerate(rows, 1):
        text = [list(wrap(value, width - 10, BODY)) for value, width in zip(row[:3], WIDTHS)]
        cells = [*text, [row[3] if row[3] != '0.00' else ''], [row[4] if row[4] != '0.00' else '']]
        line_count = max(map(len, cells))
        bottom = BOTTOM + (total_height if index == len(rows) else 0)
        start = 0
        while start < line_count:
            capacity = int((top - bottom - 6) // LEADING)
            if capacity < 1:
                pdf.showPage()
                page += 1
                top = page_header(pdf, company, voucher, page)
                continue
            stop = min(start + capacity, line_count)
            top = grid_row(pdf, top, (stop - start) * LEADING + 6, [cell[start:stop] for cell in cells])
            start = stop
    grid_row(pdf, top, total_height, [('合计',), (), (), (voucher['debit'],), (voucher['credit'],)], tint=True)
    pdf.showPage()


def render_pdf(output, company, vouchers):
    register_font()
    pdf = Canvas(output, pagesize=PAGE, pageCompression=1)
    pdf.setTitle('记账凭证')
    pdf.setAuthor(company)
    empty = True
    for voucher in vouchers:
        empty = False
        draw_voucher(pdf, company, voucher)
    if empty:
        label(pdf, PAGE[0] / 2, TOP + 59, '记账凭证', 20, align='center')
        label(pdf, PAGE[0] / 2, TOP, '选定期间无已过账凭证', align='center')
        pdf.showPage()
    pdf.save()


def pdf_response(company, documents, filename, *, download):
    output = TemporaryFile()
    try:
        render_pdf(output, company, documents)
        output.seek(0)
        response = FileResponse(output, as_attachment=download, filename=filename, content_type='application/pdf')
    except Exception:
        output.close()
        raise
    response['Cache-Control'] = 'private, no-store'
    return response


class VoucherPdf(FinanceView):
    book_scope = True
    preview = False

    def get(self, request, pk):
        book = self.book()
        voucher = get_object_or_404(voucher_rows(book), pk=pk)
        if not self.preview and (voucher.status != Voucher.Status.POSTED or voucher.voided_at):
            raise ValidationError('只有未作废的已过账凭证可以正式套打。')
        return pdf_response(company_name(book), [voucher_pdf_data(voucher)], f'记账凭证-{voucher_number(voucher)}.pdf',
                            download=not self.preview)


class VoucherBatchPdf(FinanceView):
    book_scope = True
    def get(self, request):
        book = self.book()
        if request.query_params.get('options') == '1':
            return success({'periods': period_options(book)})
        params = validated(PeriodInput, request.query_params)
        period = get_object_or_404(AccountingPeriod, book=book, pk=params['period'])
        documents = (voucher_pdf_data(voucher) for voucher in formal_vouchers(book, period).iterator(chunk_size=100))
        return pdf_response(company_name(book), documents, f'记账凭证-{period.year}-{period.month:02d}.pdf', download=True)
