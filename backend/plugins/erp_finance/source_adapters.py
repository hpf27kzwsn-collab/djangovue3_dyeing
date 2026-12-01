from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Q, Subquery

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


COST_SOURCES = {'stuff-cost': '140302', 'dye-cost': '140302', 'article-cost': '140303'}
ISSUE_RETURNS = {'stuff-return': 'stuff-cost', 'article-return': 'article-cost'}
SOURCES = {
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
                       'erp_warehouse.SourceDyeStuffStockBook', (11,)),
    'article-in': Source('erp_warehouse.SourceDyeArticleIn', 'old_supplier_id',
                         'erp_warehouse.SourceDyeArticleInDetail', 'old_in_qty',
                         'erp_warehouse.SourceDyeArticleStockBook', (11,)),
    'fabric-in': Source('erp_warehouse.SourceDyeGrayIn', 'old_supplier_id',
                        'erp_warehouse.SourceDyeGrayInDetail', 'old_weight_qty',
                        'erp_warehouse.SourceDyeGrayStockBook', (18,)),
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
        rows = rows.filter(Exists(stock))
        if 'RightStatus' in model.SOURCE_FIELDS:
            saving = [name for name, rule in ENTRY_RULES.get(spec.head, {}).items() if rule['save_updates_stock'] is True]
            rows = rows.filter(Q(old_right_status=10) | Exists(context.filter(
                object_id=OuterRef('pk'), entry_name__in=saving,
            )))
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
            rows = rows.filter(old_sheet_kind=18).filter(Q(old_customer_id__isnull=True) | Q(old_customer_id=''))
    elif code in ('outwork', 'semi-outwork'):
        rows = rows.filter(Exists(context.filter(object_id=OuterRef('pk'), effects__outwork_closure__state='closed')))
    elif 'RightStatus' in model.SOURCE_FIELDS:
        rows = rows.filter(old_right_status=10)
    return rows


def source_rows(code, request):
    spec = SOURCES[code]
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
        rows = rows.filter(Exists(purchase) | Exists(general_purchase)).exclude(old_purchase_orders='')
    if code == 'delivery':
        rows = rows.filter(Q(old_weight_qty__gt=0) | Q(old_length_qty__gt=0) | Q(old_rolls__gt=0))
    else:
        operator = '__lt' if code in ISSUE_RETURNS else '__gt'
        rows = rows.filter(**{spec.quantity + operator: 0})
    if code in ISSUE_RETURNS:
        movement = source_queryset(apps.get_model(spec.stock), None).filter(
            old_sheet_series=OuterRef('old_sheet_series'), old_detail_no=OuterRef('old_detail_no'),
            old_book_kind__in=spec.kinds, old_out_qty__lt=0,
        )
        rows = rows.filter(Exists(movement)).exclude(old_detail_no='')
    if code in ('stuff-cost', 'article-cost', 'stuff-return', 'article-return', 'delivery'):
        project_field = ('old_project_no' if code in ('article-cost', 'article-return') else
                         'old_job_sheet_no' if code == 'delivery' else 'source_parent_1__old_job_sheet_no')
        rows = rows.annotate(fin_project=F(project_field))
    return rows.annotate(
        fin_partner=F('source_parent_1__' + spec.partner),
        fin_number=F('source_parent_1__old_sheet_no'), fin_day=F('source_parent_1__old_sheet_date'),
    )


def pending_rows(book, code, request):
    spec = SOURCES[code]
    current = VoucherGenerationLog.objects.filter(
        voucher__book=book, is_active=True, source_model=spec.head,
        **({'source_line_pk': OuterRef('pk')} if spec.detail else {'source_pk': OuterRef('pk')}),
    )
    return source_rows(code, request).exclude(Exists(current)).order_by('-fin_day', '-pk')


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


def get_fact(code, pk, request=None):
    spec = SOURCES[code]
    row = source_rows(code, request).filter(pk=pk).first()
    if row is None:
        raise ValidationError('源单已失效、不在数据权限范围内或尚未满足生效条件。')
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


# 发货采用唯一的出库明细身份；FAR、核销原表或订单金额可作人工确认依据。
# 它们不通过另一条收入/收款模板再次记账。
def check_source_change(item):
    label = item._meta.label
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
