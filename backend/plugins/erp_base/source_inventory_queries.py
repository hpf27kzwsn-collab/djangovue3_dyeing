"""按原库存流水的实际维度查询；不重演历史出入库或叠加切换期初。"""
from django.apps import apps
from django.db.models import Sum, Count, Q, Value
from django.db.models.functions import NullIf


DIMENSIONS = ('BusinessUnitID', 'WareHouseID', 'StorageUnitIDs', 'SupplierID', 'CustomerID', 'Spec', 'LotNo',
              'StockUnit', 'Unit', 'WeightUnit', 'ReceSheetNo', 'ColorID', 'CheckNo', 'StockFlag')
FAMILIES = {
    'stuff': ('StuffStockBook', '染化料', 'StuffID', [('Qty', '原库存数量'), ('Money', '原库存金额')]),
    'article': ('ArticleStockBook', '机物料', 'ArticleID', [('Qty', '原库存数量'), ('Money', '原库存金额')]),
    'gray': ('GrayStockBook', '坯料', 'GrayID', [('Rolls', '粒数'), ('Packs', '件数'), ('LengthQty', '长度量'), ('WeightQty', '重量量')]),
    'semi': ('SemiStockBook', '半成品', 'ProdID', [('Rolls', '粒数'), ('Packs', '件数'), ('LengthQty', '长度量'), ('WeightQty', '重量量')]),
    'product': ('ProdStockBook', '成品', 'ProdID', [('Rolls', '粒数'), ('LengthQty', '长度量'), ('WeightQty', '重量量'), ('NetKg', '净重kg'), ('GrayQty', '坯量')]),
}


def spec(family):
    table, title, material, quantities = FAMILIES[family]
    model = apps.get_model('erp_warehouse.SourceDye' + table)
    dimensions = (['WareHouseID'] if family == 'stuff' else
                  [key for key in DIMENSIONS if key in model.SOURCE_FIELDS])
    columns = [(key, str(model._meta.get_field(model.SOURCE_FIELDS[key]).verbose_name))
               for key in (material, *dimensions)]
    columns.append(('row_count', '原流水条数'))
    for quantity, label in quantities:
        columns += [(quantity + '_in', label + '入'), (quantity + '_out', label + '出'),
                    (quantity + '_net', label + '收发净额'), (quantity + '_unknown', label + '双侧未填条数')]
    return model, material, dimensions, quantities, {'title': title + '原库存流水汇总', 'columns': columns, 'uses_units': False}


def _balance_groups(reader, filters, family):
    model, material, dimensions, quantities, report = spec(family)
    keys = [material, *dimensions]
    fields = [model.SOURCE_FIELDS[old] for old in keys]
    quantity_fields = [model.SOURCE_FIELDS[prefix + name] for name, label in quantities for prefix in ['In', 'Out']]
    query = reader.source(model, [*fields, *quantity_fields, model.SOURCE_FIELDS['BookDate']])
    # 汇总统一未填批号和收料引用，原流水保留原字段。
    blank_dimensions = ('LotNo', 'ReceSheetNo', 'StorageUnitIDs')
    for dimension in blank_dimensions:
        if dimension in dimensions:
            field = model.SOURCE_FIELDS[dimension]
            bucket = 'stock_' + field
            query = query.annotate(**{bucket:NullIf(field, Value(''))})
            fields[fields.index(field)] = bucket
    if 'start' in filters:
        query = query.filter(old_book_date__gte=filters['start'])
    if 'end' in filters:
        query = query.filter(old_book_date__lt=filters['end'])
    totals = {'row_count': Count('pk')}
    for quantity, label in quantities:
        incoming = model.SOURCE_FIELDS['In' + quantity]; outgoing = model.SOURCE_FIELDS['Out' + quantity]
        totals[quantity + '_in'] = Sum(incoming)
        totals[quantity + '_out'] = Sum(outgoing)
        totals[quantity + '_unknown'] = Count('pk', filter=Q(**{incoming + '__isnull': True, outgoing + '__isnull': True}))
    groups = query.order_by().values(*fields).annotate(**totals)

    def format_row(row):
        current = {old: row[field] for old, field in zip(keys, fields)}
        current['row_count'] = row['row_count']
        for quantity, label in quantities:
            incoming = row[quantity + '_in']; outgoing = row[quantity + '_out']
            # 未填两侧不制造结存；已记录单侧收发时另一侧表示没有该方向流水。
            net = None if incoming is None and outgoing is None else (0 if incoming is None else incoming) - (0 if outgoing is None else outgoing)
            current.update({quantity + '_in': None if incoming is None else str(incoming),
                quantity + '_out': None if outgoing is None else str(outgoing),
                quantity + '_net': None if net is None else str(net), quantity + '_unknown': row[quantity + '_unknown']})
        return current

    return groups.order_by(*fields), format_row


def balances(reader, filters, family):
    groups, format_row = _balance_groups(reader, filters, family)
    count = groups.count()
    offset = filters.get('_offset', (filters['page'] - 1) * filters['page_size'])
    return count, [format_row(row) for row in groups[offset:offset + filters['page_size']]]


def iter_balances(reader, filters, family, chunk_size):
    from contextlib import closing

    groups, format_row = _balance_groups(reader, filters, family)
    with closing(groups.iterator(chunk_size=chunk_size)) as rows:
        for row in rows:
            yield format_row(row)


def definitions():
    from functools import partial
    reports = {}; functions = {}
    for family in FAMILIES:
        key = 'source_stock_' + family
        reports[key] = spec(family)[-1]
        functions[key] = partial(balances, family=family)
    return reports, functions
