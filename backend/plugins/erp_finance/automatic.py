import logging
from collections import Counter

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import generation, posting
from .models import AccountBook, AccountingPeriod, AuxItem, VoucherRule, VoucherWord
from .source_adapters import SOURCES, decimal_source, pending_rows, source_queryset
from .voucher_rules import STOCK_RECEIPTS


logger = logging.getLogger(__name__)
HEAD_RULES = {SOURCES[code].head: code for code in STOCK_RECEIPTS}
IMPORT_RULES = {
    label: code
    for code in STOCK_RECEIPTS
    for label in (SOURCES[code].head, SOURCES[code].detail, SOURCES[code].stock)
}
FABRIC_PURCHASES = {
    'erp_purchase.SourceDyeFabricPurMain': ('old_sheet_no', 'old_sheet_series'),
    'erp_purchase.SourceDyeFabricPurDetail': ('old_detail_no',),
    'erp_purchase.SourceDyePurDetail': ('old_detail_no',),
}
MATERIAL_FIELDS = {'stuff-in': 'old_stuff_id', 'fabric-in': 'old_gray_id', 'article-in': 'old_article_id'}


def source_input(book, code, line):
    amount = decimal_source(line.old_amount)
    if amount is None or generation.cents(amount) <= 0:
        raise ValidationError('原入库明细缺少正数不含税金额。')
    if code == 'stuff-in':
        units = set(apps.get_model('erp_base.SourceDyePStuff').objects.filter(
            old_stuff_id=line.old_stuff_id,
        ).values_list('old_stock_unit', flat=True))
        if not units or not units <= {'1', 'K', 'KG'}:
            raise ValidationError('染化料档案未明确库存单位为公斤。')
    elif code == 'fabric-in' and line.source_parent_1.old_stock_unit != 1:
        raise ValidationError('采购入库单未明确库存单位为公斤。')
    partner = AuxItem.objects.filter(category__book=book, category__code='supplier',
                                     enabled=True, code=line.fin_partner.strip()).first()
    if partner is None:
        raise ValidationError('缺少对应供应商核算项目。')
    material_code = (getattr(line, MATERIAL_FIELDS[code]) or '').strip()
    material = AuxItem.objects.filter(category__book=book, category__code='material',
                                      enabled=True, code=material_code).first()
    if not material_code or material is None:
        raise ValidationError('缺少对应存货核算项目。')
    return {'source_id': line.pk, 'partner_item': partner.pk, 'reference': line.fin_number or str(line.pk),
            'net': generation.cents(amount), 'tax': posting.ZERO, 'unit': 'kg', 'material_item': material.pk}


def historical_ready(code, head):
    spec = SOURCES[code]
    detail = apps.get_model(spec.detail)
    stock = apps.get_model(spec.stock)
    key = 'old_rece_sheet_no' if code == 'fabric-in' else 'old_detail_no'
    amount = 'old_in_weight_qty' if code == 'fabric-in' else 'old_in_qty'
    detail_keys = Counter(source_queryset(detail, None).filter(
        source_parent_1=head, **{spec.quantity + '__gt': 0},
    ).values_list(key, flat=True))
    stock_keys = Counter(source_queryset(stock, None).filter(
        old_sheet_series=head.old_sheet_series, source_batch_id__isnull=False,
        old_book_kind__in=spec.kinds, **{amount + '__gt': 0},
    ).values_list('old_detail_no', flat=True))
    return detail_keys == stock_keys and None not in detail_keys and '' not in detail_keys


def pending_reason(book, code, row):
    if code not in STOCK_RECEIPTS:
        return '请按原单确认入账金额、税额或对应核销及计价依据。'
    if not row.fin_day:
        return '来源缺少业务日期。'
    if row.source_parent_1.source_batch_id is not None and not historical_ready(code, row.source_parent_1):
        return '历史入库明细与库存流水尚未按明细号对应齐全。'
    try:
        source_input(book, code, row)
    except ValidationError as exc:
        return ' '.join(exc.messages)
    return '请检查凭证字、期间和制证规则，或手工选单生成。'


@transaction.atomic
def generate_for_head(book_id, code, head_id, actor):
    book = posting.lock_book(book_id)
    if not book.auto_voucher or not VoucherRule.objects.filter(book=book, code=code, enabled=True).exists():
        return
    word = VoucherWord.objects.filter(book=book, name='记').first()
    if word is None:
        return
    rows = list(pending_rows(book, code, None).filter(source_parent_1_id=head_id).select_related('source_parent_1'))
    if not rows or not rows[0].fin_day:
        return
    head = rows[0].source_parent_1
    historical = head.source_batch_id is not None
    if historical and not historical_ready(code, head):
        return
    day = timezone.localdate(rows[0].fin_day)
    # 整张单作为一次制证处理。缺一行的金额、单位或核算项目时仍可在待制证选择处理。
    items = [source_input(book, code, row) for row in rows]
    period, _ = AccountingPeriod.objects.get_or_create(book=book, year=day.year, month=day.month)
    reference = historical and book.opening_date is not None and day < book.opening_date
    generation.generate(book.pk, actor, {
        'rule': code, 'period': period.pk, 'voucher_word': word.pk, 'voucher_date': day,
        'group_by': 'per_doc', 'items': items,
    }, None, history_reference=reference)


def run(heads, actor):
    book_id = AccountBook.objects.filter(code='GENERAL', auto_voucher=True).values_list('pk', flat=True).first()
    if book_id is None:
        return
    for code, head_id in heads:
        try:
            generate_for_head(book_id, code, head_id, actor)
        except ValidationError as exc:
            logger.info('自动制证待处理 %s/%s：%s', code, head_id, ' '.join(exc.messages))


def after_business(items, actor):
    heads = {(HEAD_RULES[item._meta.label], item.pk) for item in items if item._meta.label in HEAD_RULES}
    if heads:
        transaction.on_commit(lambda: run(sorted(heads), actor), robust=True)


def after_import(model, batch, actor):
    label = model._meta.label
    if label not in IMPORT_RULES and label not in FABRIC_PURCHASES:
        return
    code = IMPORT_RULES.get(label, 'fabric-in')
    spec = SOURCES[code]
    scope = model.objects.filter(source_batch_id=batch.pk)
    if label == spec.head:
        heads = scope
    else:
        if label in FABRIC_PURCHASES:
            keys = Q()
            for field in FABRIC_PURCHASES[label]:
                keys |= Q(old_purchase_orders__in=scope.exclude(**{field: ''}).values(field))
            scope = apps.get_model(spec.detail).objects.filter(keys)
        heads = apps.get_model(spec.head).objects.filter(
            source_batch_id__isnull=False, old_sheet_series__in=scope.values('old_sheet_series'),
        )
    ids = list(heads.order_by('pk').values_list('pk', flat=True))
    transaction.on_commit(lambda: run(((code, pk) for pk in ids), actor), robust=True)
