from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import DateField, Exists, F, OuterRef, Q, Subquery
from django.db.models.fields.json import KT
from django.db.models.functions import Cast, Trim

from plugins.erp_base.source_context import SourceDocumentContext
from plugins.erp_base.source_entry_registry import ENTRY_RULES
from plugins.erp_base.source_execution_state import active
from plugins.erp_quality.quantity_api import scoped_sources

from .integration_models import VoucherGenerationLog


@dataclass(frozen=True)
class Source:
    head: str
    partner: str
    detail: str = ''
    quantity: str = ''
    stock: str = ''
    kinds: tuple = ()
    by_series: bool = False


COST_SOURCES = {'fabric-cost': '140301', 'stuff-cost': '140302', 'dye-cost': '140302', 'article-cost': '140303'}
ISSUE_RETURNS = {'fabric-return': 'fabric-cost', 'stuff-return': 'stuff-cost', 'article-return': 'article-cost'}
SOURCES = {
    'fabric-cost': Source('erp_warehouse.SourceDyeGrayOut', 'old_ware_house_id',
                          'erp_warehouse.SourceDyeGrayOutDetail', 'old_weight_qty',
                          'erp_warehouse.SourceDyeGrayStockBook', (21,)),
    'stuff-cost': Source('erp_warehouse.SourceDyeStuffOut', 'old_ware_house_id',
                        'erp_warehouse.SourceDyeStuffOutDetail', 'old_qty',
                        'erp_warehouse.SourceDyeStuffStockBook', (21,)),
    'dye-cost': Source('erp_warehouse.SourceDyeDyeStuffOut', 'old_ware_house_id',
                      'erp_warehouse.SourceDyeDyeStuffOutDetail', 'old_qty',
                      'erp_warehouse.SourceDyeStuffStockBook', (21,), True),
    'article-cost': Source('erp_warehouse.SourceDyeArticleOut', 'old_ware_house_id',
                          'erp_warehouse.SourceDyeArticleOutDetail', 'old_out_qty',
                          'erp_warehouse.SourceDyeArticleStockBook', (21,)),
    'delivery': Source('erp_warehouse.SourceDyeProdOut', 'old_customer_id',
                       'erp_warehouse.SourceDyeProdOutDetail', 'old_weight_qty',
                       'erp_warehouse.SourceDyeProdStockBook', (22,)),
    'stuff-in': Source('erp_warehouse.SourceDyeStuffIn', 'old_supplier_id',
                       'erp_warehouse.SourceDyeStuffInDetail', 'old_qty',
                       'erp_warehouse.SourceDyeStuffStockBook', (11, 13)),
    'article-in': Source('erp_warehouse.SourceDyeArticleIn', 'old_supplier_id',
                         'erp_warehouse.SourceDyeArticleInDetail', 'old_in_qty',
                         'erp_warehouse.SourceDyeArticleStockBook', (11,)),
    'fabric-in': Source('erp_warehouse.SourceDyeGrayIn', 'old_supplier_id',
                        'erp_warehouse.SourceDyeGrayInDetail', 'old_weight_qty',
                        'erp_warehouse.SourceDyeGrayStockBook', (18,)),
    'repair-service': Source('erp_purchase.SourceDyeArticlePurMain', 'old_supplier_id',
                             'erp_purchase.SourceDyeArticlePurDetail', 'old_qty', by_series=True),
    'outwork': Source('erp_production.SourceDyeOutWorkApply', 'old_fact_id'),
    'semi-outwork': Source('erp_production.SourceDyeSemiOutWorkApply', 'old_fact_id'),
    'allowance': Source('erp_base.SourceDyeLossBill', 'old_customer_id'),
    'claim': Source('erp_base.SourceDyeCompensatemain', 'old_customer_id'),
    'claim-payment': Source('erp_base.SourceDyeCompensatemain', 'old_customer_id'),
    'deduction': Source('erp_quality.SourceDyeQualityDeduction', 'old_customer_id'),
}
SOURCES.update({code: SOURCES[issue] for code, issue in ISSUE_RETURNS.items()})


def source_queryset(model, request):
    return active(scoped_sources(request, model) if request is not None else model.objects.all())


def eligible_heads(code, request):
    spec = SOURCES[code]
    model = apps.get_model(spec.head)
    rows = source_queryset(model, request).exclude(**{spec.partner: ''}).filter(**{spec.partner + '__isnull': False})
    context = SourceDocumentContext.objects.filter(entity=spec.head)
    if spec.stock:
        stock = source_queryset(apps.get_model(spec.stock), None).filter(
            old_sheet_series=OuterRef('old_sheet_series'), old_book_kind__in=spec.kinds,
        )
        if code in COST_SOURCES or code in ISSUE_RETURNS:
            rows = rows.filter(Exists(stock) | Q(source_batch__isnull=False, old_sheet_kind__in=spec.kinds))
        else:
            rows = rows.filter(Exists(stock))
        if code == 'stuff-in':
            from .book_scope import active_code
            from .models import ReceiptDecision
            decision = ReceiptDecision.objects.filter(book__code=active_code(), head=OuterRef('pk'))
            approved = decision.filter(nature='purchase', kind=OuterRef('old_sheet_kind'))
            recorded = VoucherGenerationLog.objects.filter(voucher__book__code=active_code(), source_model=spec.head,
                source_pk=OuterRef('pk'), is_active=True, rule__code='stuff-in')
            current = Q(old_sheet_kind=11, source_batch__isnull=True)
            rows = rows.filter((~Exists(decision) & (current | Exists(recorded))) | Exists(approved))
            rows = rows.filter(Exists(stock.filter(old_book_kind=OuterRef('old_sheet_kind'))))
        if code not in COST_SOURCES and code not in ISSUE_RETURNS and 'RightStatus' in model.SOURCE_FIELDS:
            saving = [name for name, rule in ENTRY_RULES.get(spec.head, {}).items() if rule['save_updates_stock'] is True]
            released = Q(old_right_status=10) | Exists(context.filter(
                object_id=OuterRef('pk'), entry_name__in=saving,
            ))
            if code == 'delivery':
                # 历史已出库的事实从上方库存流水确认，原审核值保留。
                released |= Q(source_batch__isnull=False, old_right_status=0)
            rows = rows.filter(released)
        if code == 'delivery':
            rows = rows.filter(old_sheet_kind=22).filter(Q(old_fact_id__isnull=True) | Q(old_fact_id=''))
            rows = rows.exclude(Exists(context.filter(object_id=OuterRef('pk'),
                                                       effects__product_dispatch_origin__purpose='factory_return')))
        elif code == 'dye-cost':
            # 多种原形保留在项目内。同一称料已形成有效 StuffOut 时统一从实际出库取数。
            preferred = eligible_heads('stuff-cost', None).filter(
                old_weight_sheet_no=OuterRef('old_weight_sheet_no'),
            ).exclude(old_weight_sheet_no='')
            rows = rows.exclude(Exists(preferred))
        elif code == 'fabric-in':
            rows = source_queryset(model, request).filter(Exists(stock), old_sheet_kind=18).exclude(
                old_supplier_id__in=['', ' '],
            ).filter(old_supplier_id__isnull=False).filter(
                Q(source_batch__isnull=False)
                | ((Q(old_right_status=10) | Exists(context.filter(object_id=OuterRef('pk'), entry_name__in=saving)))
                   & (Q(old_customer_id__isnull=True) | Q(old_customer_id=''))),
            )
    elif code in ('outwork', 'semi-outwork'):
        rows = rows.filter(Exists(context.filter(object_id=OuterRef('pk'), effects__outwork_closure__state='closed')))
    elif 'RightStatus' in model.SOURCE_FIELDS:
        rows = rows.filter(old_right_status=10)
    return rows


def source_rows(code, request, *, include_unclassified=False, original_repair_id=None):
    spec = SOURCES[code]
    if code == 'repair-service':
        orders = source_queryset(apps.get_model(spec.head), request).filter(old_right_status=10,
                                                                          old_sheet_series=OuterRef('old_sheet_series'))
        details = source_queryset(apps.get_model(spec.detail), request).exclude(old_detail_no='')
        article = source_queryset(apps.get_model('erp_base.SourceDyePArticle'), request).alias(
            item_code=Trim('old_article_id'), category=Trim('old_article_kind_id'),
        ).filter(item_code=Trim(OuterRef('old_article_id')))
        one_archive = ~Exists(article[1:2])
        missing_kind = Q(detail_kind='') | Q(detail_kind__isnull=True)
        classified = (Q(detail_kind='15') | (missing_kind & one_archive & Exists(article.filter(category='15'))))
        if include_unclassified:
            classified |= missing_kind & ~Exists(article.exclude(Q(category='') | Q(category__isnull=True)))
        if original_repair_id is not None:
            classified |= Q(pk=original_repair_id)
        acceptance = SourceDocumentContext.objects.filter(entity=spec.detail, object_id=OuterRef('pk'),
                                                          effects__has_key='repair_acceptance')
        details = details.alias(detail_kind=Trim('old_article_kind_id')).filter(classified | Exists(acceptance))
        physical = source_queryset(apps.get_model(SOURCES['article-in'].detail), None).filter(
            old_pur_detail_no=OuterRef('old_detail_no'),
        )
        return details.annotate(fin_head=Subquery(orders.values('pk')[:1]),
                                fin_number=Subquery(orders.values('old_sheet_no')[:1]),
                                fin_day=Subquery(orders.values('old_sheet_date')[:1]),
                                fin_partner=F('old_supplier_id'),
                                fin_acceptance=Subquery(acceptance.values('effects__repair_acceptance')[:1]),
                                fin_acceptance_day=Subquery(acceptance.annotate(
                                    accepted=Cast(KT('effects__repair_acceptance__date'), DateField()),
                                ).values('accepted')[:1])).filter(
            fin_head__isnull=False, old_supplier_id__isnull=False,
        ).exclude(old_supplier_id='').exclude(Exists(physical)).exclude(Exists(orders.values('pk')[1:2]))
    heads = eligible_heads(code, request)
    if not spec.detail:
        return heads.annotate(fin_partner=F(spec.partner), fin_number=F('old_sheet_no'), fin_day=F('old_sheet_date'))
    details = source_queryset(apps.get_model(spec.detail), request)
    if spec.by_series:
        related = heads.filter(old_sheet_series=OuterRef('old_sheet_series')).order_by('pk')
        return details.annotate(
            fin_head=Subquery(related.values('pk')[:1]), fin_partner=Subquery(related.values(spec.partner)[:1]),
            fin_number=Subquery(related.values('old_sheet_no')[:1]), fin_day=Subquery(related.values('old_sheet_date')[:1]),
            fin_project=Subquery(related.values('old_job_sheet_no')[:1]),
        ).filter(fin_head__isnull=False, **{spec.quantity + '__gt': 0})
    rows = details.filter(source_parent_1_id__in=heads.values('pk'))
    if code == 'fabric-in':
        ordered_fabric = source_queryset(apps.get_model('erp_purchase.SourceDyeFabricPurDetail'), None).filter(
            old_sheet_series=OuterRef('old_sheet_series'),
            old_detail_no=OuterRef(OuterRef('old_purchase_orders')),
        )
        purchase = source_queryset(apps.get_model('erp_purchase.SourceDyeFabricPurMain'), None).filter(
            old_right_status=10, old_supplier_id=OuterRef('source_parent_1__old_supplier_id'),
        ).filter(Q(old_sheet_no=OuterRef('old_purchase_orders')) | Q(old_sheet_series=OuterRef('old_purchase_orders'))
                 | Exists(ordered_fabric))
        general_purchase = source_queryset(apps.get_model('erp_purchase.SourceDyePurDetail'), None).filter(
            old_detail_no=OuterRef('old_purchase_orders'), source_parent_2__old_right_status=10,
            source_parent_2__old_supplier_id=OuterRef('source_parent_1__old_supplier_id'),
        )
        original_purchase = source_queryset(apps.get_model('erp_purchase.SourceDyePurDetail'), None).filter(
            old_detail_no=OuterRef('old_pur_detail_no'), old_gray_id=OuterRef('old_gray_id'),
            source_parent_2__old_supplier_id=OuterRef('source_parent_1__old_supplier_id'),
        ).exclude(old_detail_no='')
        imported_purchase = (
            Q(source_parent_1__source_batch__isnull=False, old_yarn_category='本厂采购') & Exists(original_purchase)
        )
        receipt_context = SourceDocumentContext.objects.filter(
            entity=spec.head, object_id=OuterRef('source_parent_1_id'),
            entry_name__in=[name for name, rule in ENTRY_RULES.get(spec.head, {}).items()
                            if rule['save_updates_stock'] is True],
        )
        current_purchase = (
            (Exists(purchase) | Exists(general_purchase))
            & (Q(source_parent_1__old_customer_id__isnull=True) | Q(source_parent_1__old_customer_id=''))
            & (Q(source_parent_1__old_right_status=10) | Exists(receipt_context))
        )
        rows = rows.filter(imported_purchase | current_purchase).exclude(old_yarn_category='客户来纱').annotate(
            fin_legacy_fabric=imported_purchase & ~current_purchase,
        )
    if code in ('fabric-cost', 'fabric-return'):
        rows = rows.filter(old_job_sheet_no__isnull=False, source_parent_1__old_sheet_kind=21).exclude(old_job_sheet_no='')
        rows = rows.annotate(fin_project=F('old_job_sheet_no'))
    if code == 'delivery':
        rows = rows.filter(Q(old_net_kg__gt=0) | Q(old_weight_qty__gt=0) | Q(old_length_qty__gt=0) | Q(old_rolls__gt=0))
        movement = source_queryset(apps.get_model(spec.stock), None).filter(
            old_sheet_series=OuterRef('old_sheet_series'), old_book_kind__in=spec.kinds,
            old_detail_no=OuterRef('old_detail_no'), old_prod_id=OuterRef('old_prod_id'),
        ).filter(Q(old_out_net_kg__gt=0) | Q(old_out_weight_qty__gt=0) |
                 Q(old_out_length_qty__gt=0) | Q(old_out_rolls__gt=0))
        history_without_approval = Q(source_parent_1__source_batch__isnull=False, source_parent_1__old_right_status=0)
        rows = rows.filter(~history_without_approval | (Exists(movement) & ~Q(old_detail_no__in=['', ' '])))
    else:
        operator = '__lt' if code in ISSUE_RETURNS else '__gt'
        if code == 'fabric-in':
            rows = rows.filter(Q(old_weight_qty__gt=0) | Q(old_length_qty__gt=0))
        else:
            rows = rows.filter(**{spec.quantity + operator: 0})
    if code in ('stuff-cost', 'article-cost', 'stuff-return', 'article-return', 'delivery'):
        project_field = ('old_project_no' if code in ('article-cost', 'article-return') else
                         'old_job_sheet_no' if code == 'delivery' else 'source_parent_1__old_job_sheet_no')
        rows = rows.annotate(fin_project=F(project_field))
    return rows.annotate(
        fin_partner=F('source_parent_1__' + spec.partner),
        fin_number=F('source_parent_1__old_sheet_no'), fin_day=F('source_parent_1__old_sheet_date'),
    )


def pending_rows(book, code, request, *, include_unclassified=False):
    spec = SOURCES[code]
    current = VoucherGenerationLog.objects.filter(
        voucher__book=book, is_active=True, source_model=spec.head,
        **({'source_line_pk': OuterRef('pk')} if spec.detail else {'source_pk': OuterRef('pk')}),
    )
    rows = source_rows(code, request, include_unclassified=include_unclassified).exclude(Exists(current))
    if code == 'delivery':
        dispatched = VoucherGenerationLog.objects.filter(
            voucher__book=book, is_active=True, rule__code='delivery-dispatch',
            source_model=spec.detail, source_pk=OuterRef('pk'))
        rows = rows.exclude(Exists(dispatched))
        from django.db.models.fields.json import KT
        from .models import StockSource
        from django.db.models.functions import Coalesce,Trim
        monthly_dispatch = StockSource.objects.filter(period__book=book,active=True,ledger='ProdStockBook').alias(
            category=Coalesce(KT('inputs__kind'),KT('facts__kind')),series=KT('facts__series'),
            detail=KT('facts__detail')).filter(category='dispatch',series=Trim(OuterRef('old_sheet_series')),
                detail=Trim(OuterRef('old_detail_no')))
        rows=rows.exclude(Exists(monthly_dispatch))
    if code in ('fabric-in', 'stuff-in', 'article-in'):
        new_receipt = SourceDocumentContext.objects.filter(entity=spec.head, object_id=OuterRef('source_parent_1_id'),
                                                          effects__purchase_origin__terms__isnull=False)
        rows = rows.exclude(Exists(new_receipt) & (Q(old_amount__lte=0) | Q(fin_partner__isnull=True) | Q(fin_partner='')))
    return rows.order_by('-fin_day', '-pk')


def period_sources(rows, code, start, end, *, candidates=False):
    if code == 'repair-service':
        if not candidates:
            return rows.filter(fin_acceptance_day__range=(start, end))
        return rows.filter(Q(fin_acceptance_day__range=(start, end)) | Q(fin_acceptance_day__isnull=True))
    return rows.filter(fin_day__date__range=(start, end))


def decimal_source(value):
    if value in (None, ''):
        return None
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError('来源金额或数量无法转换，请核实原单。') from exc
    if not result.is_finite():
        raise ValidationError('来源金额或数量无效。')
    return result


def get_fact(code, pk, request=None, *, book=None, original_repair=False, billing_basis=None):
    row = source_rows(code, request, include_unclassified=code == 'repair-service',
                      original_repair_id=pk if original_repair else None).filter(pk=pk).first()
    if row is None:
        raise ValidationError('源单已失效、不在数据权限范围内或尚未满足生效条件。')
    return source_fact(code, row, book=book, billing_basis=billing_basis)


def fabric_purchase_evidence(row):
    head = row.source_parent_1
    if not (row.old_yarn_category == '本厂采购' and row.old_pur_detail_no and
            row.old_purchase_orders in (None, '', row.old_pur_detail_no)):
        raise ValidationError('坯料原明细未明确本厂采购，或两处采购引用不同。')
    purchase_rows = list(source_queryset(apps.get_model('erp_purchase.SourceDyePurDetail'), None).filter(
        old_detail_no=row.old_pur_detail_no,
    ).select_related('source_parent_2')[:2])
    if len(purchase_rows) != 1 or not purchase_rows[0].source_parent_2_id:
        raise ValidationError('原采购明细及其表头无法唯一对应。')
    purchase = purchase_rows[0]
    order = purchase.source_parent_2
    if (purchase.old_gray_id != row.old_gray_id or order.old_supplier_id != head.old_supplier_id
            or not order.old_sheet_date or order.old_sheet_date.date() > head.old_sheet_date.date()):
        raise ValidationError('原采购的物料、供应商或日期与入库不符。')
    if not row.old_amount or row.old_amount <= 0:
        raise ValidationError('原入库明细缺少正数金额。')
    if not row.old_price or row.old_price != purchase.old_price:
        raise ValidationError('原入库与采购的单价缺失或不一致。')
    move_rows = list(source_queryset(apps.get_model('erp_warehouse.SourceDyeGrayStockBook'), None).filter(
        old_sheet_series=head.old_sheet_series, old_detail_no=row.old_rece_sheet_no, old_book_kind=18,
    )[:2])
    if len(move_rows) != 1:
        raise ValidationError('坯料采购入库库存流水无法唯一对应。')
    move = move_rows[0]
    if (move.old_gray_id != row.old_gray_id or move.old_supplier_id != head.old_supplier_id
            or move.old_customer_id != head.old_customer_id or move.old_in_weight_qty != row.old_weight_qty
            or move.old_ware_house_id != head.old_ware_house_id or move.old_price != row.old_price
            or (move.old_in_money is not None and move.old_in_money != row.old_amount)):
        raise ValidationError('坯料原明细与库存流水的货权、仓库或量价不符。')
    return {'purchase_detail': purchase.old_detail_no, 'purchase_number': order.old_sheet_no,
            'supplier': order.old_supplier_id, 'customer': move.old_customer_id, 'ownership': row.old_yarn_category,
            'price': str(purchase.old_price), 'quantity': str(purchase.old_qty), 'amount': str(purchase.old_amount),
            'move': move.old_book_no, 'move_id': move.pk}


def source_fact(code, row, *, book=None, billing_basis=None):
    spec = SOURCES[code]
    source_pk = row.fin_head if spec.by_series else row.source_parent_1_id if spec.detail else row.pk
    source_number = row.fin_number or str(source_pk)
    amount = decimal_source(getattr(row, 'old_amount', None))
    quantity = decimal_source(getattr(row, spec.quantity, None)) if spec.quantity else None
    used = {
        'partner': row.fin_partner, 'number': source_number, 'date': str(row.fin_day or ''),
        'amount': str(amount) if amount is not None else '', 'quantity': str(quantity) if quantity is not None else '',
    }
    material = next((getattr(row, field) for field in ('old_stuff_id', 'old_article_id', 'old_gray_id', 'old_prod_id')
                     if getattr(row, field, None)), '')
    used['material_code'] = str(material).strip()
    if code == 'repair-service' and row.fin_acceptance:
        used['repair_acceptance'] = row.fin_acceptance
    if code == 'fabric-in' and row.fin_legacy_fabric:
        used['fabric_purchase'] = fabric_purchase_evidence(row)
    if code in ('delivery', 'outwork', 'semi-outwork'):
        from .automatic_facts import closure_settlement, delivery_settlement
        evidence = delivery_settlement(row.source_parent_1, row, book) if code == 'delivery' else closure_settlement(row)
        if code=='delivery':
            from plugins.erp_base.source_order_pricing import delivery_order,billing_quantity
            _,terms=delivery_order(row)
            if evidence and evidence.get('quantity') is not None:
                terms=evidence
            elif terms.get('status')=='priced':
                if terms.get('price_unit') in (1,2) and not terms.get('billing_basis') and billing_basis:
                    terms={**terms, 'billing_basis':billing_basis}
                quantity=billing_quantity(row,terms)
                used['quantity']=str(quantity) if quantity is not None else ''
            if terms.get('price_unit') in (1,2,3,4):
                used['invoice_unit']={1:'kg',2:'吨',3:'米',4:'条'}[terms['price_unit']]
                used['billing_basis']=terms.get('billing_basis')
        if evidence:
            used['settlement'] = evidence
            if code == 'delivery' and 'quantity' in evidence:
                quantity = decimal_source(evidence['quantity'])
                used['quantity'] = str(quantity)
                used['invoice_unit'] = {1: 'kg', 2: '吨', 3: '米', 4: '条'}[evidence['price_unit']]
    if code in ('fabric-in', 'stuff-in', 'article-in'):
        from plugins.erp_purchase.receipt_pricing import terms_for, verify_finance
        terms = terms_for(row)
        used['invoice_unit'] = '件' if code == 'article-in' else 'kg'
        if code == 'fabric-in':
            used['receipt_input'] = {'unit': row.source_parent_1.old_stock_unit,
                                     'length': str(row.old_length_qty) if row.old_length_qty is not None else None}
        elif code == 'stuff-in':
            used['receipt_input'] = {'unit': getattr(row, 'old_unit', None)}
        else:
            if row.old_pur_detail_no:
                purchased = source_queryset(apps.get_model(SOURCES['repair-service'].detail), None).filter(
                    old_detail_no=row.old_pur_detail_no,
                )
                if VoucherGenerationLog.objects.filter(rule__code='repair-service', is_active=True,
                        source_line_pk__in=purchased.values('pk')).exists():
                    raise ValidationError('原采购明细已验收为外修服务，请核实该实物入库引用。')
            used['receipt_input'] = {'pack_unit': row.old_pack_unit,
                                     'pack_quantity': str(row.old_pack_qty) if row.old_pack_qty is not None else None}
        if terms is not None:
            used['invoice_unit'] = terms['stock_unit']
            used['purchase_receipt_terms'] = terms
        key = row.old_rece_sheet_no if code == 'fabric-in' else row.old_detail_no
        used['receipt_input']['moves'] = []
        if key:
            stock = source_queryset(apps.get_model(spec.stock), None).filter(
                old_sheet_series=row.old_sheet_series, old_detail_no=key, old_book_kind__in=([row.source_parent_1.old_sheet_kind] if code == 'stuff-in' else spec.kinds),
            )
            fields = ('old_in_weight_qty', 'old_in_length_qty') if code == 'fabric-in' else ('old_in_qty',)
            used['receipt_input']['moves'] = [[pk, *[str(value) if value is not None else None for value in quantities]]
                                               for pk, *quantities in stock.order_by('pk').values_list('pk', *fields)[:2]]
            if terms is not None:
                verify_finance(row, terms, stock.first() if len(used['receipt_input']['moves']) == 1 else None)
    if hasattr(row, 'fin_project'):
        used['project_code'] = (row.fin_project or '').strip()
    for field in ('old_price', 'old_net_kg', 'old_netkg', 'old_length_qty', 'old_rolls', 'old_purchase_orders',
                  'old_loss_money', 'old_deduction_money'):
        if hasattr(row, field):
            used[field] = str(getattr(row, field))
    return {
        'source_model': spec.head, 'source_pk': source_pk, 'source_line_pk': row.pk if spec.detail else None,
        'source_number': source_number, 'partner': row.fin_partner, 'source_values': used,
        'amount': amount, 'quantity': quantity, 'date': row.fin_day,
    }


def issue_stock(code, rows, *, reprice=False):
    spec = SOURCES[code]
    buckets = defaultdict(list)
    fabric = code in ('fabric-cost', 'fabric-return')
    detail_key = 'old_assigned_no' if fabric else 'old_detail_no'
    quantity_key = 'old_out_weight_qty' if fabric else 'old_out_qty'
    moves = source_queryset(apps.get_model(spec.stock), None).filter(
        old_book_kind__in=spec.kinds, old_sheet_series__in={row.old_sheet_series for row in rows},
        old_detail_no__in={getattr(row, detail_key) for row in rows},
    )
    for move in moves:
        buckets[move.old_sheet_series, move.old_detail_no].append(move)
    material_field = 'old_article_id' if spec.stock.endswith('ArticleStockBook') else 'old_stuff_id'
    if fabric:
        material_field = 'old_gray_id'
    result = {}
    for row in rows:
        material = getattr(row, material_field)
        key = getattr(row, detail_key)
        matches = buckets[row.old_sheet_series, key] if key else []
        reason = ''
        move = matches[0] if len(matches) == 1 else None
        if not matches:
            reason = '缺对应的出库库存流水。'
        elif move is None:
            reason = '同一出库明细有多条库存流水，请核对实际来源。'
        elif (getattr(move, material_field) != material or move.old_ware_house_id != row.fin_partner
              or getattr(move, quantity_key) != getattr(row, spec.quantity)):
            reason = '库存流水与原明细的物料、仓库或数量不一致。'
        elif fabric and (move.old_job_sheet_no != row.fin_project or not reprice):
            reason = '坯布须核实工卡、货权和原始批次来源。'
        elif reprice:
            pass
        elif move.old_out_money is None or move.old_out_money == 0:
            reason = '库存流水没有可制证的出库金额，请核对原值。'
        elif (move.old_out_money < 0) != (code in ISSUE_RETURNS):
            reason = '出库金额方向与领用或退料不一致。'
        if move and not reason and not reprice:
            original_amount = row.old_total if material_field == 'old_article_id' else row.old_amount
            if original_amount is not None and original_amount != move.old_out_money:
                reason = '领用明细金额与库存流水金额不一致。'
        result[row.pk] = {
            'stock_book': move.old_book_no if move else None, 'stock_id': move.pk if move else None,
            'detail_no': key, 'job': row.fin_project or '', 'material': material,
            'quantity': str(getattr(move, quantity_key)) if move else None,
            'price': str(move.old_price) if move and move.old_price is not None else None,
            'amount': str(move.old_out_money) if move and move.old_out_money is not None else None,
            'reason': reason,
        }
        source_key = 'old_rece_sheet_no' if fabric else 'old_in_detail_no'
        receipt = (getattr(row, source_key, None) or '').strip()
        stock_receipt = ((getattr(move, source_key, None) if move else None) or '').strip()
        if receipt or stock_receipt:
            result[row.pk]['receipt_number'] = (receipt or stock_receipt) if (
                not receipt or not stock_receipt or receipt == stock_receipt
            ) else ''
    return result


def issue_fact(code, pk, request=None, *, reprice=False):
    row = source_rows(code, request).filter(pk=pk).first()
    if row is None:
        raise ValidationError('找不到已生效的领用或退料来源。')
    return issue_source_fact(code, row, issue_stock(code, [row], reprice=reprice)[pk])


def issue_source_fact(code, row, stock):
    if stock['reason']:
        raise ValidationError(stock['reason'])
    fact = source_fact(code, row)
    fact['source_values']['issue_stock'] = stock
    fact.update(amount=Decimal(stock['amount'] or '0'), quantity=Decimal(stock['quantity']))
    return fact


# 发货采用唯一的出库明细身份；FAR、核销原表或订单金额可作人工确认依据。
# 它们不通过另一条收入/收款模板再次记账。
def check_source_change(item):
    label = item._meta.label
    logs = VoucherGenerationLog.objects.filter(is_active=True)
    if logs.filter(source_model=label, source_pk=item.pk).exists():
        raise ValidationError('该单据已有有效的入库、交付或退回凭证，请先处理关联凭证。')
    if label == SOURCES['delivery'].head and logs.filter(
            source_model=SOURCES['delivery'].detail, source_pk__in=apps.get_model(SOURCES['delivery'].detail)
            .objects.filter(source_parent_1=item).values('pk')).exists():
        raise ValidationError('发货明细已结转成本，请先处理关联凭证。')
    issue_codes = [code for code in (*COST_SOURCES, *ISSUE_RETURNS) if SOURCES[code].stock == label]
    if issue_codes and VoucherGenerationLog.objects.filter(
        rule__code__in=issue_codes, source_values__issue_stock__stock_id=item.pk, is_active=True,
    ).exists():
        raise ValidationError('该库存流水已有有效财务凭证，请先按财务流程撤销生成或办理更正。')
    for spec in SOURCES.values():
        if label == spec.head:
            head = item.pk
        elif label == spec.detail:
            if spec.by_series:
                ids = apps.get_model(spec.head).objects.filter(
                    old_sheet_series=item.old_sheet_series,
                ).values('pk')
                if VoucherGenerationLog.objects.filter(source_model=spec.head, source_pk__in=ids, is_active=True).exists():
                    raise ValidationError('该源单已有有效财务凭证，请先按财务流程撤销生成或办理更正。')
                return
            head = item.source_parent_1_id
        else:
            continue
        if head and VoucherGenerationLog.objects.filter(source_model=spec.head, source_pk=head, is_active=True).exists():
            raise ValidationError('该源单已有有效财务凭证，请先按财务流程撤销生成或办理更正。')
        return
