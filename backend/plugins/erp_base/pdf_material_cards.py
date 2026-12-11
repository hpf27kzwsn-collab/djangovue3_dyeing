"""Original dye-material card projections and pagination."""
from collections import defaultdict
from decimal import Decimal

from rest_framework.exceptions import ValidationError

from .pdf_remaining_labels import display_name, same_batch, source_value, one_reference
from .source_business_updates import matching
from .source_entry_services import entry_for
from .source_material_display import MaterialNames


WEIGHT_VARIANTS = {'NormalStuffWeight': ('K010', 'K088'), 'AddStuffWeight': ('K011',),
                   'AfterNormalStuffWeight': ('K087',)}
HEAD_FIELDS = ('SheetNo', 'JobSheetNo', 'ColorNum', 'ColorID', 'Rate', 'ClothQtyKg', 'Rolls',
               'Remarks', 'Creater', 'DetailCustName', 'AddColorNum', 'MachineNo')
SUCTION_FACTORS = {'FS': 200, 'HX': 200, 'SX': 500}


def weight_styles(item, request):
    names = MaterialNames(request)
    if not names.allowed(type(item), 'old_sheet_no'):
        return ()
    return WEIGHT_VARIANTS.get(entry_for(item), ())


def dye_phase_names(names, item):
    rows = same_batch(names, 'erp_base.SourceDyePFieldValid', item, ('old_field_type', 'old_code', 'old_name', 'old_description'))
    return {code: (name, note) for code, name, note in rows.filter(old_field_type='DyePhase').values_list(
        'old_code', 'old_name', 'old_description')}


def after_phases(names, item, phase_names):
    headers = same_batch(names, 'erp_sampling.SourceDyeDyeRecipe', item, ('old_sheet_no', 'old_sheet_series'))
    head = one_reference(headers, SheetNo=source_value(names, item, 'RecipeSheetNo'))
    if head is None:
        return ''
    rows = same_batch(names, 'erp_sampling.SourceDyeDyeRecipePhase', item, ('old_sheet_series', 'old_phase_id'))
    rows = matching(rows, SheetSeries=head.old_sheet_series).order_by('pk')
    return ','.join(name for code in rows.values_list('old_phase_id', flat=True)
                    for name, note in [phase_names.get(code, ('', ''))] if name and note == '后处理料单')


def weight_values(request, item, style):
    names = MaterialNames(request)
    phase_names = dye_phase_names(names, item)
    header = {key: source_value(names, item, key) for key in HEAD_FIELDS}
    product = source_value(names, item, 'ProdID')
    customer = source_value(names, item, 'CustomerID')
    machine = header['MachineNo']
    header.update(
        ProdID_R=display_name(names, item, product, 'erp_base_sourcedyepgray', 'old_gray_id', 'old_name_c') or product,
        CustomerID_R=display_name(names, item, customer, 'erp_base_sourcedyepcustomer', 'old_customer_id', 'old_name_c') or customer,
        MachineNo_R=display_name(names, item, machine, 'erp_base_sourcedyepmachine', 'old_machine_id', 'old_name') or machine,
        MachineNo_RNew=' ' if style == 'K011' and str(header['AddColorNum']) == '1'
            and (header['JobSheetNo'] or '')[-2:-1] == 'X' else machine,
        HouChuLiPhaseIDName=after_phases(names, item, phase_names) if style in ('K010', 'K088') else '',
    )
    if style in ('K010', 'K086', 'K088'):
        header['_symbology'] = {'ErrorCorrectionLevel': 'L'}
    series = source_value(names, item, 'SheetSeries')
    phase_query = same_batch(names, 'erp_production.SourceDyeStuffWeightPhase', item, ('old_sheet_series', 'old_phase_no'))
    detail_query = same_batch(names, 'erp_production.SourceDyeStuffWeightDetail', item, ('old_sheet_series', 'old_phase_no'))
    phases = list(matching(phase_query, SheetSeries=series).order_by('old_phase_no', 'pk'))
    detail_rows = list(matching(detail_query, SheetSeries=series).order_by('old_phase_no', 'old_stuff_no', 'pk'))
    stuff_query = same_batch(names, 'erp_base.SourceDyePStuff', item, ('old_stuff_id', 'old_name', 'old_stuff_kind_id'))
    stuff = {code: (name, family) for code, name, family in stuff_query.filter(
        old_stuff_id__in=[source_value(names, row, 'StuffID') for row in detail_rows]
    ).values_list('old_stuff_id', 'old_name', 'old_stuff_kind_id')}
    by_phase = defaultdict(list)
    for line in detail_rows:
        by_phase[line.old_phase_no].append(line)
    groups = []
    for phase in phases:
        phase_id = source_value(names, phase, 'PhaseID')
        program = source_value(names, phase, 'ProgramID')
        program_name = display_name(names, item, program, 'erp_base_sourcedyepdyecurve', 'old_curve_id', 'old_name') or program
        group = {**header, 'PhaseNo': phase.old_phase_no, 'ProgramID_R': program_name}
        detail = [weight_line(names, group, phase_id, phase_names.get(phase_id, (phase_id, ''))[0], line, stuff, style)
                  for line in by_phase[phase.old_phase_no]]
        if detail:
            groups.append((detail[0], detail))
    if not groups:
        raise ValidationError({'style': '未找到此称料单可查询的阶段及染化料明细。'})
    return {**header, '_groups': groups}


def weight_line(names, group, phase_id, phase_name, line, products, style):
    code, need, unit, recipe, typ, dosage = (source_value(names, line, key) for key in
                                            ('StuffID', 'NeedQty', 'WeightUnit', 'RecipeUnit', 'StuffType', 'Dosage'))
    name, family = products.get(code, (None, None))
    phase_name = ('助剂' if typ == 'A' else '染料') if phase_id == '02' else phase_name
    unit = {'K': 'kg', 'G': 'g'}.get(unit, unit)
    suction = need is not None and need <= Decimal('0.1') and family in SUCTION_FACTORS
    if need is not None:
        if need > Decimal('0.1'):
            need = round(need, 2)
        elif suction:
            need *= SUCTION_FACTORS[family]
    measure = ('ML吸料 ' if style == 'K086' else 'ML') if suction else unit
    return {**group, 'StuffID': code, 'StuffName': name, 'StuffID_R': name, 'Dosage': dosage,
            'NeedQtyNew': need, 'WeightUnit_RNew': measure, 'WeightUnitRNew': measure,
            'RecipeUnitNew': {0: '%', 1: 'g/L'}.get(recipe, ''), 'WeightUnit_til': '吸料' if suction else '',
            'PhaseID_Rnew': phase_name, 'PhaseID_RNew': phase_name, 'PhaseIDRNew': phase_name}


def weight_pages(layout, header):
    left, _, top, bottom = map(float, layout['page']['Margins'].split(','))
    room = float(layout['page']['PageHeight']) - bottom
    bands = {band['kind']: band for band in layout['bands']}
    report_head, group_head = bands['ReportHeaderBand'], bands['GroupHeaderBand']
    detail, footer = bands['DetailBand'], bands['ReportFooterBand']

    def controls(band, data, offset):
        return [(control, data, offset, left) for control in band['controls']]

    pages = []
    page = controls(report_head, header, top)
    start = top + report_head['height']
    y = start
    for group, items in header['_groups']:
        first = True
        for line in items:
            # Keep a phase title with its first detail and repeat the title across a page break.
            need = detail['height'] + (group_head['height'] if first else 0)
            if y + need + footer['height'] > room:
                pages.append(page)
                page = controls(report_head, header, top)
                y, first = start, True
            if first:
                page.extend(controls(group_head, group, y))
                y += group_head['height']
                first = False
            page.extend(controls(detail, line, y))
            y += detail['height']
    page.extend(controls(footer, header, y))
    pages.append(page)
    return pages
