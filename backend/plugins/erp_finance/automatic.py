import logging
from collections import Counter, defaultdict

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .book_scope import active_code
from .partners import resolve_partner
from . import configuration, generation, phase4, posting
from .automatic_facts import COMPLETION_STOCK, completion_fact, delivery_settlement, settlement_input
from .material_items import RULE_ARCHIVES, match_material
from .models import AccountBook, AccountingPeriod, AuxItem, VoucherGenerationLog, VoucherRule, VoucherWord
from .source_adapters import (COST_SOURCES, ISSUE_RETURNS, SOURCES, decimal_source, eligible_heads, issue_stock,
                              pending_rows, source_queryset)
from .voucher_rules import STOCK_RECEIPTS
from .inventory_mode import choose, modes, resolve_mode


logger = logging.getLogger(__name__)
AUTO_RULES = STOCK_RECEIPTS | COST_SOURCES.keys() | ISSUE_RETURNS.keys() | {'delivery', 'outwork', 'semi-outwork'}
HEAD_RULES = defaultdict(set)
IMPORT_RULES = defaultdict(set)
for code in AUTO_RULES:
    spec = SOURCES[code]
    HEAD_RULES[spec.head].add(code)
    for label in (spec.head, spec.detail, spec.stock):
        if label:
            IMPORT_RULES[label].add(code)
FABRIC_PURCHASES = {
    'erp_purchase.SourceDyeFabricPurMain': ('old_sheet_no', 'old_sheet_series'),
    'erp_purchase.SourceDyeFabricPurDetail': ('old_detail_no',),
    'erp_purchase.SourceDyePurDetail': ('old_detail_no',),
    'erp_purchase.SourceDyePurMain': ('old_sheet_series',),
}
COMPLETION_IMPORT = {
    'erp_warehouse.SourceDyeSemiInDetail': 'erp_warehouse.SourceDyeSemiIn',
    **{stock: label for label, (stock, _) in COMPLETION_STOCK.items()},
}
MATERIAL_FIELDS = {'stuff-in': 'old_stuff_id', 'fabric-in': 'old_gray_id', 'article-in': 'old_article_id'}


def auxiliary(book, category, code):
    if category in ('supplier', 'customer'):
        return resolve_partner(book, category, code)
    item = AuxItem.objects.filter(category__book=book, category__code=category, enabled=True,
                                  code=(code or '').strip()).first()
    if item is None:
        raise ValidationError(f'缺少可用的{category}核算项目：{code or "空值"}。')
    return item


def source_input(book, code, line):
    amount = decimal_source(line.old_amount)
    if amount is None or generation.cents(amount) <= 0:
        raise ValidationError('原入库明细缺少正数不含税金额。')
    partner = resolve_partner(book, 'supplier', line.fin_partner, day=timezone.localdate(line.fin_day))
    material_code = (getattr(line, MATERIAL_FIELDS[code]) or '').strip()
    material = match_material(book, RULE_ARCHIVES[code], material_code)
    from .stock_measure import receipt_measure
    from .source_adapters import source_fact

    day = timezone.localdate(line.fin_day)
    account = configuration.stock_account(book, configuration.effective(book, day), code, material)
    receipt_measure(code, source_fact(code, line), account.unit)
    return {'source_id': line.pk, 'partner_item': partner.pk, 'reference': line.fin_number or str(line.pk),
            'net': generation.cents(amount), 'tax': posting.ZERO, 'material_item': material.pk}


def historical_ready(code, head):
    spec = SOURCES[code]
    detail = apps.get_model(spec.detail)
    stock = apps.get_model(spec.stock)
    key = 'old_rece_sheet_no' if code == 'fabric-in' else 'old_detail_no'
    detail_quantity = Q(**{spec.quantity + '__gt': 0})
    stock_quantity = Q(old_in_qty__gt=0)
    if code == 'fabric-in':
        detail_quantity |= Q(old_length_qty__gt=0)
        stock_quantity = Q(old_in_weight_qty__gt=0) | Q(old_in_length_qty__gt=0)
    detail_keys = Counter(source_queryset(detail, None).filter(
        detail_quantity, source_parent_1=head,
    ).values_list(key, flat=True))
    stock_keys = Counter(source_queryset(stock, None).filter(
        stock_quantity, old_sheet_series=head.old_sheet_series, source_batch_id__isnull=False,
        old_book_kind__in=[head.old_sheet_kind] if code == 'stuff-in' else spec.kinds,
    ).values_list('old_detail_no', flat=True))
    return detail_keys == stock_keys and None not in detail_keys and '' not in detail_keys


def pending_reason(book, code, row):
    if code == 'delivery':
        try:
            value = delivery_settlement(row.source_parent_1, row, book)
        except ValidationError as exc:
            return ' '.join(exc.messages)
        if value is None:
            return '缺少已确认的交付计价、价税口径或对应的实际出库依据。'
        return '已确认交付价税，请核对客户核算项目和会计期间。'
    if code == 'repair-service':
        return ('已确认实际验收，待生成凭证。' if row.fin_acceptance
                else '按外修验收凭据确认实际金额、数量和受益对象。')
    if code in ISSUE_RETURNS:
        return '退料金额取原库存流水，请选定明确对应的原领用凭证。入库批次号不能用来认定原领用。'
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
def generate_for_head(book_id, code, head_id, actor, *, confirmed_id=None):
    book = posting.lock_book(book_id)
    if code in COMPLETION_STOCK or code in STOCK_RECEIPTS or code in COST_SOURCES or code in ISSUE_RETURNS:
        label = code if code in COMPLETION_STOCK else SOURCES[code].head
        day = apps.get_model(label).objects.filter(pk=head_id).values_list('old_sheet_date', flat=True).first()
        if resolve_mode(book, day):
            return
    rule_code = 'production-transfer' if code in COMPLETION_STOCK else code
    if not book.auto_voucher or not VoucherRule.objects.filter(book=book, code=rule_code, enabled=True).exists():
        return
    word = VoucherWord.objects.filter(book=book, name='记').first()
    if word is None:
        return
    if code in COMPLETION_STOCK:
        if VoucherGenerationLog.objects.filter(voucher__book=book, source_model=code, source_pk=head_id,
                                               is_active=True).exists():
            return
        head = source_queryset(apps.get_model(code), None).get(pk=head_id)
        fact = completion_fact(head)
        day = timezone.localdate(head.old_sheet_date)
        settings = configuration.effective(book, day.replace(day=1))
        credit = configuration.mechanism_account(book, settings, 'stuff-cost')
        debit = configuration.mechanism_account(book, settings, 'production-transfer')
        if not credit.code.startswith('5001') or not debit.code.startswith('1405'):
            raise ValidationError('完工入库须绑定生产成本与完工存货科目。')
        project = auxiliary(book, 'project', fact['source_values']['project'])
        period, _ = AccountingPeriod.objects.get_or_create(book=book, year=day.year, month=day.month)
        voucher = phase4.accounting_adjustment(book.pk, actor, {
            'kind': rule_code, 'period': period.pk, 'voucher_word': word.pk,
            'source_account': credit.pk, 'destination': debit.pk, 'project': project.pk,
            'reference': head.old_sheet_no, 'movement_date': day,
            'amount': sum(decimal_source(line['amount']) for line in fact['source_values']['completion']),
        }, None, source=fact)
        if head.SOURCE_TABLE == 'ProdIn' and head.old_sheet_no:
            detail = apps.get_model(SOURCES['delivery'].detail)
            affected = list(source_queryset(detail, None).filter(
                old_in_sheet_no=head.old_sheet_no, old_yarn_category='本厂采购',
            ).values_list('pk', flat=True))
            if affected:
                transaction.on_commit(lambda: run_movements([(detail._meta.label, pk) for pk in affected], actor),
                                      robust=True)
        return voucher
    spec = SOURCES[code]
    field = 'fin_head' if spec.by_series else 'source_parent_1_id' if spec.detail else 'pk'
    pending = pending_rows(book, code, None).filter(**{field: head_id})
    if confirmed_id is not None:
        pending = pending.filter(pk=confirmed_id)
    rows = list(pending)
    if not rows or not rows[0].fin_day:
        return
    head = apps.get_model(spec.head).objects.get(pk=head_id)
    day = timezone.localdate(rows[0].fin_day)
    if confirmed_id is None and code in ('delivery', 'outwork', 'semi-outwork') and resolve_mode(book, day):
        return
    if code in COST_SOURCES:
        from .valuation import policy_for
        stock = issue_stock(code, rows, reprice=True)
        grouped = defaultdict(list)
        for row in rows:
            values = stock[row.pk]
            if values['reason']:
                logger.info('领用待制证 %s/%s：%s', code, row.pk, values['reason'])
            else:
                grouped[values['material']].append({'kind': code, 'id': row.pk})
        for material_code, sources in grouped.items():
            try:
                with transaction.atomic():
                    material = match_material(book, RULE_ARCHIVES[code], material_code)
                    policy = policy_for(material, day)
                    if policy and policy.method == 'monthly':
                        continue
                    account = configuration.stock_account(book, configuration.effective(book, day.replace(day=1)),
                                                          code, material)
                    period, _ = AccountingPeriod.objects.get_or_create(book=book, year=day.year, month=day.month)
                    phase4.issue_cost(book.pk, actor, {
                        'period': period.pk, 'voucher_word': word.pk, 'sources': sources,
                        'material_item': material.pk, 'unit': account.unit,
                    }, None)
            except ValidationError as exc:
                logger.info('领用待制证 %s/%s/%s：%s', code, head_id, material_code, ' '.join(exc.messages))
        return
    if code in ISSUE_RETURNS:
        raise ValidationError('请依据原退料单明确选择对应的原领用凭证。')
    historical = head.source_batch_id is not None
    if code in STOCK_RECEIPTS and historical and not historical_ready(code, head):
        return
    if code == 'fabric-in' and historical and any(row.old_pur_detail_no for row in rows):
        expected = source_queryset(apps.get_model(spec.detail), None).filter(
            Q(old_weight_qty__gt=0) | Q(old_length_qty__gt=0), source_parent_1=head,
        )
        done = VoucherGenerationLog.objects.filter(voucher__book=book, source_model=spec.head, source_pk=head.pk,
                                                   is_active=True).values('source_line_pk')
        if expected.exclude(pk__in=done).count() != len(rows):
            raise ValidationError('同单有其他正数明细缺原采购来源，待全单核实后制证。')
    # 整张单作为一次制证处理。缺一行的金额、单位或核算项目时仍可在待制证选择处理。
    if code in STOCK_RECEIPTS:
        items = [source_input(book, code, row) for row in rows]
        by_date = {day: items}
    else:
        by_date = settlement_input(book, code, head, rows)
    vouchers = []
    for date, items in by_date.items():
        period, _ = AccountingPeriod.objects.get_or_create(book=book, year=date.year, month=date.month)
        reference = historical and book.opening_date is not None and date < book.opening_date
        vouchers.extend(generation.generate(book.pk, actor, {
            'rule': code, 'period': period.pk, 'voucher_word': word.pk, 'voucher_date': date,
            'group_by': 'per_doc', 'items': items,
        }, None, history_reference=reference))
    return vouchers


def confirmed_draft(head, actor, *, line=None):
    """仅在有财务权限的明确结算操作中调用。失败时保留结算，供财务补制。"""
    book_id = AccountBook.objects.filter(code=active_code(), auto_voucher=True).values_list('pk', flat=True).first()
    if not book_id:
        return '结算已确认，待财务制证。'
    code = 'delivery' if line else next(code for code in ('outwork', 'semi-outwork')
                                        if SOURCES[code].head == head._meta.label)
    try:
        drafts = generate_for_head(book_id, code, head.pk, actor, confirmed_id=(line or head).pk)
    except ValidationError as exc:
        return '结算已确认，待制证：' + ' '.join(exc.messages)
    if not drafts:
        return '结算已确认，未生成草稿，请核对来源、凭证字和启用规则。'
    return '结算已确认，已生成凭证草稿。'


def run(heads, actor):
    book_id = AccountBook.objects.filter(code=active_code(), auto_voucher=True).values_list('pk', flat=True).first()
    if book_id is None:
        return
    for code, head_id in heads:
        try:
            generate_for_head(book_id, code, head_id, actor)
        except ValidationError as exc:
            logger.info('自动制证待处理 %s/%s：%s', code, head_id, ' '.join(exc.messages))


def after_business(items, actor):
    heads = set()
    movements = set()
    policies = None
    for item in items:
        label = item._meta.label
        if label not in HEAD_RULES and label not in COMPLETION_STOCK and item.SOURCE_TABLE not in (
                'GrayIn', 'ArticleIn', 'StuffIn', 'ProdIn'):
            continue
        if policies is None:
            policies = modes()
        monthly = choose(policies, getattr(item, 'old_sheet_date', None))
        if monthly:
            continue
        heads.update((code, item.pk) for code in HEAD_RULES.get(label, ()))
        if label in COMPLETION_STOCK:
            heads.add((label, item.pk))
        if item.SOURCE_TABLE in ('GrayIn', 'ArticleIn', 'StuffIn', 'ProdIn') and (
            item.old_sheet_kind == 16 or item.SOURCE_TABLE == 'ProdIn'
        ):
            from plugins.erp_base.source_context import document_context

            context = document_context(item)
            if context and (
                'purchase_return_origin' in context.effects
                or context.effects.get('product_dispatch_origin', {}).get('purpose') == 'delivery_return'
            ):
                movements.add((label, item.pk))
                heads.discard((label, item.pk))
        if label == SOURCES['delivery'].head:
            detail = apps.get_model(SOURCES['delivery'].detail)
            movements.update((SOURCES['delivery'].detail, pk) for pk in detail.objects.filter(
                source_parent_1_id=item.pk, old_yarn_category='本厂采购',
            ).values_list('pk', flat=True))
    if heads:
        transaction.on_commit(lambda: run(sorted(heads), actor), robust=True)
    if movements:
        transaction.on_commit(lambda: run_movements(sorted(movements), actor), robust=True)


def run_movements(rows, actor):
    from .trade_movements import generate_for_movement

    book_id = AccountBook.objects.filter(code=active_code(), auto_voucher=True).values_list('pk', flat=True).first()
    if book_id is None:
        return
    for model, pk in rows:
        row = apps.get_model(model).objects.get(pk=pk)
        for cost_return in (False, True) if row.SOURCE_TABLE == 'ProdIn' else (False,):
            try:
                generate_for_movement(book_id, row, actor, cost_return=cost_return)
            except ValidationError as exc:
                logger.info('收发待制证 %s/%s：%s', model, pk, ' '.join(exc.messages))


def after_import(model, batch, actor):
    label = model._meta.label
    if label not in IMPORT_RULES and label not in FABRIC_PURCHASES and label not in (
        COMPLETION_STOCK.keys() | COMPLETION_IMPORT.keys()
    ):
        return
    scope = model.objects.filter(source_batch_id=batch.pk)
    policies = modes()
    sources = set()
    if label in COMPLETION_STOCK:
        sources.update((label, pk) for pk in scope.values_list('pk', flat=True))
    elif label in COMPLETION_IMPORT:
        head_label = COMPLETION_IMPORT[label]
        heads = apps.get_model(head_label).objects.filter(
            source_batch_id__isnull=False, old_sheet_series__in=scope.values('old_sheet_series'),
        )
        sources.update((head_label, pk) for pk in heads.values_list('pk', flat=True))
    for code in IMPORT_RULES.get(label, {'fabric-in'} if label in FABRIC_PURCHASES else ()):
        spec = SOURCES[code]
        if label == spec.head:
            heads = scope
        else:
            related = scope
            if label in FABRIC_PURCHASES:
                entries = scope
                fields = FABRIC_PURCHASES[label]
                if label.endswith('SourceDyePurMain'):
                    entries = apps.get_model('erp_purchase.SourceDyePurDetail').objects.filter(
                        old_sheet_series__in=scope.values('old_sheet_series'),
                    )
                    fields = ('old_detail_no',)
                keys = Q()
                for field in fields:
                    values = entries.exclude(**{field: ''}).values(field)
                    keys |= Q(old_purchase_orders__in=values) | Q(old_pur_detail_no__in=values)
                related = apps.get_model(spec.detail).objects.filter(keys)
            heads = apps.get_model(spec.head).objects.filter(
                source_batch_id__isnull=False, old_sheet_series__in=related.values('old_sheet_series'),
            )
        heads = eligible_heads(code, None).filter(pk__in=heads.values('pk'))
        sources.update((code, pk) for pk in heads.values_list('pk', flat=True))
    if policies:
        filtered = set()
        for code in {code for code, pk in sources}:
            ids = [pk for name, pk in sources if name == code]
            label = code if code in COMPLETION_STOCK else SOURCES[code].head
            dates = apps.get_model(label).objects.filter(pk__in=ids).values_list('pk', 'old_sheet_date')
            ids = [pk for pk, day in dates if not choose(policies, day)]
            filtered.update((code, pk) for pk in ids)
        sources = filtered
    if sources:
        transaction.on_commit(lambda: run(sorted(sources), actor), robust=True)
    shipping = SOURCES['delivery']
    if label in {shipping.head, shipping.detail, shipping.stock}:
        details = scope if label == shipping.detail else apps.get_model(shipping.detail).objects.filter(
            old_sheet_series__in=scope.values('old_sheet_series'),
        )
        ids = [pk for pk, day in details.filter(old_yarn_category='本厂采购').values_list(
            'pk', 'source_parent_1__old_sheet_date') if not choose(policies, day)]
        if ids:
            transaction.on_commit(lambda: run_movements([(shipping.detail, pk) for pk in ids], actor), robust=True)
