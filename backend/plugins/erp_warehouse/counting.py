from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import F, Sum, Value
from django.db.models.functions import NullIf
from django.utils import timezone

from plugins.erp_base import source_services
from plugins.erp_base.source_calculations import decimal, store_value
from plugins.erp_base.source_context import SourceDocumentContext
from plugins.erp_base.source_execution_state import active
from plugins.erp_base.source_inventory_queries import FAMILIES

from .models import InventoryCount, InventoryCountLine


DIMENSIONS = {
    'stuff': ('StorageUnitIDs', 'LotNo'),
    'article': ('BusinessUnitID', 'StorageUnitIDs'),
    'gray': ('BusinessUnitID', 'CustomerID', 'FactID', 'StorageUnitIDs', 'LotNo', 'ReceSheetNo', 'ColorID', 'GradeID'),
    'semi': ('BusinessUnitID', 'CustomerID', 'FabricID', 'StorageUnitIDs', 'LotNo', 'ReceSheetNo', 'ColorID', 'StockUnit'),
    'product': ('BusinessUnitID', 'CustomerID', 'FactID', 'StorageUnitIDs', 'LotNo', 'ColorID', 'CheckNo'),
}
ADJUSTMENTS = dict(zip(('stuff', 'article', 'gray', 'semi', 'product'),
                       ('Stuff', 'Article', 'Gray', 'Semi', 'Prod')))
LEDGER_FAMILIES = {values[0]: family for family, values in FAMILIES.items()}
ADJUST_FIELDS = {
    'Qty': ('PaperQty', 'RealQty', 'AdjustQty'),
    'Rolls': ('PaperRolls', 'RealRolls', 'AdjustRolls'),
    'Packs': ('PaperPacks', 'RealPacks', 'AdjustPacks'),
    'WeightQty': ('PaperWeight', 'RealWeightQty', 'AdjustWeightQty'),
    'LengthQty': ('PaperLength', 'RealLengthQty', 'AdjustLengthQty'),
}


def model(table):
    return apps.get_model('erp_warehouse.SourceDye' + table)


def spec(family):
    table, _, material, quantities = FAMILIES[family]
    return model(table), (material, *DIMENSIONS[family]), [key for key, _ in quantities if key != 'Money']


def lock_scopes(scopes):
    if not scopes or connection.vendor != 'postgresql':
        return
    with connection.cursor() as cursor:
        for family, warehouse in sorted(set(scopes)):
            key = sha256(f'erp.stock:{family}:{warehouse}'.encode()).digest()[:8]
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', [int.from_bytes(key, 'big', signed=True)])


def enabled_opening(family, warehouse, at=None):
    query = InventoryCount.objects.filter(kind=InventoryCount.Kind.OPENING, status=InventoryCount.Status.CONFIRMED,
                                          family=family, warehouse=warehouse)
    if at is not None:
        query = query.filter(baseline_at__lte=at)
    return query.first()


def identity(keys, values):
    return tuple(None if values.get(key) in (None, '') else str(values[key]).strip() or None for key in keys)


def measured(line):
    return {**line.actual, **line.adopted}


def accumulate(bucket, name, value):
    if value is not None:
        bucket[name] = bucket.get(name, Decimal(0)) + decimal(value)


def balance_rows(family, warehouse, at, *, location='', material='', materials=(), opening=None):
    ledger, keys, quantities = spec(family)
    if opening is None:
        opening = enabled_opening(family, warehouse, at)
    rows = active(ledger.objects.filter(old_ware_house_id=warehouse, old_book_date__lte=at))
    if opening is not None:
        rows = rows.filter(source_batch_id__isnull=True, old_book_date__gte=opening.baseline_at)
    if location:
        rows = rows.filter(old_storage_unit_ids=location)
    if material:
        rows = rows.filter(**{ledger.SOURCE_FIELDS[keys[0]]: material})
    if materials:
        rows = rows.filter(**{ledger.SOURCE_FIELDS[keys[0]] + '__in': materials})
    fields = {}
    for key in keys:
        field = ledger.SOURCE_FIELDS[key]
        if ledger._meta.get_field(field).get_internal_type() in ('CharField', 'TextField'):
            fields[key] = NullIf(field, Value(''))
        else:
            fields[key] = F(field)
    sums = {prefix + quantity: Sum(ledger.SOURCE_FIELDS[prefix + quantity])
            for quantity in quantities for prefix in ('In', 'Out')}
    totals = defaultdict(dict)
    if opening is not None:
        for line in opening.lines.all():
            dimensions = line.dimensions
            if ((location and dimensions.get('StorageUnitIDs') != location)
                or (material and dimensions.get(keys[0]) != material)
                or (materials and dimensions.get(keys[0]) not in materials)):
                continue
            bucket = totals[identity(keys, dimensions)]
            for name, value in measured(line).items():
                accumulate(bucket, name, value)
    for row in rows.order_by().values(**fields).annotate(**sums).iterator(chunk_size=2048):
        bucket = totals[identity(keys, row)]
        for quantity in quantities:
            accumulate(bucket, quantity, row['In' + quantity])
            outgoing = row['Out' + quantity]
            if outgoing is not None:
                accumulate(bucket, quantity, -outgoing)
    return totals


def check_movements(rows):
    scopes = defaultdict(set)
    for table, values in rows:
        if table in LEDGER_FAMILIES and values.get('WareHouseID'):
            family = LEDGER_FAMILIES[table]
            scopes[family, values['WareHouseID']].add(values.get(FAMILIES[family][2]))
    lock_scopes(scopes)
    current = {}
    for family, warehouse in scopes:
        opening = enabled_opening(family, warehouse)
        if opening is not None:
            materials = {value for value in scopes[family, warehouse] if value}
            current[family, warehouse] = (
                opening, balance_rows(family, warehouse, timezone.now(), materials=materials, opening=opening),
            )
    for table, values in rows:
        family = LEDGER_FAMILIES.get(table)
        warehouse = values.get('WareHouseID')
        if (family, warehouse) not in current:
            continue
        opening, totals = current[family, warehouse]
        when = values.get('BookDate')
        if when is not None and timezone.is_naive(when):
            when = timezone.make_aware(when)
        if when is None or when < opening.baseline_at:
            raise ValidationError('本仓已启用期初，新收发日期须在交接时点之后。原单可通过原值导入留存。')
        if when > timezone.now():
            raise ValidationError('已启用期初的仓库须按实际收发时间办理。')
        _, keys, quantities = spec(family)
        marker = identity(keys, values)
        if not marker[0]:
            raise ValidationError(f'{warehouse} 仓已启用期初，请录入实际物料。')
        issues = [key for key in quantities
                  if decimal(values.get('Out' + key) or 0) > 0 or decimal(values.get('In' + key) or 0) < 0]
        if issues and marker not in totals:
            matches = [key for key, amounts in totals.items()
                       if key[0] == marker[0] and all(wanted is None or wanted == actual for wanted, actual in zip(marker, key))
                       and any(amounts.get(name, 0) > 0 for name in issues)]
            if len(matches) == 1:
                marker = matches[0]
                values.update(dict(zip(keys, marker)))
            elif len(matches) > 1:
                raise ValidationError(f'{warehouse} 仓的 {marker[0]} 对应多个库存维度，请按实际库位或批次分别出库。')
        bucket = totals[marker]
        for key in quantities:
            incoming = decimal(values.get('In' + key))
            outgoing = decimal(values.get('Out' + key))
            accumulate(bucket, key, incoming)
            accumulate(bucket, key, None if outgoing is None else -outgoing)
            if key in issues and bucket[key] < 0:
                raise ValidationError(f'{warehouse} 仓的 {marker[0]} 可用 {key} 不足。')


def keep_historical(family, queryset, warehouse_field):
    warehouses = InventoryCount.objects.filter(
        kind=InventoryCount.Kind.OPENING, status=InventoryCount.Status.CONFIRMED, family=family,
    ).values('warehouse')
    if queryset.filter(source_batch_id__isnull=False, **{warehouse_field + '__in': warehouses}).exists():
        raise ValidationError('已启用期初的仓库保留历史收发，请从实际新业务办理。')


def removed_supply(family, rows):
    ledger, keys, quantities = spec(family)
    fields = [ledger.SOURCE_FIELDS[name] for name in keys]
    opening = InventoryCount.objects.filter(
        kind=InventoryCount.Kind.OPENING, status=InventoryCount.Status.CONFIRMED, family=family,
    ).values('warehouse')
    result = []
    scope = rows.filter(source_batch_id__isnull=True, old_ware_house_id__in=opening)
    for entry in scope.values('old_ware_house_id', 'old_book_date', *fields,
                              *(ledger.SOURCE_FIELDS['In' + key] for key in quantities)):
        measured = [key for key in quantities if (entry[ledger.SOURCE_FIELDS['In' + key]] or 0) > 0]
        if measured:
            marker = identity(keys, dict(zip(keys, (entry[field] for field in fields))))
            result.append((family, entry['old_ware_house_id'], entry['old_book_date'], marker, measured))
    return result


def check_removed_supply(rows):
    lock_scopes((family, warehouse) for family, warehouse, _, _, _ in rows)
    for family, warehouse, day, key, quantities in rows:
        opening = enabled_opening(family, warehouse)
        if opening is None or day is None or day < opening.baseline_at:
            continue
        amounts = balance_rows(family, warehouse, timezone.now(), materials=[key[0]], opening=opening).get(key, {})
        if any(amounts.get(name, 0) < 0 for name in quantities):
            raise ValidationError(f'{warehouse} 仓的 {key[0]} 已有后续出库，请先撤销相关出库。')


def encoded(quantities):
    return {name: format(value, 'f') for name, value in quantities.items()}


@transaction.atomic
def start(data, actor):
    values = data.copy()
    if values['kind'] == InventoryCount.Kind.OPENING and (values['location'] or values['material']):
        raise ValidationError('切换期初按整仓办理。')
    family, warehouse = values['family'], values['warehouse']
    lock_scopes([(family, warehouse)])
    if values['kind'] == InventoryCount.Kind.OPENING and enabled_opening(family, warehouse):
        raise ValidationError('本仓已启用期初。')
    if values['baseline_at'] > timezone.now():
        raise ValidationError('盘点基准时点不能晚于当前时间。')
    item = InventoryCount.objects.create(number='PD' + uuid4().hex[:16].upper(), **values,
                                         creator=actor, modifier=actor, dept_belong_id=actor.dept_id)
    _, keys, _ = spec(family)
    snapshot_at = item.baseline_at - timedelta(microseconds=1) if item.kind == InventoryCount.Kind.OPENING else item.baseline_at
    totals = balance_rows(family, warehouse, snapshot_at, location=item.location, material=item.material)
    InventoryCountLine.objects.bulk_create([
        InventoryCountLine(document=item, dimensions=dict(zip(keys, dimensions)), book=encoded(amounts))
        for dimensions, amounts in totals.items() if any(amounts.values())
    ])
    return item


def require_draft(item):
    if item.status != InventoryCount.Status.DRAFT:
        raise ValidationError('盘点已复核。')


def numbers(family, quantities):
    ledger, _, valid = spec(family)
    result = {}
    for key, value in quantities.items():
        if key not in valid:
            raise ValidationError(f'{key} 不属于本仓类。')
        if value in (None, ''):
            continue
        field = ledger._meta.get_field(ledger.SOURCE_FIELDS['In' + key])
        number = field.clean(value, None)
        if number < 0:
            raise ValidationError('实盘数须大于或等于零。')
        result[key] = str(number)
    return result


@transaction.atomic
def save_lines(item, inputs):
    item = InventoryCount.objects.select_for_update().get(pk=item.pk)
    require_draft(item)
    ledger, keys, _ = spec(item.family)
    current = {line.pk: line for line in item.lines.all()}
    known = {identity(keys, line.dimensions) for line in current.values()}
    for data in inputs:
        if data.get('id'):
            line = current.get(data['id'])
            if line is None:
                raise ValidationError('明细不属于本盘点单。')
        else:
            source = data['dimensions']
            dims = {key: source.get(key) or None for key in keys}
            if not dims[keys[0]]:
                raise ValidationError('请填写物料编码。')
            if (item.location and item.location != dims.get('StorageUnitIDs')) or (item.material and item.material != dims[keys[0]]):
                raise ValidationError('账外实物须属于本次盘点范围。')
            for key, value in dims.items():
                if value is not None:
                    ledger._meta.get_field(ledger.SOURCE_FIELDS[key]).clean(value, None)
            marker = identity(keys, dims)
            if marker in known:
                raise ValidationError('同库存维度的实物请录入已有明细。')
            known.add(marker)
            line = InventoryCountLine(document=item, dimensions=dims, book={})
        line.actual = numbers(item.family, data['actual'])
        if 'adopted' in data:
            line.adopted = numbers(item.family, data['adopted'])
        if set(line.adopted) - line.actual.keys():
            raise ValidationError('请先录入原实盘，再填写复盘采用值。')
        line.notes = data['notes']
        line.save()
    return item


def adjusted_quantities(line):
    return {key: decimal(actual) - decimal(line.book.get(key, '0')) for key, actual in measured(line).items()}


def adjustment(item, actor, lines):
    from plugins.erp_base.numbering import lock_model

    table = ADJUSTMENTS[item.family] + 'StockAdjust'
    header_model = model(table)
    line_model = model(table + 'Detail')
    lock_model(header_model)
    no = item.number
    status = 33
    head = source_services.write(header_model, {
        '_entry': table, 'old_sheet_series': no, 'old_sheet_no': no, 'old_sheet_date': timezone.now(),
        'old_sheet_kind': status, 'old_ware_house_id': item.warehouse, 'old_remarks': no,
    }, actor=actor, apply_effects=False)
    projection = {}
    for index, line in enumerate(lines, 1):
        details = {**line.dimensions, 'Remarks': line.notes, 'DetailNo': f'{no}-{index}'}
        for key, amount in adjusted_quantities(line).items():
            if key in ADJUST_FIELDS:
                paper, actual, delta = ADJUST_FIELDS[key]
                details.update({paper: line.book.get(key), actual: measured(line)[key], delta: amount})
        values = dict(store_value(line_model(), key, value) for key, value in details.items()
                      if key in line_model.SOURCE_FIELDS)
        detail = source_services.write(line_model, {**values, 'source_parent_1': head}, actor=actor, apply_effects=False)
        projection[str(detail.pk)] = line.pk
    context = SourceDocumentContext.objects.get(entity=head._meta.label, object_id=head.pk)
    context.effects = {**context.effects, 'inventory_count': {'id': item.pk, 'lines': projection}}
    context.save(update_fields=['effects', 'update_datetime'])
    return head


def count_movements(item, context):
    reference = context.effects['inventory_count']
    count = InventoryCount.objects.get(pk=reference['id'])
    ledger, _, _ = spec(count.family)
    details = dict(model(item.SOURCE_TABLE + 'Detail').objects.filter(source_parent_1=item)
                   .values_list('pk', 'old_detail_no'))
    numbers = {line: details[int(pk)] for pk, line in reference['lines'].items()}
    for line in count.lines.filter(pk__in=reference['lines'].values()):
        yield ledger.SOURCE_TABLE, {
            'BookDate': item.old_sheet_date, 'BookKind': item.old_sheet_kind, 'WareHouseID': count.warehouse,
            'SheetSeries': item.old_sheet_series, 'SheetNo': item.old_sheet_no, 'Remarks': line.notes, 'DetailNo': numbers[line.pk],
            **line.dimensions, **{'In' + key: amount for key, amount in adjusted_quantities(line).items()},
        }


@transaction.atomic
def confirm(item, actor, *, empty=False):
    item = InventoryCount.objects.select_for_update().get(pk=item.pk)
    require_draft(item)
    opening = item.kind == InventoryCount.Kind.OPENING
    if not opening:
        from plugins.erp_base.numbering import lock_model
        lock_model(model(ADJUSTMENTS[item.family] + 'StockAdjust'))
    lock_scopes([(item.family, item.warehouse)])
    lines = list(item.lines.all())
    if not lines and (not opening or not empty):
        raise ValidationError('请录入实盘明细，或明确确认空仓。')
    if opening and enabled_opening(item.family, item.warehouse):
        raise ValidationError('本仓已启用期初。')
    existing = enabled_opening(item.family, item.warehouse)
    if not opening and existing is not None and item.baseline_at < existing.baseline_at:
        raise ValidationError('本盘点早于库存交接，请按新库存期初重新盘点。')
    for line in lines:
        counted = measured(line)
        if not counted or set(line.book) - counted.keys():
            raise ValidationError('请填完实盘数量。明确无货时填 0。')
    if not opening:
        differences = [line for line in lines if any(adjusted_quantities(line).values())]
        if differences:
            adjustment(item, actor, differences)
    item.status = InventoryCount.Status.CONFIRMED
    item.confirmed_at = timezone.now()
    item.confirmed_by = actor
    item.modifier = actor
    item.save(update_fields=['status', 'confirmed_at', 'confirmed_by', 'modifier', 'update_datetime'])
    return item
