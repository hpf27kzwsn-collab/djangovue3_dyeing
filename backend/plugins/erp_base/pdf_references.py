from collections import defaultdict

from django.db.models.functions import RTrim, Upper

from system.catalog import ENTITIES
from .pdf_forms import DISPATCH, GRAY_RECEIPT, PURCHASE_ORDER, PURCHASE_ORDER_NUMBER
from .source_material_display import normalize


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
