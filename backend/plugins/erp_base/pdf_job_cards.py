"""PDF output for legacy production cards, material sheets and labels."""
from datetime import datetime
from functools import lru_cache
from gzip import open as gzip_open
from io import BytesIO
import json
from math import ceil
from pathlib import Path
import re

import qrcode
from qrcode.exceptions import DataOverflowError
from qrcode.util import MODE_8BIT_BYTE, QRData
from django.core.exceptions import ValidationError as SourceValidationError
from django.http import FileResponse
from django.utils import timezone
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas
from rest_framework.exceptions import ValidationError

from .pdf_layout import FONT, register_font
from .pdf_references import reference_lookup
from .source_entry_services import entry_for
from .source_material_display import MaterialNames, normalize
from .source_phase6_layouts import describe
from .source_phase6_linear_print import pattern
from .source_phase6_page_info import page_info
from .source_phase6_rendering import formatted
from .source_provenance import is_historical


JOB_DOCUMENT = 'erp_production_sourcedyejobsheet'
WEIGH_DOCUMENT = 'erp_warehouse_sourcedyerecordyield'
TUBE_DOCUMENT = 'erp_production_sourcedyetighttubeplandetail'
MACHINE_DOCUMENT = 'erp_base_sourcedyepmachine'
WEIGHT_DOCUMENT = 'erp_production_sourcedyestuffweight'
JOB_ENTRIES = {'JobSheet': '0', 'PrintJobSheet': '1', 'TwiJobSheet': '2', 'SaleJobSheet': '3'}
JOB_ENTRY_TITLES = {'JobSheet': '染整工卡', 'PrintJobSheet': '松筒工卡', 'TwiJobSheet': '加捻工卡',
                    'RecordYield': '包装细码与实称标签', 'SwipeLabelPrint': '刷卡打印标签',
                    'TightTubePlanDetail': '紧筒排产明细', 'p_Machine': '机台档案',
                    'NormalStuffWeight': '染色领料单', 'AddStuffWeight': '染色加料单',
                    'AfterNormalStuffWeight': '后处理领料单', 'QC_Record': '质检包装标签',
                    'QFQC_Record': '前纺包装标签'}
STYLES = {
    'H001': ('JobSheet', '染整流程卡', '105 × 135 mm', {'remarks': '备注'}, 'BarCode'),
    'H005': ('PrintJobSheet', '松筒生产卡 · A4', 'A4 · 210 × 297 mm', {'opened': '开卡时间'}, 'BarCode'),
    'H005-1': ('PrintJobSheet', '松筒生产卡 · 小卡', '80 × 120 mm', {'pack': '包装'}, 'SheetNo'),
    'H006': ('TwiJobSheet', '加捻生产卡 · A4', 'A4 · 210 × 297 mm', {'opened': '开卡时间'}, 'BarCode'),
    'H006-1': ('TwiJobSheet', '加捻生产卡 · 小卡', '80 × 105 mm', {'pack': '包装'}, 'SheetNo'),
    'H011': ('TwiJobSheet', '加捻大标签', '83.8 × 32 mm', {'date': '日期'}, None),
    'H012': ('TwiJobSheet', '加捻批号小标签', '102 × 19 mm', {'twist_grade': '捻向/等级'}, None),
    'H009': ('RecordYield', '称重小标签（本厂）', '102 × 19 mm', {'date': '日期'}, 'calculatedField3'),
    'H010': ('RecordYield', '称重小标签（外厂）', '102 × 19 mm', {'remarks': '客户备注'}, None),
    'H121': ('SwipeLabelPrint', '刷卡小标签（本厂）', '102 × 19 mm', {'employee': '员工标识'}, 'calculatedField4'),
    'H122': ('SwipeLabelPrint', '刷卡小标签（外厂）', '102 × 19 mm', {'remarks': '客户备注'}, None),
    'H120': ('SwipeLabelPrint', '刷卡小标签（批号）', '102 × 26 mm', {'locate': '定位号码留栏'}, None),
    'R66-1': ('SwipeLabelPrint', '刷卡打印标签', '83.8 × 32 mm', {'date': '日期'}, None),
    'H020': ('TightTubePlanDetail', '紧筒排产卡', '80 × 120 mm', {}, 'LTSheetNo'),
    'H021': ('RecordYield', '称重本厂标签', '100 × 100 mm', {}, 'BarCode'),
    'H022': ('RecordYield', '称重外厂标签', '100 × 100 mm', {'qr_page': '附印原隐藏的二维码页'}, None),
    'QC01': ('QC_Record', '质检本厂标签', '100 × 100 mm', {}, 'BarCode'),
    'QC02': ('QC_Record', '质检外厂标签', '100 × 100 mm', {'qr_page': '附印原隐藏的二维码页'}, None),
    'QC03': ('QC_Record', '外贸包装标签', '100 × 100 mm', {}, 'BarCode'),
    'QC04': ('QC_Record', '白胚包装标签', '100 × 100 mm', {}, 'BarCode'),
    'QC05': ('QFQC_Record', '前纺加捻标签', '100 × 50 mm', {}, 'BarCode'),
    'QC06': ('QFQC_Record', '前纺松筒标签', '100 × 50 mm', {}, 'BarCode'),
    'R153': ('p_Machine', '机台标牌', '100 × 100 mm', {}, 'calculatedField3'),
    'K010': ('NormalStuffWeight', '染色领料单', '190 × 267 mm', {}, 'SheetNo'),
    'K088': ('NormalStuffWeight', '染色领料单 · A5', 'A5 · 148 × 210 mm', {}, 'SheetNo'),
    'K011': ('AddStuffWeight', '染色加料单', '73.5 × 130 mm', {}, 'SheetNo'),
    'K086': ('AfterNormalStuffWeight', '后处理领料单', '190 × 267 mm', {}, 'SheetNo'),
    'K087': ('AfterNormalStuffWeight', '后处理领料单 · 小单', '73.5 × 130 mm', {}, 'SheetNo'),
    'R06': ('QC_Record', '汇年丰标签', '100 × 130 mm', {}, 'DB2Code'),
}
WEIGHT_STYLES = ('K010', 'K011', 'K086', 'K087', 'K088')
QA_ONLY = {'K086': '原二维码跨绑染色领料单，待用旧样张核实。',
           'R06': '待以旧样张或客户实扫确认复合码。'}
EXTERNAL_LABELS = ('H022', 'QC02')
LABEL_COLUMNS = {'H009': 3, 'H010': 3, 'H121': 3, 'H122': 3, 'H120': 3, 'R66-1': 2}
WEIGH_STYLES = ('H009', 'H010', 'H021', 'H022', 'QC01', 'QC02', 'QC03', 'QC04')
FRONT_YARN_STYLES = {'PrintJobSheet': 'QC06', 'TwiJobSheet': 'QC05'}
STYLE_KEYS = {f'card:{entry}:{style}': style for style, (entry, *_) in STYLES.items()}
OPTIONAL_CONTROLS = {'H001': {'remarks': {'tableCell23', 'tableCell24'}},
                     'H005': {'opened': {'table5', 'table6'}},
                     'H005-1': {'pack': {'tableCell15', 'tableCell16'}},
                     'H006': {'opened': {'table5', 'table6'}},
                     'H006-1': {'pack': {'tableCell15', 'tableCell16'}},
                     'H011': {'date': {'label5', 'label7', 'label11', 'label16'}},
                     'H012': {'twist_grade': {'label3', 'label7', 'label11', 'label15', 'label17', 'label23'}},
                     'H009': {'date': {'label5', 'label8', 'label12'}},
                     'H010': {'remarks': {'label14', 'label15', 'label16'}},
                     'H121': {'employee': {'label16', 'label17', 'label18'}},
                     'H122': {'remarks': {'label14', 'label15', 'label16'}},
                     'H120': {'locate': {'label25', 'label26', 'label29', 'label30', 'label33', 'label34'}},
                     'R66-1': {'date': {'label5', 'label7', 'label11', 'label16'}}}
DIRECT_FIELDS = ('SheetNo', 'SheetDate', 'BarCode', 'LotNo', 'NewLotNo', 'PreVatQty', 'PreRolls', 'PrePacks',
                 'FixedQty', 'ColorID', 'ColorNum', 'RedoReasonID', 'PreField1', 'Spec', 'DlvDate', 'Jobattes1')


def card_entry(item):
    original_type = (item.old_job_sheet_type or '').strip()
    if is_historical(item):
        return next((entry for entry, kind in JOB_ENTRIES.items() if kind == original_type), None), ''
    entry = entry_for(item)
    if entry in JOB_ENTRIES and original_type and original_type != JOB_ENTRIES[entry]:
        return None, '工卡类型与保存的业务入口不一致，请核对；当前可使用普通版。'
    return entry, ''


def style_key(style):
    return f'card:{STYLES[style][0]}:{style}'


def card_options(item, entry, request):
    owner, notice = card_entry(item)
    materials = MaterialNames(request)
    options = [style for style, (source_entry, _, _, _, code) in STYLES.items()
               if owner == source_entry and (not entry or owner == entry)
               and (code is None or materials.allowed(type(item), item.SOURCE_FIELDS[code]))]
    return options, notice


@lru_cache(maxsize=1)
def layouts():
    path = Path(__file__).with_name('source_phase6_templates.json.gz')
    with gzip_open(path, 'rt', encoding='utf-8') as archive:
        return {row['RptID']: describe(row) for row in json.load(archive) if row['RptID'] in STYLES}


def card_values(request, item, style):
    names = MaterialNames(request)

    def get(key):
        field = item.SOURCE_FIELDS[key]
        return getattr(item, field) if names.allowed(type(item), field) else None

    def reference(key, entity, source, target):
        raw = get(key)
        return reference_lookup(names, entity, item.source_batch_id, [normalize(raw)], source, target).get(
            normalize(raw), raw)

    def children(label, keys, match):
        from django.apps import apps
        model = apps.get_model(label)
        fields = [model.SOURCE_FIELDS[key] for key in keys]
        source = model.SOURCE_FIELDS[match]
        value = get(match)
        if value in ('', None):
            return []
        return [dict(zip(keys, row)) for row in names.source(label, [source, *fields])
                .filter(source_batch_id=item.source_batch_id, **{source: value}).order_by('pk').values_list(*fields)]

    values = {key: get(key) for key in DIRECT_FIELDS}
    if style == 'H012':
        values['calculatedField1'] = timezone.localdate()
    if style != 'H001':
        values['NewProdID_R'] = reference('NewProdID', 'erp_base_sourcedyepgray', 'old_gray_id', 'old_name_c')
    if style in ('H011', 'H012'):
        return values

    values['ProdID_R'] = reference('ProdID', 'erp_base_sourcedyepgray', 'old_gray_id', 'old_name_c')
    if style == 'H001':
        orders = children('erp_production.SourceDyeJobCombineOrder',
                          ('OrderQty', 'CustSelfNo', 'DetailCustName', 'CheckNo', 'Remarks'), 'SheetSeries')
        quantities = [row['OrderQty'] for row in orders if row['OrderQty'] is not None]
        customer = reference('CustomerID', 'erp_base_sourcedyepcustomer', 'old_customer_id', 'old_name_c')
        contacts = ';'.join(row['DetailCustName'] for row in orders if row['DetailCustName'])
        remarks = [f"{row['CustSelfNo']}:{row['Remarks']}" for row in orders
                   if row['CheckNo'] is not None and get('CheckNo') is not None and row['CheckNo'] != get('CheckNo')
                   and row['CustSelfNo'] is not None and row['Remarks'] is not None]
        delivery = children('erp_sales.SourceDyeOrderColor', ('DlvDate',), 'CheckNo')
        values.update(
            SumOrderQty=sum(quantities) if quantities else None,
            Str_CustSelfNo=';'.join(row['CustSelfNo'] for row in orders if row['CustSelfNo']),
            calculatedField3=f'{customer or ""}({contacts})' if contacts else customer,
            Str_DlvDate=delivery[0]['DlvDate'] if len(delivery) == 1 else None,
            remarksNew=';'.join(filter(None, (get('Remarks'), *dict.fromkeys(remarks)))),
            calculatedField4='洗缸' if get('IsSpecVat') else '',
        )
    else:
        values['MachineID_R'] = reference('MachineID', 'erp_base_sourcedyepmachine', 'old_machine_id', 'old_name')
        if style in ('H005-1', 'H006-1'):
            fields = ('PreField1', 'A_B') if style == 'H005-1' else ('A_B',)
            assignments = children('erp_production.SourceDyeJobAssign', fields, 'SheetSeries')
            values.update({key: ' / '.join(dict.fromkeys(str(row[key]) for row in assignments
                                                       if row[key] not in (None, '')))
                           for key in fields})
            values.update(Q12_R=get('Q12'), Q13_R=get('Q13'))
    return values


def code_box(canvas, control, value, box):
    x, y, width, height = box
    font_size = 8
    if control['attributes'].get('ShowText') != 'false':
        text_box(canvas, value, (x, y, width, 10), font_size, 'MiddleCenter')
        y += 10
        height -= 10
    if control['symbology']['Name'] == 'QRCode':
        matrix = qr_matrix(value, control['symbology'])
        size = min(width, height)
        unit = size / len(matrix)
        left = x + (width - size) / 2
        bottom = y + (height - size) / 2
        bars = canvas.beginPath()
        for row, line in enumerate(reversed(matrix)):
            for column, dark in enumerate(line):
                if dark:
                    bars.rect(left + column * unit, bottom + row * unit, unit, unit)
    else:
        bits = pattern(value, control['symbology'].get('CharacterSet', 'CharsetA'))
        unit = (width - 5 * mm) / (len(bits) + 20)
        bars = canvas.beginPath()
        for column, dark in enumerate(bits):
            if dark == '1':
                bars.rect(x + 2.5 * mm + (column + 10) * unit, y + mm, unit, height - 2 * mm)
    canvas.drawPath(bars, fill=1, stroke=0)


def qr_matrix(value, symbology):
    version = symbology.get('Version', 'AutoVersion')
    correction = symbology.get('ErrorCorrectionLevel', 'M')
    qr = qrcode.QRCode(version=None if version == 'AutoVersion' else int(version.removeprefix('Version')),
                       error_correction=getattr(qrcode.constants, 'ERROR_CORRECT_' + correction), border=4)
    qr.add_data(QRData(value.encode('utf8'), mode=MODE_8BIT_BYTE) if symbology.get('CompactionMode') == 'Byte' else value)
    try:
        qr.make(fit=version == 'AutoVersion')
    except DataOverflowError as error:
        raise SourceValidationError('扫码值超出原版二维码容量。') from error
    return qr.get_matrix()


def text_box(canvas, value, box, size, align):
    x, y, width, height = box
    if not value:
        return
    lines = value.splitlines()
    size = min(size, (height - 2) / len(lines), min(
        size * (width - 4) / pdfmetrics.stringWidth(line, FONT, size) for line in lines if line.strip()
    )) if any(line.strip() for line in lines) else size
    canvas.setFont(FONT, size)
    for index, line in enumerate(lines):
        baseline = y + height / 2 + size * ((len(lines) - 1) / 2 - index - .34)
        if 'Center' in align:
            canvas.drawCentredString(x + width / 2, baseline, line)
        elif 'Right' in align:
            canvas.drawRightString(x + width - 2, baseline, line)
        else:
            canvas.drawString(x + 2, baseline, line)


def paint(canvas, control, values, hidden, offset, page_height, inset=0, page_context=None):
    if control['name'] in hidden or control['name'] == 'LbSheetSeries':
        return
    if control['children']:
        for cell in control['children']:
            paint(canvas, cell, values, hidden, offset, page_height, inset, page_context)
        return
    x, top, width, height = (control[key] * mm / 10 for key in ('x', 'y', 'width', 'height'))
    x += inset
    y = page_height - offset - top - height
    box = x, y, width, height
    binding = next((item for item in control['bindings'] if item.get('PropertyName') == 'Text'), None)
    if control['kind'] == 'XRBarCode':
        if values.get('_skip_code'):
            return
        member = binding['DataMember']
        symbology = {**control['symbology'], **values.get('_symbology', {})}
        code_box(canvas, {**control, 'symbology': symbology}, values.get(member, values.get(member.split('.')[-1])), box)
        return
    canvas.setLineWidth(.4)
    if control['kind'] == 'XRLine':
        canvas.line(x, y + height / 2, x + width, y + height / 2)
        return
    style = control['style']
    borders = style.get('Borders')
    if borders == 'All':
        canvas.rect(*box)
    elif borders and borders != 'None':
        for side, path in [('Bottom', (x, y, x + width, y)), ('Top', (x, y + height, x + width, y + height)),
                           ('Left', (x, y, x, y + height)), ('Right', (x + width, y, x + width, y + height))]:
            if side in borders:
                canvas.line(*path)
    value = control['text']
    if binding:
        member = binding['DataMember']
        value = formatted(values.get(member, values.get(member.split('.')[-1])), binding.get('FormatString', ''))
    elif control['kind'] == 'XRPageInfo' and page_context:
        value = page_info(control['attributes'], *page_context)
    else:
        value = re.sub(r'\[([\w.]+)\]', lambda match: formatted(
            values.get(match[1], values.get(match[1].split('.')[-1]))), value)
    size = float(re.search(r'(\d+(?:\.\d+)?)pt', style.get('Font', '10pt'))[1])
    text_box(canvas, value, box, size, style.get('TextAlignment', 'MiddleLeft'))


def card_pdf(style, settings, values, *, download=False, copies=None, batch=None):
    _, title, _, _, code_field = STYLES[style]
    records = [values] if batch is None else batch
    slots = settings['regions']['slots']
    if style in EXTERNAL_LABELS and 'qr_page' in slots:
        code_field = 'BarCode'
    for index, record in enumerate(records, 1):
        if code_field and not record.get(code_field) and not record.get('_skip_code'):
            raise ValidationError({code_field: f'第 {index} 条记录缺少原扫码值。'})
    register_font()
    layout = layouts()[style]
    width, height = [int(layout['page'][key]) / 10 for key in ('PageWidth', 'PageHeight')]
    output = BytesIO()
    canvas = Canvas(output, pagesize=(width * mm, height * mm))
    canvas.setTitle(f'{style} {title}')
    hidden = set().union(*(controls for key, controls in OPTIONAL_CONTROLS.get(style, {}).items() if key not in slots))
    pages = []
    for record in records:
        if style in WEIGHT_STYLES:
            from .pdf_material_cards import weight_pages
            pages.extend(weight_pages(layout, record))
        else:
            pages.extend(fixed_pages(style, layout, record, slots, copies))
    generated_at = timezone.localtime()
    try:
        for index, page in enumerate(pages, 1):
            for control, current, top, left in page:
                paint(canvas, control, current, hidden, top * mm / 10, height * mm, left * mm / 10,
                      (index, len(pages), generated_at))
            if style in QA_ONLY:
                canvas.setFont(FONT, 9)
                canvas.drawCentredString(width * mm / 2, 4 * mm, '校样 · 原码待核验')
            canvas.showPage()
    except SourceValidationError as error:
        raise ValidationError({code_field or 'layout': error.messages}) from error
    canvas.save()
    output.seek(0)
    response = FileResponse(output, content_type='application/pdf', as_attachment=download,
                            filename=f'{style} {title}.pdf')
    response['Cache-Control'] = 'private, no-store'
    paper = layout['page'].get('PaperKind', '').lower()
    response['X-PDF-Paper'] = paper if paper in ('a4', 'a5') else 'custom'
    response['X-PDF-Orientation'] = 'landscape' if width > height else 'portrait'
    response['X-PDF-Width-Mm'] = str(width)
    response['X-PDF-Height-Mm'] = str(height)
    return response


def fixed_pages(style, layout, values, slots, copies):
    columns = LABEL_COLUMNS.get(style, 1)
    copies = copies if copies is not None else columns
    width = int(layout['page']['PageWidth'])
    for page in range(ceil(copies / columns)):
        cutoff = width * min(columns, copies - page * columns) / columns
        offset = 10 if style == 'H020' else 0
        controls = []
        for band_kind in ('PageHeaderBand', 'DetailBand'):
            for band in layout['bands']:
                if band['kind'] == band_kind:
                    controls.extend((control, values, offset, 0) for control in band['controls'] if control['x'] < cutoff)
                    offset += band['height']
        yield controls
        if style in EXTERNAL_LABELS and 'qr_page' in slots:
            yield [(control, values, 0, 0) for band in layout['bands'] if band['kind'] == 'GroupFooterBand'
                   for control in band['controls']]


def sample_values(style=None):
    values = dict.fromkeys(DIRECT_FIELDS, '示例') | {
        'BarCode': '00260815052', 'SheetNo': '00260815052', 'LotNo': 'TEST-01', 'NewLotNo': 'TEST-02',
        'SheetDate': datetime(2026, 12, 11), 'Str_DlvDate': datetime(2026, 12, 12),
        'DlvDate': datetime(2026, 12, 12), 'calculatedField1': timezone.localdate(),
        'SumOrderQty': 420, 'PreVatQty': 120, 'PreRolls': 12, 'PrePacks': 6, 'FixedQty': 2,
        'ProdID_R': '21 支棉纱', 'NewProdID_R': '21 支松筒棉纱', 'MachineID_R': '松筒 01',
        'calculatedField3': '示例客户', 'Str_CustSelfNo': 'TEST-001', 'remarksNew': '试印样张',
        'calculatedField4': '洗缸', 'Q12_R': '纸管 A', 'Q13_R': '袋装', 'PreField1': '15', 'A_B': 'A',
        'Spec': '15', 'Jobattes1': 'Z / A',
        'JobSheetNo': '00260815052', 'calculatedField2': 'NAVY-01', 'calculatedField3': '00260815052A',
        'calculatedField4': 'NAVY-01' if style == 'H122' else '00260815052A',
        'calculatedField5': 'NAVY-01', 'calculatedField6': '0018',
        'CustFabricName': '客户规格 21 支棉纱', 'CustSelfProduct': '21 支棉纱',
        'CustomerRemarks': '请分批', 'CreateDate': timezone.localdate(), 'GradeID': 'A',
        'EmpID': 'EM0018', 'ProdIDName': '21 支棉纱',
        'LTSheetNo': 'LT00260815', 'CustSelfNo': 'PO001', 'ContractNo': 'CT001',
        'ColorID': '藏青', 'ColorNum': 'NAVY01', 'PackTime': datetime(2026, 12, 11),
        'LabelWareHouse': '一号仓', 'LabelRemarks': '分批包装', 'LabelRemarks_R': '分批包装',
        'CustQty': 13.5, 'NetKg': 12.8, 'Rolls': 2, 'RollNo': '003', 'Whether': 1,
        'SupplierID_R': '测试供应商', 'CustomerNameC': '测试客户', 'WindingID': 'W01', 'PreField1': '680',
        'BusinessUnitID_R': '染厂', 'Name': '测试机台', 'DB2Code': '', 'PKG': 13.6,
        'ClothQtyKg': 100, 'Rate': '1:8', 'MachineNo_R': '染缸 01', 'MachineNo_RNew': '染缸 01',
        'CustomerID_R': '测试客户', 'DetailCustName': '整理部', 'Creater': '测试制单员',
        'SumAssignedRolls': 10, 'SumAssignedWeightQty': 95, 'TubeWeight': '50', 'PackBag': '纸箱',
        'FenTou': '2', 'GY': '均匀络筒',
    }
    if style == 'QC06':
        values.update(calculatedField3='LT-QC-01', calculatedField4='有')
    if style == 'R06':
        values.update(Q1='TEST', Q2='QC-01', CustomerGrayName='21 支棉纱', CustColorNum='NAVY01',
                      WidthSpec='150 cm', WeightSpec='200 g/m²')
    if style == 'R153':
        values.update(calculatedField3='M01&染厂测试机台', _symbology={'CompactionMode': 'Byte', 'ErrorCorrectionLevel': 'L'})
    if style in WEIGHT_STYLES:
        group = {**values, 'PhaseNo': 1, 'ProgramID_R': '测试曲线', 'PhaseID_Rnew': '染色',
                 'PhaseID_RNew': '染色', 'PhaseIDRNew': '染色'}
        line = {**group, 'StuffID': 'D0001', 'StuffID_R': '测试染料', 'StuffName': '测试染料',
                'Dosage': 1.2, 'RecipeUnitNew': '%', 'NeedQtyNew': 120, 'WeightUnit_RNew': 'g', 'WeightUnitRNew': 'g'}
        values['_groups'] = [(group, [line])]
    if style in QA_ONLY:
        values['_skip_code'] = True
    return values
