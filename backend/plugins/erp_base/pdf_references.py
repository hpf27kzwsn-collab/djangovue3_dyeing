from collections import defaultdict

from django.db.models.functions import RTrim, Upper

from system.catalog import ENTITIES
from .pdf_forms import (ARTICLE_RECEIPT, DISPATCH, GRAY_RECEIPT, PURCHASE_ORDER, PURCHASE_ORDER_NUMBER,
                        QUOTE, RECEIPT_HEADER_REFERENCES, RECEIPT_UNIT, STUFF_RECEIPT)
from .source_material_display import ARCHIVES, normalize


MATERIAL_RECEIPT_UNITS = {
    STUFF_RECEIPT: ('stuff', 'old_stuff_id', 'old_stock_unit', 'old_qty'),
    ARTICLE_RECEIPT: ('article', 'old_article_id', 'old_unit', 'old_in_qty'),
}


RECEIPT_UNIT_LABELS = {
    'k': 'kg', 'kg': 'kg', '公斤': 'kg', '千克': 'kg', 't': '吨', 'm': '米', 'g': 'g', '克': 'g',
}
PRINT_PRICE_UNITS = {1: 'kg', 2: '吨', 3: '米', 4: '条', 5: '缸', 6: '码'}
PRINT_FABRIC_UNITS = {1: 'kg', 3: '米'}


def receipt_unit_label(value):
    label = str(value or '').strip()
    return RECEIPT_UNIT_LABELS.get(label.lower(), label)


def document_unit_value(entry, key, value):
    if key == 'old_price_unit' and entry in (PURCHASE_ORDER, QUOTE):
        return PRINT_PRICE_UNITS.get(value, value)
    if key == 'old_stock_unit' and entry == 'erp_production_sourcedyejobsheet':
        return PRINT_FABRIC_UNITS.get(value, value)
    if key in ('old_article_unit', 'old_stuff_unit', 'old_pack_unit', 'old_weight_unit', 'old_unit'):
        return receipt_unit_label(value)
    return value


def reference_lookup(reader, entity, batch, keys, source, target):
    keys = set(keys) - {''}
    if not keys:
        return {}
    query = reader.source(ENTITIES[entity]._meta.label, (source, target)).filter(source_batch_id=batch)
    matched = defaultdict(set)
    for key, value in query.annotate(ref_key=Upper(RTrim(source))).filter(ref_key__in=keys).values_list('ref_key', target):
        if value and value.strip():
            matched[key].add(value.rstrip(' '))
    return {key: next(iter(values)) for key, values in matched.items() if len(values) == 1}


def document_company(reader, item):
    if not reader.allowed(type(item), 'old_business_unit_id'):
        return ''
    code = normalize(item.old_business_unit_id)
    return reference_lookup(reader, 'erp_base_sourcedyescorptitle', item.source_batch_id, (code,),
                            'old_code', 'old_title').get(code, '')


def receipt_header_reference(reader, item, key):
    source, _, entity, code_field, name_field = RECEIPT_HEADER_REFERENCES[key]
    field = item.SOURCE_FIELDS[source]
    if not reader.allowed(type(item), field):
        return None
    code = normalize(getattr(item, field))
    return reference_lookup(reader, entity, item.source_batch_id, (code,), code_field, name_field).get(code)


def receipt_unit_inputs(reader, entry, detail, columns):
    if entry not in MATERIAL_RECEIPT_UNITS:
        return []
    _, code, _, quantity = MATERIAL_RECEIPT_UNITS[entry]
    needed = []
    if quantity in columns or RECEIPT_UNIT in columns:
        needed.append(code)
    if 'old_pack_qty' in columns:
        needed.append('old_pack_unit')
    return [field for field in needed if reader.allowed(detail, field)]


def apply_receipt_units(reader, entry, batch, rows, inputs):
    if entry not in MATERIAL_RECEIPT_UNITS:
        return {}
    family, field, archive_unit, quantity = MATERIAL_RECEIPT_UNITS[entry]
    master, code, _ = ARCHIVES[family]
    units = reference_lookup(reader, 'erp_base_' + master.lower(), batch,
                             (normalize(row[field]) for row in rows), code, archive_unit) if field in inputs else {}
    for row in rows:
        value = units.get(normalize(row.get(field)))
        row[RECEIPT_UNIT] = 'kg' if family == 'stuff' and value == '1' else receipt_unit_label(value)
    return {quantity: RECEIPT_UNIT, 'old_pack_qty': 'old_pack_unit'}


def reference_inputs(reader, entry, detail, columns):
    if entry == DISPATCH and 'old_order_sheet_no' in dict(columns):
        inputs = ('old_check_no',)
    elif entry == GRAY_RECEIPT and PURCHASE_ORDER_NUMBER in dict(columns):
        inputs = ('old_pur_detail_no', 'old_purchase_orders')
    else:
        return []
    return [key for key in inputs if reader.allowed(detail, key)]


def populate_references(reader, entry, batch, rows, inputs):
    if entry == DISPATCH:
        missing = [row for row in rows if not normalize(row['old_order_sheet_no'])]
        keys = [normalize(row['old_check_no']) for row in missing]
        series = reference_lookup(reader, 'erp_sales_sourcedyeordercolor', batch, keys, 'old_check_no', 'old_sheet_series')
        numbers = reference_lookup(reader, 'erp_sales_sourcedyeordermain', batch, map(normalize, series.values()),
                                   'old_sheet_series', 'old_sheet_no')
        for row in missing:
            row['old_order_sheet_no'] = numbers.get(normalize(series.get(normalize(row['old_check_no']))))
        return

    keys = [normalize(row[field]) for row in rows for field in inputs]
    series = reference_lookup(reader, 'erp_purchase_sourcedyepurdetail', batch, keys, 'old_detail_no', 'old_sheet_series')
    numbers = reference_lookup(reader, PURCHASE_ORDER, batch, map(normalize, series.values()),
                               'old_sheet_series', 'old_sheet_no')
    for row in rows:
        candidates = {numbers.get(normalize(series.get(normalize(row[field])))) for field in inputs} - {None}
        if len(candidates) == 1:
            row[PURCHASE_ORDER_NUMBER] = next(iter(candidates))
