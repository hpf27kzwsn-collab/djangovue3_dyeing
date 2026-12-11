"""已定价采购的收货计量与按原入库金额退货。"""
from decimal import Decimal

from django.apps import apps
from django.core.exceptions import ValidationError

from plugins.erp_base.source_context import SourceDocumentContext, document_context

from . import pricing


def receipt(row, adopted, stock_unit, stock_quantity, measured=None):
    head = pricing.parent(row)
    if not adopted.purchase_price_id or row.old_amount is None:
        raise ValidationError('请先补充报价并对采购明细重新取价。')
    if head.old_right_status != 10:
        raise ValidationError('请先审核采购单。')
    if not stock_unit or stock_quantity is None or stock_quantity <= 0:
        raise ValidationError('请填写明确的实收单位及正数数量。')
    ratio = pricing.factor(adopted.pricing_unit, stock_unit)
    quantity = stock_quantity * ratio if ratio is not None else measured
    if quantity is None or quantity <= 0:
        raise ValidationError('请填写本批实收的采购计价数量，或采用有换算关系的单位。')
    currency = pricing.currency(head)
    exchange = Decimal(1) if currency == pricing.base_currency() else getattr(head, 'old_exchange_rate', None)
    if exchange is None or exchange <= 0:
        raise ValidationError('外币采购收货须有有效的本位币折算汇率。')
    value = quantity * pricing.raw_price(adopted) * exchange
    price = pricing.quantize(value / stock_quantity)
    amount = pricing.quantize(value, pricing.CENT)
    terms = {'pricing_unit': adopted.pricing_unit, 'pricing_quantity': str(quantity),
             'stock_unit': stock_unit, 'stock_quantity': str(stock_quantity), 'currency': currency,
             'exchange_rate': str(exchange)}
    return price, amount, terms


def terms_for(row):
    if row.source_parent_1_id is not None:
        context = document_context(row.source_parent_1)
        if context:
            effect = context.effects.get('purchase_origin', {})
            if effect.get('line_id') == row.pk:
                return effect.get('terms')


def is_priced_receipt_line(row):
    if row.SOURCE_TABLE not in {'GrayInDetail', 'SemiInDetail', 'ArticleInDetail', 'StuffInDetail', 'CookInDetail'}:
        return False
    if row.source_parent_1_id is not None:
        context = document_context(row.source_parent_1)
        if context:
            return any(effect.get('line_id') == row.pk and effect.get('terms') is not None
                       for key, effect in context.effects.items() if key in {'purchase_origin', 'purchase_return_origin'})
    return False


def check_line_change(row, data):
    fields = {'old_price', 'old_amount', 'old_total', 'old_qty', 'old_in_qty', 'old_weight_qty', 'old_length_qty',
              'old_pack_qty', 'old_pack_unit', 'old_gray_id', 'old_article_id', 'old_stuff_id', 'old_cook_id'}
    if any(getattr(row, key) != data[key] for key in fields.intersection(data)) and is_priced_receipt_line(row):
        raise ValidationError('采购收退货量价已按实际来源确认，请通过原收退货流程更正。')


def verify_finance(row, terms, movement):
    effect = document_context(row.source_parent_1).effects['purchase_origin']
    line = apps.get_model(effect['entity']).objects.get(pk=effect['source']['id'])
    adopted = pricing.state(line)
    amount = Decimal(terms['pricing_quantity']) * pricing.raw_price(adopted) * Decimal(terms['exchange_rate'])
    price = pricing.quantize(amount / Decimal(terms['stock_quantity']))
    amount = pricing.quantize(amount, pricing.CENT)
    if row.old_amount != amount or row.old_price != price or movement is None or movement.old_price != price:
        raise ValidationError('入库与采购约定的计价数量、折算汇率或库存价格不一致。')
    if movement.old_in_money is not None and movement.old_in_money != amount:
        raise ValidationError('入库金额与库存流水金额不一致。')


def return_amount(row, stock_quantity, measured=None):
    terms = terms_for(row)
    if terms is None:
        return None
    if stock_quantity is None or stock_quantity <= 0:
        raise ValidationError('请填写本次实退库存数量。')
    unit = terms['pricing_unit']
    stock_unit = terms['stock_unit']
    ratio = pricing.factor(unit, stock_unit)
    quantity = stock_quantity * ratio if ratio is not None else measured
    if quantity is None or quantity <= 0:
        raise ValidationError('请填写本批实退的原采购计价数量。')
    total_qty = Decimal(terms['pricing_quantity'])
    total_stock = Decimal(terms['stock_quantity'])
    previous = SourceDocumentContext.objects.filter(
        effects__purchase_return_origin__entity=row._meta.label,
        effects__purchase_return_origin__source__id=row.pk,
        effects__purchase_return_origin__terms__isnull=False,
    ).values_list('effects__purchase_return_origin__terms', flat=True)
    previous = list(previous)
    remaining = total_qty - sum(Decimal(value['pricing_quantity']) for value in previous)
    remaining_stock = total_stock - sum(Decimal(value['stock_quantity']) for value in previous)
    if quantity > remaining or stock_quantity > remaining_stock or (quantity == remaining) != (stock_quantity == remaining_stock):
        raise ValidationError('本次退货的计价数量或库存数量与原入库剩余量不符。')
    prior_amount = sum(Decimal(value['amount']) for value in previous)
    original_amount = row.old_total if row.SOURCE_TABLE == 'CookInDetail' else row.old_amount
    cumulative = pricing.quantize(original_amount * (total_qty - remaining + quantity) / total_qty, pricing.CENT)
    amount = cumulative - prior_amount
    return amount, {'pricing_quantity': str(quantity), 'stock_quantity': str(stock_quantity), 'amount': str(amount)}
