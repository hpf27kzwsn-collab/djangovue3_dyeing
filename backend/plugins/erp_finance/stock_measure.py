from decimal import Decimal

from django.core.exceptions import ValidationError

from .material_items import RULE_ARCHIVES, archive_records


UNIT_NAMES = {'k': 'kg', 'kg': 'kg', '公斤': 'kg', '千克': 'kg',
              't': '吨', '吨': '吨', 'm': '米', '米': '米', '斤': '斤', 'g': 'g', '克': 'g'}
WEIGHT = {'kg': Decimal(1), '吨': Decimal(1000), '斤': Decimal('0.5'), 'g': Decimal('0.001')}
FABRIC_UNITS = {1: 'kg', 3: '米'}
PRECISION = Decimal('0.000001')


def unit(value):
    key = str(value or '').strip()
    return UNIT_NAMES.get(key.lower(), key)


def quantity_in(quantity, original, target, measured=None):
    original, target = unit(original), unit(target)
    if original and original == target:
        return quantity
    if original in WEIGHT and target in WEIGHT:
        return (quantity * WEIGHT[original] / WEIGHT[target]).quantize(PRECISION)
    if original and target and measured is not None and measured:
        return measured
    raise ValidationError(f'缺少从原单单位 {original or "空值"} 换算为库存科目单位 {target} 的实收或实发依据。')


def unit_price(amount, quantity):
    return (amount / quantity).quantize(PRECISION)


def ratio_quantity(quantity, original, target, basis):
    from .source_adapters import decimal_source

    if (not basis or unit(basis.get('unit')) != unit(original)
            or unit(basis.get('account_unit')) != unit(target)):
        return None
    raw = decimal_source(basis.get('raw_quantity', basis.get('quantity')))
    basic = decimal_source(basis.get('basic_quantity'))
    if not raw or raw <= 0 or not basic or basic <= 0:
        return None
    factor = basic / raw
    converted = quantity * factor
    if unit(target) == '件' and (factor != factor.to_integral_value() or converted != converted.to_integral_value()):
        return None
    rounded = converted.quantize(PRECISION)
    return rounded if rounded == converted else None


def movement_quantity(quantity, original, target, *, basis=None, measured=None, reference=None):
    original, target = unit(original), unit(target)
    if measured is not None and (not target or not reference or measured <= 0
                                 or target == '件' and measured != measured.to_integral_value()):
        raise ValidationError('请填写有效的实发或实退基本单位数量及其确认依据。')
    known = quantity_in(quantity, original, target) if (
        original and (original == target or original in WEIGHT and target in WEIGHT)
    ) else ratio_quantity(quantity, original, target, basis)
    if known is not None and measured is not None and known != measured:
        raise ValidationError('实测数量与已确认的计量或批次换算不一致，请核实原单。')
    result = known if known is not None else measured
    if result is None or result <= 0:
        raise ValidationError(f'缺少从原单单位 {original or "空值"} 换算为库存科目单位 {target} 的依据。')
    return result


def issue_receipt(book, rule, fact, material):
    from .source_adapters import SOURCES, source_queryset
    from .models import VoucherGenerationLog
    from django.apps import apps

    receipt = fact['source_values']['issue_stock'].get('receipt_number')
    if not receipt:
        return None
    family = 'fabric-in' if rule.startswith('fabric') else 'article-in' if rule.startswith('article') else 'stuff-in'
    spec = SOURCES[family]
    model = apps.get_model(spec.detail)
    material_field = {'fabric-in': 'old_gray_id', 'article-in': 'old_article_id', 'stuff-in': 'old_stuff_id'}[family]
    detail_field = 'old_rece_sheet_no' if family == 'fabric-in' else 'old_detail_no'
    rows = list(source_queryset(model, None).filter(
        **{detail_field: receipt, material_field: material.code},
        source_parent_1__old_ware_house_id=fact['partner'],
    ).values_list('pk', flat=True)[:2])
    if len(rows) != 1:
        return None
    logs = list(VoucherGenerationLog.objects.filter(
        voucher__book=book, rule__code=family, material=material, source_line_pk=rows[0],
        is_active=True, voucher__voided_at__isnull=True, source_values__has_key='finance_measure',
    ).exclude(voucher__corrections__correction='red', voucher__corrections__status='posted')[:2])
    return logs[0] if len(logs) == 1 else None


def stock_unit(code, material):
    field = 'old_unit' if code.startswith('article') else 'old_stock_unit'
    raw = archive_records(RULE_ARCHIVES[code], material).values_list(field, flat=True).first()
    if code.startswith(('stuff', 'dye')) and raw == '1':
        return 'kg'
    return FABRIC_UNITS.get(raw, '') if code == 'fabric-in' else unit(raw)


def receipt_measure(code, fact, account_unit):
    from .source_adapters import decimal_source

    values = fact['source_values']
    master = stock_unit(code, values['material_code'])
    current = fact['quantity']
    source = values['receipt_input']
    original, dual = master, None
    if code == 'fabric-in':
        original = FABRIC_UNITS.get(source['unit'], '')
        length = decimal_source(source['length'])
        current = length if original == '米' else current
        if {original, unit(account_unit)} == {'kg', '米'}:
            dual = length if unit(account_unit) == '米' else fact['quantity']
    elif code == 'stuff-in':
        original = unit(source['unit']) or master
    elif unit(source['pack_unit']) == unit(account_unit):
        dual = decimal_source(source['pack_quantity'])
    terms = values.get('purchase_receipt_terms')
    if terms:
        original = terms['stock_unit']
        if current != decimal_source(terms['stock_quantity']):
            raise ValidationError('入库数量与采购收货确认的实际数量不符。')
        if unit(account_unit) == terms['pricing_unit'] and unit(account_unit) != original:
            dual = decimal_source(terms['pricing_quantity'])
    if 'moves' in source:
        moves = source['moves']
        if len(moves) != 1:
            raise ValidationError('入库明细没有唯一对应的实际入库流水。')
        _, *quantities = moves[0]
        quantities = [decimal_source(value) for value in quantities]
        expected = quantities[1] if code == 'fabric-in' and original == '米' else quantities[0]
        if current != expected or (code == 'fabric-in' and dual is not None and dual != (
            quantities[1] if unit(account_unit) == '米' else quantities[0]
        )):
            raise ValidationError('原单实收数量或双计量与库存流水不一致。')
    if current is None or current <= 0 or dual is not None and dual < 0:
        raise ValidationError('原单缺少可核实的正数实收数量。')
    result = quantity_in(current, original, account_unit, dual)
    if result <= 0:
        raise ValidationError('实际入库数量换算后不足最小记账精度。')
    return result, {'quantity': str(current), 'unit': original, 'account_unit': account_unit,
                    'dual': str(dual) if dual is not None else None, 'basic_quantity': str(result)}
