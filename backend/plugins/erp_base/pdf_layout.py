from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from re import fullmatch
from xml.sax.saxutils import escape

import qrcode
from django.http import FileResponse
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4, A5, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Flowable, Paragraph, SimpleDocTemplate, Spacer, Table
from rest_framework.exceptions import ValidationError


PAPERS = {'a4': A4, 'a5': A5}
FONT = 'NotoSansSC'
MARGIN = 10 * mm
MIN_COLUMN = 8 * mm
SEQUENCE = '_pdf_sequence'
LINE_NUMBER = 'old_line_number'
ORDER_IDENTIFIERS = {'old_contract_no', 'old_order_sheet_no', 'PurchaseOrderNo', 'old_rece_sheet_no', 'old_job_sheet_no'}


class PdfCode(Flowable):
    def __init__(self, label, value, *, size=26 * mm, link=True):
        super().__init__()
        self.size = size
        self.width, self.height = size + 3 * mm, size + 9 * mm
        self.link = link
        self.label, self.value = label, value
        code = qrcode.QRCode(border=4)
        code.add_data(value)
        self.matrix = code.get_matrix()

    def draw(self):
        self.canv.setFillColor(colors.black)
        size = self.size
        unit = size / len(self.matrix)
        path = self.canv.beginPath()
        for row, modules in enumerate(reversed(self.matrix)):
            for col, dark in enumerate(modules):
                if dark:
                    path.rect(col * unit, 7 * mm + row * unit, unit, unit)
        self.canv.drawPath(path, fill=1, stroke=0)
        label_width = pdfmetrics.stringWidth(self.label, FONT, 8)
        self.canv.setFont(FONT, min(8, 8 * size / label_width))
        self.canv.drawCentredString(size / 2, 3 * mm, self.label)
        if self.link:
            self.canv.linkURL(self.value, (0, 0, size, self.height), relative=1)


def register_font():
    if FONT not in pdfmetrics.getRegisteredFontNames():
        path = Path(__file__).parents[1] / 'erp_finance' / 'fonts' / 'NotoSansSC.ttf'
        pdfmetrics.registerFont(TTFont(FONT, str(path)))


def page_layout(paper, orientation, columns):
    size = PAPERS[paper]
    if orientation == 'auto':
        orientation = 'landscape' if len(columns) * 14 * mm > size[0] - 2 * MARGIN else 'portrait'
    if orientation == 'landscape':
        size = landscape(size)
    width = size[0] - 2 * MARGIN - 12
    if sum(column_minimum(key) for key, _ in columns) > width:
        raise ValidationError('此纸张放不下全部列，请选择横向或 A4。')
    return size, orientation, width


def column_minimum(key):
    return 9 * mm if key == SEQUENCE else MIN_COLUMN


def numbered_columns(columns):
    if columns and LINE_NUMBER not in dict(columns):
        return [(SEQUENCE, '序号'), *columns]
    return columns


def display(value):
    if isinstance(value, datetime) and timezone.is_aware(value):
        return timezone.localtime(value).strftime('%Y-%m-%d %H:%M')
    if value is None:
        return ''
    if isinstance(value, bool):
        return '是' if value else '否'
    return str(value)


def detail_display(key, value):
    if isinstance(value, (Decimal, float)):
        if key == 'old_amount':
            return f'{value:.2f}'
        whole, _, fraction = format(Decimal(str(value)), 'f').partition('.')
        fraction = fraction.rstrip('0')
        return f'{whole}.{fraction}' if fraction else ('0' if whole == '-0' else whole)
    return display(value)


def pdf_response(title, columns, rows, *, paper='a4', orientation='auto', download=False,
                 header=(), footer=(), totals=None, codes=(), row_code=None, compact_head=False, company='',
                 business_detail=False, measure_lot_columns=False):
    register_font()
    if business_detail:
        columns = numbered_columns(columns)
    requested_orientation = orientation
    size, orientation, width = page_layout(paper, orientation, columns)
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=size, title=title, leftMargin=MARGIN, rightMargin=MARGIN,
                            topMargin=MARGIN, bottomMargin=MARGIN)
    style = ParagraphStyle('text', fontName=FONT, fontSize=8, leading=11, wordWrap='CJK')
    compact = min(width / max(len(columns), 1) / mm, 11)
    table_style = ParagraphStyle('cell', parent=style, fontSize=max(6, 8 * compact / 11),
                                 leading=max(8, compact))
    number_style = ParagraphStyle('number', parent=table_style, alignment=TA_RIGHT)
    sequence_style = ParagraphStyle('sequence', parent=table_style, alignment=TA_CENTER)
    heading = ParagraphStyle('title', parent=style, fontSize=17, leading=24)

    def paragraph(value, fmt=style):
        return Paragraph(escape(display(value)).replace('\n', '<br/>'), fmt)

    qr_codes = [PdfCode(label, value, link=label != '业务扫码') for label, value in codes]
    fields = [paragraph(f'{label}　{detail_display("", value) if business_detail else display(value)}')
              for label, value in header]
    story = []
    if compact_head:
        heading.alignment = TA_CENTER
        if company:
            company_style = ParagraphStyle('company', parent=heading, fontSize=11, leading=15)
            story.append(paragraph(company, company_style))
    story.extend([paragraph(title, heading), Spacer(1, 3 * mm)])
    if compact_head and (fields or qr_codes):
        qr_widths = [34 * mm] * len(qr_codes)
        field_width = width - sum(qr_widths)
        cells, spans = [], []
        for (label, _), field in zip(header, fields):
            if label in ('送货地址', '备注'):
                index = len(cells)
                cells.append([field, ''])
                spans.append(('SPAN', (0, index), (1, index)))
            elif cells and len(cells[-1]) == 1:
                cells[-1].append(field)
            else:
                cells.append([field])
        grid = Table([row + [''] * (2 - len(row)) for row in cells], colWidths=[(field_width - 12) / 2] * 2,
                     hAlign='LEFT', style=spans) if cells else ''
        story.append(Table([[grid, *qr_codes]], colWidths=[field_width, *qr_widths],
                           style=[('VALIGN', (0, 0), (-1, -1), 'TOP')]))
        story.append(Spacer(1, 2 * mm))
    else:
        story.extend(fields)
        if fields:
            story.append(Spacer(1, 3 * mm))
        if qr_codes:
            story.append(Table([qr_codes], colWidths=[36 * mm] * len(qr_codes), hAlign='LEFT'))
    if columns:
        cell_display = detail_display if business_detail else lambda key, value: display(value)
        texts = [{key: str(index) if key == SEQUENCE else cell_display(key, row.get(key)) for key, _ in columns}
                 for index, row in enumerate(rows, 1)]
        numeric = {key for key, _ in columns if (values := [row[key] for row in texts if row[key]])
                   and all(fullmatch(r'-?\d+(\.\d+)?', value) for value in values)}
        total_texts = {key: detail_display(key, totals[key]) for key, _ in columns if business_detail and totals and key in totals}
        numeric.update(total_texts)
        base_minima = [column_minimum(key) for key, _ in columns]
        minima = []
        for (key, _), minimum in zip(columns, base_minima):
            measure_lot = (compact_head or measure_lot_columns) and key in ('old_lot_no', 'supplier_lot_no')
            if key != SEQUENCE and (key in numeric or (compact_head and key in ORDER_IDENTIFIERS) or measure_lot):
                values = [row[key] for row in texts] + [total_texts.get(key, '')]
                measured = 6 + max(pdfmetrics.stringWidth(value, FONT, table_style.fontSize) for value in values)
                minimum = max(minimum, measured if key in numeric and not measure_lot else min(32 * mm, measured))
            minima.append(minimum)
        if row_code in dict(columns):
            minima[list(dict(columns)).index(row_code)] = 26 * mm
        if sum(minima) > width and orientation == 'portrait' and requested_orientation == 'auto':
            size, orientation, width = page_layout(paper, 'landscape', columns)
            doc.pagesize = size
        if sum(minima) > width:
            base_width = sum(base_minima)
            ratio = (width - base_width) / (sum(minima) - base_width)
            minima = [base + (minimum - base) * ratio for minimum, base in zip(minima, base_minima)]
        weights = [0 if key == SEQUENCE else max(2, min(7, len(label))) for key, label in columns]
        remaining = width - sum(minima)
        widths = [minimum + remaining * weight / sum(weights) for minimum, weight in zip(minima, weights)]
        body = [[paragraph(label, sequence_style if key == SEQUENCE else table_style) for key, label in columns]]
        for row in texts:
            body.append([
                PdfCode(row[key], row[key], size=19 * mm, link=False) if key == row_code and row[key] else
                paragraph(row[key], sequence_style if key == SEQUENCE else number_style if key in numeric else table_style)
                for key, _ in columns
            ])
        commands = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e9eef3')),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#9da9b4')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 2.5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 2.5),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ]
        if total_texts:
            total_label = LINE_NUMBER if LINE_NUMBER in dict(columns) else SEQUENCE
            body.append([paragraph('合计', sequence_style) if key == total_label else
                         paragraph(total_texts.get(key, ''), number_style) for key, _ in columns])
            commands.extend([('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#f4f7fa')),
                             ('LINEABOVE', (0, -1), (-1, -1), 0.75, colors.HexColor('#9da9b4'))])
            if rows:
                final_block = Table([body[0], *body[-2:]], colWidths=widths, style=commands)
                frame_height = size[1] - 2 * MARGIN - 12
                if final_block.wrap(width, frame_height)[1] <= frame_height:
                    commands.append(('NOSPLIT', (0, -2), (-1, -1)))
        table = Table(body, colWidths=widths, repeatRows=1, splitInRow=1, style=commands)
        story.append(table)
        if not rows:
            story.append(paragraph('无符合条件的记录'))
        if totals and not business_detail:
            story.append(paragraph('合计　' + '　'.join(f'{label} {display(totals[key])}' for key, label in columns
                                                    if key in totals)))
    if footer:
        story.extend([Spacer(1, 4 * mm), *(paragraph(line) for line in footer)])

    def page_number(canvas, document):
        canvas.setFont(FONT, 8)
        canvas.drawRightString(size[0] - MARGIN, 6 * mm, f'第 {document.page} 页')

    doc.build(story, onFirstPage=page_number, onLaterPages=page_number)
    output.seek(0)
    response = FileResponse(output, content_type='application/pdf', as_attachment=download, filename=f'{title}.pdf')
    response['Cache-Control'] = 'private, no-store'
    response['X-PDF-Paper'] = paper
    response['X-PDF-Orientation'] = orientation
    return response
