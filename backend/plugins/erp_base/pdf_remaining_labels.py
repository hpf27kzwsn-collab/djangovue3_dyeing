"""Read-only bindings for packing labels, winding schedule slips and machine signs."""
from rest_framework.exceptions import PermissionDenied, ValidationError

from .pdf_job_cards import FRONT_YARN_STYLES, card_entry
from .pdf_production_labels import label_number
from .pdf_references import reference_lookup
from .source_business_updates import matching
from .source_execution_state import active
from .source_material_display import MaterialNames, normalize


def source_value(names, item, field):
    if item is None:
        return None
    physical = item.SOURCE_FIELDS[field]
    return getattr(item, physical) if names.allowed(type(item), physical) else None


def same_batch(names, label, item, fields):
    return active(names.source(label, fields)).filter(source_batch_id=item.source_batch_id)


def one_reference(query, **keys):
    rows = list(matching(query, **keys)[:2])
    return rows[0] if len(rows) == 1 else None


def display_name(names, item, value, entity, code, display):
    key = normalize(value)
    return reference_lookup(names, entity, item.source_batch_id, [key], code, display).get(key)


def grade_job(names, item):
    records = same_batch(names, 'erp_production.SourceDyeJobSheet', item, ('old_sheet_no',))
    if item.source_parent_1_id:
        return records.filter(pk=item.source_parent_1_id).first()
    return one_reference(records, SheetNo=source_value(names, item, 'JobSheetNo'))


def front_yarn_style(request, item):
    names = MaterialNames(request)
    job = grade_job(names, item)
    if job is None or not names.allowed(type(job), 'old_job_sheet_type'):
        return None
    return FRONT_YARN_STYLES.get(card_entry(job)[0])


PACK_FIELDS = ('BarCode', 'CustSelfNo', 'ContractNo', 'RollNo', 'Rolls', 'CustQty', 'NetKg', 'JobSheetNo', 'GradeID',
               'CustColorNum', 'ColorNum', 'ColorID', 'LabelRemarks', 'LabelWareHouse', 'ColorRemarks', 'WindingID',
               'PackTime', 'PreField1', 'LotNo', 'Whether', 'ShipMentType', 'ProdName', 'Spec')


def package_values(request, item, style):
    names = MaterialNames(request)
    values = {key: source_value(names, item, key) for key in PACK_FIELDS}
    job = grade_job(names, item)
    order = None
    if job:
        orders = same_batch(names, 'erp_production.SourceDyeJobCombineOrder', job, ('old_sheet_series', 'old_check_no'))
        order = one_reference(orders, SheetSeries=source_value(names, job, 'SheetSeries'),
                              CheckNo=source_value(names, item, 'CheckNo'))
    customer_from = job if style in ('H021', 'H022', 'QC05', 'QC06') else order
    customer = source_value(names, customer_from, 'CustomerID')
    customer_name = display_name(names, item, customer, 'erp_base_sourcedyepcustomer', 'old_customer_id', 'old_name_c')
    color_remarks = values['ColorRemarks'] or ''
    direction = '经纱' if color_remarks.find('经纱') > color_remarks.find('纬纱') else ('纬纱' if '纬纱' in color_remarks else '')
    number = label_number(source_value(names, job, 'CustJobNo') if order else None, values['JobSheetNo'], values['GradeID'])
    projected = {
        'JobSheetNo': number, 'ColorNum': values['CustColorNum'] or values['ColorNum'], 'ColorRemarks': direction,
        'CustSelfProduct': (source_value(names, job, 'CustSelfProduct') or '').replace('  ', ''),
        'CustomerNameC': customer_name,
    }
    values.update({f'{source}.{field}': value for source in ('WRYPrintList', 'QCPrintList')
                   for field, value in projected.items()})
    for field in ('CustQty', 'NetKg'):
        values['WRYPrintList.' + field] = values[field] or None
    if style in ('QC05', 'QC06') and job:
        new_product = source_value(names, job, 'NewProdID')
        assignments = same_batch(names, 'erp_production.SourceDyeJobAssign', job, ('old_sheet_series', 'old_supplier_id'))
        selected = matching(assignments, SheetSeries=source_value(names, job, 'SheetSeries')).order_by('pk').first()
        supplier = source_value(names, selected, 'SupplierID')
        values['NewProdID_R'] = display_name(names, item, new_product, 'erp_base_sourcedyepgray',
                                             'old_gray_id', 'old_name_c') or new_product
        values['SupplierID_R'] = display_name(names, item, supplier, 'erp_base_sourcedyepcustomer',
                                              'old_customer_id', 'old_short_name') or supplier
    values['calculatedField3'] = values['LotNo']
    values['calculatedField4'] = '有' if values['Whether'] is not None else ''
    values['LabelRemarks_R'] = values['LabelRemarks']
    return values


def tube_values(request, item, style):
    names = MaterialNames(request)
    parents = same_batch(names, 'erp_production.SourceDyeTightTubePlan', item, ('old_sheet_series',))
    head = one_reference(parents, SheetSeries=source_value(names, item, 'Sheetseries'))
    if head is None:
        raise ValidationError({'Sheetseries': '未找到此排产明细的唯一可查询表头。'})
    values = {key: source_value(names, item, key) for key in item.SOURCE_FIELDS}
    product = values['ProdID']
    values['ProdID_R'] = display_name(names, item, product, 'erp_base_sourcedyepgray', 'old_gray_id', 'old_name_c') or product
    values['WindingID_R'] = display_name(names, item, values['WindingID'], 'erp_base_sourcedyehemployee',
                                         'old_emp_id', 'old_name')
    values['SheetNo'] = source_value(names, head, 'SheetNo')
    values['SheetDate'] = source_value(names, head, 'SheetDate')
    return values


def machine_values(request, item, style):
    names = MaterialNames(request)
    if not all(names.allowed(type(item), item.SOURCE_FIELDS[field]) for field in ('MachineID', 'Name', 'BusinessUnitID')):
        raise PermissionDenied('机台标牌需要查询机台编号、名称和分厂。')
    unit, machine, name = (source_value(names, item, field) for field in ('BusinessUnitID', 'MachineID', 'Name'))
    display = display_name(names, item, unit, 'erp_base_sourcedyepdept', 'old_dept_id', 'old_name') if normalize(unit) != '00' else None
    if not (display and machine and name):
        raise ValidationError({'BusinessUnitID': '机台标牌需要机台编号、机台名称和有效的原部门名称。'})
    return {'Name': name, 'BusinessUnitID_R': display, 'calculatedField3': f'{machine}&{display}{name}',
            '_symbology': {'CompactionMode': 'Byte', 'ErrorCorrectionLevel': 'L'}}
