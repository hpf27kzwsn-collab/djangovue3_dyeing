"""采购取价、单位及已采用量价依据。"""
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from plugins.erp_base.source_provenance import is_historical
from plugins.erp_finance.material_items import ARCHIVE_FIELDS, archive_queryset, archive_records
from plugins.erp_finance.stock_measure import FABRIC_UNITS, WEIGHT, unit

from .models import PurchaseLinePricing, PurchasePrice


HEADS = {
    'PurMain': ('old_supplier_id', [('PurDetail', 'source_parent_2')]),
    'ArticlePurMain': ('supplier_id', [('PurDetail', 'source_parent_1'), ('ArticlePurDetail', 'source_parent_1')]),
    'StuffPurMain': ('supplier_id', [('PurDetail', 'source_parent_3'), ('StuffPurDetail', 'source_parent_1')]),
    'FabricPurMain': ('old_supplier_id', [('FabricPurDetail', 'source_parent_1')]),
}
LINES = {'PurDetail', 'ArticlePurDetail', 'StuffPurDetail', 'FabricPurDetail'}
INDEPENDENT = {'ArticlePurDetail', 'StuffPurDetail'}
PRICE_UNITS = {1: 'kg', 2: '吨', 3: '米', 4: '条', 5: '缸', 6: '码'}
PRICE_CODES = {name: code for code, name in PRICE_UNITS.items()}
SIX = Decimal('0.000001')
CENT = Decimal('0.01')
PRICE_INPUTS = {'old_gray_id', 'old_article_id', 'old_stuff_id', 'old_article_kind_id', 'old_stuff_kind_id',
                'material_archive_type', 'material_archive_id', 'old_price_unit', 'old_unit', 'old_article_unit',
                'old_stuff_unit', 'old_pack_unit'}


def quantize(value, step=SIX):
    return value.quantize(step, rounding=ROUND_HALF_UP)


def purchase_model(table):
    return apps.get_model('erp_purchase', 'SourceDye' + table)


def origin(row):
    return {'source_model': row._meta.label, 'source_line_id': row.pk}


def state(row):
    if row.SOURCE_TABLE in LINES and row.pk is not None:
        return PurchaseLinePricing.objects.select_related('purchase_price').filter(**origin(row)).first()


def parent(row):
    from plugins.erp_base.source_services import parents
    values = parents(row)
    return values[0] if len(values) == 1 else None


def supplier(head):
    return (getattr(head, HEADS[head.SOURCE_TABLE][0]) or '').strip() or None


def currency(head):
    if head.SOURCE_TABLE == 'ArticlePurMain' and head.old_currency_id:
        return head.old_currency_id.strip().upper()
    return base_currency()


def base_currency():
    from plugins.erp_finance.models import AccountBook
    return AccountBook.objects.filter(code='GENERAL').values_list('currency', flat=True).first() or 'CNY'


def purchase_day(head):
    at = head.old_sheet_date
    if at is not None and at.year > 1900:
        return timezone.localtime(at).date() if timezone.is_aware(at) else at.date()


def child_queries(head):
    from plugins.erp_base.source_execution_state import active
    for table, field in HEADS[head.SOURCE_TABLE][1]:
        yield active(purchase_model(table).objects.filter(**{field: head}))


def material(row, head):
    if row.SOURCE_TABLE == 'FabricPurDetail':
        archive = row.material_archive_type
        if archive in ARCHIVE_FIELDS and row.material_archive_id:
            return archive, archive_queryset(archive).filter(pk=row.material_archive_id).first()
        return None, None
    archive, field = {
        'PurMain': ('fabric', 'old_gray_id'), 'ArticlePurMain': ('article', 'old_article_id'),
        'StuffPurMain': ('stuff', 'old_stuff_id'),
    }[head.SOURCE_TABLE]
    code = (getattr(row, field) or '').strip()
    records = archive_records(archive, code)
    kind = getattr(row, ARCHIVE_FIELDS[archive][3], None)
    if kind:
        records = records.filter(**{ARCHIVE_FIELDS[archive][3]: kind})
    matches = list(records[:2]) if code else []
    return archive, matches[0] if len(matches) == 1 else None


def standard_unit(value, archive=None):
    if archive == 'fabric' and isinstance(value, int):
        return FABRIC_UNITS.get(value, '')
    if archive == 'stuff' and value == '1':
        return 'kg'
    return unit(value)


def stock_unit(archive, record):
    if record is None:
        return ''
    return standard_unit(getattr(record, 'old_unit' if archive in {'article', 'cook'} else 'old_stock_unit', None), archive)


def declared_unit(row, archive, record):
    for field in {'article': ('old_article_unit', 'old_unit'), 'stuff': ('old_stuff_unit',)}.get(archive, ()):
        value = standard_unit(getattr(row, field, None), archive)
        if value:
            return value
    return PRICE_UNITS.get(getattr(row, 'old_price_unit', None)) or stock_unit(archive, record)


def group(name):
    return 'weight' if name in WEIGHT else name


def factor(original, target):
    """一目标单位相当的原单位数量。"""
    if original and original == target:
        return Decimal(1)
    if original in WEIGHT and target in WEIGHT:
        return WEIGHT[target] / WEIGHT[original]


def quote_for(head, archive, record, pricing_unit, *, lock=False):
    day = purchase_day(head)
    if not day or record is None or not pricing_unit:
        return None
    rows = PurchasePrice.objects.filter(
        supplier_id=supplier(head), archive_type=archive, archive_id=record.pk,
        currency=currency(head), unit_group=group(pricing_unit), effective_date__lte=day,
    )
    quote = (rows.select_for_update() if lock else rows).first()
    return quote if quote and (quote.expires_on is None or day < quote.expires_on) else None


def quantity_field(row, pricing_unit):
    if row.SOURCE_TABLE in INDEPENDENT and pricing_unit and pricing_unit == unit(row.old_pack_unit):
        return 'old_pack_qty'
    return 'old_qty'


def raw_price(pricing):
    return pricing.purchase_price.price * (pricing.quote_units_per_pricing_unit or Decimal(1))


def amounts(row, pricing):
    if not pricing.purchase_price_id:
        return None, None
    price = raw_price(pricing)
    saved_price = quantize(price)
    if price > 0 and saved_price == 0:
        raise ValidationError({'pricing_unit': '换算后超出单价有效精度，请改用较大的计价单位。'})
    quantity = getattr(row, pricing.pricing_quantity_field or 'old_qty')
    return saved_price, quantize(quantity * price, CENT) if quantity is not None else None


def prepare_head(head, creating, data):
    if is_historical(head):
        return
    supplier_key = HEADS[head.SOURCE_TABLE][0]
    value = supplier(head)
    if value and supplier_key in data:
        from django.db.models.functions import RTrim
        vendor = apps.get_model('erp_base', 'SourceDyePCustomer').objects.alias(code=RTrim('old_customer_id')).filter(
            code__iexact=value, old_cust_kind_id='1',
        ).values_list('old_customer_id', flat=True).first()
        if vendor is None:
            raise ValidationError({supplier_key: '请选择供应商档案，零散采购可以留空。'})
        value = vendor.strip()
    setattr(head, supplier_key, value)
    if head.SOURCE_TABLE == 'ArticlePurMain' and head.old_currency_id:
        head.old_currency_id = head.old_currency_id.strip().upper() or None
    if creating and 'old_sheet_date' not in data:
        head.old_sheet_date = None
    if 'SumAmount' in head.SOURCE_FIELDS and creating:
        head.old_sum_amount = None


def prepare(row, data, creating, *, previous=None, refresh=False, lock=True):
    if is_historical(row):
        return
    pricing = previous if previous is not None else state(row)
    if not creating and pricing is None and 'pricing_unit' not in data and not refresh:
        return
    head = parent(row)
    if head is None:
        raise ValidationError({'parent': '请选择本采购明细所属表头。'})
    if row.SOURCE_TABLE in INDEPENDENT:
        row.old_supplier_id = supplier(head)
    archive, record = material(row, head)
    prior_unit = pricing.pricing_unit if pricing else ''
    inferred = declared_unit(row, archive, record)
    selected = (unit(data['pricing_unit']) if 'pricing_unit' in data else
                inferred if PRICE_INPUTS.intersection(data) or not prior_unit else prior_unit)
    field = quantity_field(row, selected)
    old_field = (pricing.pricing_quantity_field or 'old_qty') if pricing else 'old_qty'
    if prior_unit and selected != prior_unit and field not in data:
        quantity = getattr(row, old_field)
        ratio = factor(selected, prior_unit)
        setattr(row, field, quantize(quantity * ratio) if quantity is not None and ratio else None)

    if pricing is None:
        pricing = PurchaseLinePricing(source_model=row._meta.label)
    if creating or refresh or selected != prior_unit or PRICE_INPUTS.intersection(data):
        quote = quote_for(head, archive, record, selected, lock=lock)
        pricing.purchase_price = quote
        pricing.quote_units_per_pricing_unit = factor(quote.quote_unit, selected) if quote and quote.quote_unit != selected else None
    pricing.pricing_unit = selected
    pricing.pricing_quantity_field = field if row.SOURCE_TABLE in INDEPENDENT else ''
    row.old_price, row.old_amount = amounts(row, pricing)
    if 'PriceUnit' in row.SOURCE_FIELDS:
        row.old_price_unit = PRICE_CODES.get(selected)
    return pricing


def save(row, pricing):
    pricing.source_line_id = row.pk
    pricing.save()


def refresh_head(head, before, actor):
    from plugins.erp_base.business import persist, snapshot
    fields = {HEADS[head.SOURCE_TABLE][0], 'old_currency_id', 'old_sheet_date'}
    after = snapshot(head)
    if is_historical(head) or not any(key in before and before[key] != after.get(key) for key in fields):
        return
    for rows in child_queries(head):
        for row in rows.select_for_update():
            pricing = state(row)
            if pricing is not None:
                updated = prepare(row, {}, False, previous=pricing, refresh=True)
                persist(row, actor)
                save(row, updated)


def load_page_pricing(model, rows):
    """Attach read-only pricing results to just this page or export batch."""
    table = model.SOURCE_TABLE
    if not rows or (table not in HEADS and table not in LINES):
        return
    ids = [row.pk for row in rows]
    if table in LINES:
        states = {state.source_line_id: state for state in PurchaseLinePricing.objects.filter(
            source_model=model._meta.label, source_line_id__in=ids,
        ).only('source_line_id', 'pricing_unit', 'purchase_price_id')}
        for row in rows:
            row._page_purchase_state = states.get(row.pk)
        return

    from plugins.erp_base.source_execution_state import active
    totals = {pk: {'known_subtotal': None, 'unpriced_count': 0} for pk in ids}
    # 不同明细表分别汇总，避免两组明细相互联接使金额倍增。
    for child, field in HEADS[table][1]:
        parent_id = field + '_id'
        lines = active(purchase_model(child).objects.filter(**{parent_id + '__in': ids}))
        groups = lines.order_by().values(parent_id).annotate(
            known=Sum('old_amount'), unpriced=Count('pk', filter=Q(old_amount__isnull=True)))
        for group in groups:
            total = totals[group[parent_id]]
            known, value = total['known_subtotal'], group['known']
            if value is not None:
                total['known_subtotal'] = value if known is None else known + value
            total['unpriced_count'] += group['unpriced']
    for row in rows:
        row._page_purchase_summary = totals[row.pk]


def summary(head):
    known = None
    count = unpriced = 0
    for rows in child_queries(head):
        value = rows.aggregate(known=Sum('old_amount'), count=Count('pk'),
                               unpriced=Count('pk', filter=Q(old_amount__isnull=True)))
        if value['known'] is not None:
            known = (known or Decimal(0)) + value['known']
        count += value['count']
        unpriced += value['unpriced']
    return {'total': None if unpriced else known, 'known_subtotal': known,
            'priced_count': count - unpriced, 'unpriced_count': unpriced}


def refresh_total(head, actor):
    from plugins.erp_base.business import persist
    if 'SumAmount' in head.SOURCE_FIELDS and not is_historical(head):
        values = summary(head)
        if values['total'] != head.old_sum_amount:
            head.old_sum_amount = values['total']
            persist(head, actor)


def require_priced(head):
    for rows in child_queries(head):
        ids = PurchaseLinePricing.objects.filter(source_model=rows.model._meta.label).values('source_line_id')
        if rows.filter(pk__in=ids, old_amount__isnull=True).exists():
            raise ValidationError({'old_price': '请先补充报价并对未定价明细重新取价。'})


@transaction.atomic
def reprice(row, actor):
    from plugins.erp_base.source_services import write
    return write(type(row), {}, row, actor, reprice_purchase=True)


def supplier_for_line(row, adopted=None):
    head = parent(row)
    if head is not None and not is_historical(row):
        if row.SOURCE_TABLE not in INDEPENDENT or (state(row) is not None if adopted is None else adopted):
            return supplier(head)
    return getattr(row, 'old_supplier_id', None)
