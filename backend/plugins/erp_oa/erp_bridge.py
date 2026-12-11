from types import SimpleNamespace

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied

from core.permissions import ApiPermission, scoped_queryset
from plugins.erp_base import source_services
from plugins.erp_purchase import pricing

from . import engine, forms
from .models import OaInstance, OaTemplate

DOCUMENTS = {
    'erp_purchase.SourceDyePurMain': '采购订单',
    'erp_purchase.SourceDyeStuffPurMain': '染化料采购单',
    'erp_purchase.SourceDyeArticlePurMain': '机物料采购单',
    'erp_purchase.SourceDyeFabricPurMain': '坯布采购单',
    'erp_purchase.SourceDyePurApplyMain': '采购申购单',
    'erp_production.SourceDyeStuffDeptApply': '染化料部门采购',
    'erp_warehouse.SourceDyeArticleDeptApply': '机物料部门采购',
    'erp_production.SourceDyeOutWorkApply': '发外加工申请',
    'erp_production.SourceDyeSemiOutWorkApply': '发外加工申请（半成品）',
    'erp_sales.SourceDyeFixedPrice': '染整报价',
}
CONDITIONS = {
    'amount': ('SumAmount', 'Amount'),
    'supplier': ('SupplierID', 'FactID'),
    'customer': ('CustomerID',),
    'quantity': ('WeightQty', 'Qty', 'AmountQty'),
    'unit_price': ('Price',),
}
FIELD_NAMES = {'amount': '金额', 'supplier': '供应商或加工厂', 'customer': '客户', 'quantity': '数量', 'unit_price': '单价'}
ENTITY_LABELS = {label.lower().replace('.', '_'): label for label in DOCUMENTS}
DETAIL_FIELDS = {
    'DetailNo':'明细号', 'ArticleID':'机物料', 'StuffID':'染化料', 'GrayID':'坯布规格', 'ProdID':'成品规格',
    'ColorNum':'色号', 'Qty':'数量', 'WeightQty':'重量', 'Price':'单价', 'Amount':'金额', 'Remarks':'备注',
}


def document_label(entity):
    return ENTITY_LABELS.get(entity, entity)


def document_model(entity):
    if entity not in DOCUMENTS:
        raise ValidationError('该单据类型未列入 OA 绑定范围。')
    return apps.get_model(entity)


def binding(entity):
    if entity in DOCUMENTS:
        return OaTemplate.objects.select_related('current_version').filter(
            kind=OaTemplate.Kind.ERP, biz_entity=entity, enabled=True,
        ).first()
    return None


def instances(item):
    return OaInstance.objects.filter(biz_entity=item._meta.label, biz_object_id=item.pk)


def with_status(query):
    label = query.model._meta.label
    if label in DOCUMENTS:
        query = query.annotate(oa_running=Exists(OaInstance.objects.filter(
            biz_entity=label, biz_object_id=OuterRef('pk'), status='running',
        )))
    return query


def require_editable(item):
    if item.pk and item._meta.label in DOCUMENTS and instances(item).filter(status='running').exists():
        raise ValidationError({'review': '单据审批中，请先撤回或退回发起人。'})


def protect_review_field(item, previous):
    if item._meta.label not in DOCUMENTS:
        return
    field = item.SOURCE_FIELDS['RightStatus']
    value = getattr(item, field)
    expected = getattr(previous, field) if previous is not None else 0
    if (value != expected and (previous is not None or value is not None)) and binding(item._meta.label):
        raise ValidationError({field: '已启用 OA 的单据由审批、反审核动作维护审核状态。'})


def validate_approval(item, oa_instance_id):
    if item._meta.label not in DOCUMENTS:
        return
    current = instances(item).filter(status='running')
    if oa_instance_id is not None:
        if current.filter(pk=oa_instance_id).exists():
            return
        raise ValidationError({'review': '当前 OA 审批与单据不匹配。'})
    if binding(item._meta.label) or current.exists():
        raise ValidationError({'review': '该单据已启用 OA，请提交审批。'})


def record_reopen(item, actor, reason):
    if item._meta.label in DOCUMENTS:
        approved = instances(item).filter(status='approved').order_by('-finished_at', '-id').first()
        if approved and not approved.actions.filter(action='biz_reopened').exists():
            engine.log(approved, 'biz_reopened', actor, comment=reason)


def require_released(item):
    if item._meta.label in DOCUMENTS and binding(item._meta.label) and source_services.stage(item) != 'approved':
        raise ValidationError({'review': '请先完成 OA 审批，再办理发外结案。'})


def scoped(model, user, method, pk):
    slug = model._meta.label_lower.replace('.', '_')
    request = SimpleNamespace(user=user, method=method, path=f'/api/system/{slug}/{pk}/')
    query = model.objects.all()
    return scoped_queryset(query, request) if ApiPermission().has_permission(request, None) else query.none()


def value(item, aliases):
    for alias in aliases:
        field = item.SOURCE_FIELDS.get(alias)
        if field and (result := getattr(item, field)) is not None:
            return str(result)
    return None


def condition_fields(entity):
    model = document_model(entity)
    from plugins.erp_base.business_policies import document_children
    models = [model, *document_children(model)]
    return [key for key, aliases in CONDITIONS.items()
            if any(alias in item.SOURCE_FIELDS for item in models for alias in aliases)]


def document_values(item):
    children = list(source_services.child_rows(item))
    result = {}
    for key, aliases in CONDITIONS.items():
        current = value(item, aliases)
        if current is None and key in ('amount', 'quantity', 'unit_price'):
            values = [value(row, aliases) for row in children]
            totals = [forms.decimal_value(val) for val in values if val is not None]
            if totals:
                current = str(min(totals) if key == 'unit_price' else sum(totals))
        if current is not None:
            result[key] = current
    return result


def facts(item):
    row = document_model(item.biz_entity).objects.filter(pk=item.biz_object_id).first()
    if row is None:
        return None
    fields = {FIELD_NAMES[key]: value for key, value in document_values(row).items()}
    for key, label in [('SheetDate','单据日期'),('Remarks','单据备注')]:
        if (text := value(row, (key,))) is not None:
            fields[label] = text
    details = [
        {label: val for key, label in DETAIL_FIELDS.items() if (val := value(child,(key,))) is not None}
        for child in source_services.child_rows(row)
    ]
    return {'label': DOCUMENTS[item.biz_entity], 'number': item.biz_number, 'fields': fields,
            'review_state': source_services.stage(row), 'details': [entry for entry in details if entry]}


def lock_business(instance):
    if instance.biz_entity:
        model = document_model(instance.biz_entity)
        source_services.lock_document_for_write(model, include_model=True)
        item = get_object_or_404(model, pk=instance.biz_object_id)
        return source_services.lock_chain(item)[-1]
    return None


@transaction.atomic
def submit(entity, item_id, actor, picks):
    entity = document_label(entity)
    model = document_model(entity)
    source_services.lock_document_for_write(model, include_model=True)
    before = get_object_or_404(scoped(model, actor, 'PATCH', item_id), pk=item_id)
    item = source_services.lock_chain(before)[-1]
    template = binding(entity)
    if not template or not engine.can_start(template, actor):
        raise PermissionDenied('没有发起该单据审批的权限。')
    source_services.require_origin_edit(item)
    if value(item, ('SheetStatus',)) == '9' or source_services.stage(item) == 'approved':
        raise ValidationError('该单据已审核或已作废。')
    require_editable(item)
    source_services.validate_document(item)
    if item.SOURCE_TABLE in pricing.HEADS:
        pricing.require_priced(item)
    old = instances(item).select_for_update().order_by('-pk').first()
    if old is not None and old.status == 'returned' and old.initiator_id == actor.pk and old.template_id == template.pk:
        instance = old
    else:
        number = value(item, ('SheetNo', 'SheetSeries')) or str(item.pk)
        instance = OaInstance.objects.create(
            template=template, version=template.current_version, title=f'{DOCUMENTS[entity]} {number}',
            initiator=actor, initiator_dept=actor.dept, creator=actor, dept_belong=actor.dept,
            biz_entity=entity, biz_object_id=item.pk, biz_number=number,
        )
    choices = engine.normalize_picks(instance.version, picks)
    instance.form_data = {'_picks': choices} if choices else {}
    values = {**forms.condition_values([], {}, actor), **document_values(item)}
    instance.amount = values.get('amount')
    engine.start(instance, actor, values)
    return instance


def finalize(instance, actor):
    item = lock_business(instance)
    source_services.approve(item, actor, oa_instance_id=instance.pk)
