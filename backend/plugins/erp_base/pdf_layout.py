from datetime import datetime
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
    if len(columns) * MIN_COLUMN > width:
        raise ValidationError('此纸张放不下全部列，请选择横向或 A4。')
    return size, orientation, width


def display(value):
    if isinstance(value, datetime) and timezone.is_aware(value):
        return timezone.localtime(value).strftime('%Y-%m-%d %H:%M')
    if value is None:
        return ''
    if isinstance(value, bool):
        return '是' if value else '否'
    return str(value)


def pdf_response(title, columns, rows, *, paper='a4', orientation='auto', download=False,
                 header=(), footer=(), totals=None, codes=(), row_code=None, compact_head=False, company=''):
    register_font()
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
    heading = ParagraphStyle('title', parent=style, fontSize=17, leading=24)

    def paragraph(value, fmt=style):
        return Paragraph(escape(display(value)).replace('\n', '<br/>'), fmt)

    qr_codes = [PdfCode(label, value, link=label != '业务扫码') for label, value in codes]
    fields = [paragraph(f'{label}　{display(value)}') for label, value in header]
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
        texts = [{key: display(row.get(key)) for key, _ in columns} for row in rows]
        numeric = {key for key, _ in columns if (values := [row[key] for row in texts if row[key]])
                   and all(fullmatch(r'-?\d+(\.\d+)?', value) for value in values)}
        minima = []
        for key, _ in columns:
            minimum = MIN_COLUMN
            if key in numeric or (compact_head and key in ORDER_IDENTIFIERS):
                measured = 6 + max((pdfmetrics.stringWidth(row[key], FONT, table_style.fontSize) for row in texts), default=0)
                minimum = max(minimum, measured if key in numeric else min(32 * mm, measured))
            minima.append(minimum)
        if row_code in dict(columns):
            minima[list(dict(columns)).index(row_code)] = 26 * mm
        if sum(minima) > width and orientation == 'portrait' and requested_orientation == 'auto':
            size, orientation, width = page_layout(paper, 'landscape', columns)
            doc.pagesize = size
        if sum(minima) > width:
            base_width = len(columns) * MIN_COLUMN
            ratio = (width - base_width) / (sum(minima) - base_width)
            minima = [MIN_COLUMN + (minimum - MIN_COLUMN) * ratio for minimum in minima]
        weights = [max(2, min(7, len(label))) for _, label in columns]
        remaining = width - sum(minima)
        widths = [minimum + remaining * weight / sum(weights) for minimum, weight in zip(minima, weights)]
        body = [[paragraph(label, table_style) for _, label in columns]]
        for row in texts:
            body.append([
                PdfCode(row[key], row[key], size=19 * mm, link=False) if key == row_code and row[key] else
                paragraph(row[key], number_style if key in numeric else table_style)
                for key, _ in columns
            ])
        table = Table(body, colWidths=widths, repeatRows=1, splitInRow=1, style=[
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e9eef3')),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#9da9b4')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 2.5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 2.5),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ])
        story.append(table)
        if not rows:
            story.append(paragraph('无符合条件的记录'))
        if totals:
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
