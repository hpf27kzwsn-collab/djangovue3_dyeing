from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import AuxCategory, AuxItem, PartnerBinding


def resolve_partner(book, family, code, *, day=None, original=None):
    code = (code or '').strip()
    day = day or timezone.localdate()
    items = AuxItem.objects.filter(category__book=book, category__code=family)
    links = PartnerBinding.objects.filter(item__in=items, source_code=code)
    if original:
        items = items.filter(pk=original)
        if links.filter(item_id=original).exists():
            return items.get()
    else:
        items = items.filter(enabled=True)
    effective = links.filter(effective_date__lte=day).filter(Q(end_date=None) | Q(end_date__gt=day))
    if effective.exists():
        items = items.filter(pk__in=effective.exclude(master__old_is_stop=True).values('item_id'))
    elif links.exists():
        raise ValidationError('该往来编码在业务日期没有生效的关联。')
    else:
        items = items.filter(code=code, source_archive='')
    candidates = list(items[:2])
    if not code or len(candidates) != 1:
        raise ValidationError(f'缺少唯一可用的客户或供应商核算项目：{code or "空值"}。')
    return candidates[0]


@transaction.atomic
def bind_partner(book, actor, master_id, role, start, evidence, *, alias='', item_id=None):
    from .posting import lock_book

    book = lock_book(book.pk)
    if role not in ('supplier', 'customer') or not evidence.strip():
        raise ValidationError('请确认客商角色及关联依据。')
    masters = apps.get_model('erp_base.SourceDyePCustomer').objects.select_for_update()
    master = masters.filter(pk=master_id).exclude(old_is_stop=True).first()
    code = (master.old_customer_id or '').strip() if master else ''
    name = (master.old_detail_cust_name or master.old_name_c or '').strip() if master else ''
    if not code or not name or len(code) > 40 or len(name) > 100 or masters.filter(old_customer_id=code).count() != 1:
        raise ValidationError('正式往来档案缺失、停用、编码重复或名称无效。')
    category = AuxCategory.objects.get(book=book, code=role)
    items = AuxItem.objects.filter(category=category, source_archive='')
    key = alias.strip() or code
    if len(key) > 40:
        raise ValidationError('来源编码过长。')
    if key != code and masters.filter(old_customer_id=key).exclude(pk=master.pk).exists():
        raise ValidationError('旧码属于其他正式档案，请先核对往来单位。')
    item = items.filter(pk=item_id).first() if item_id else items.filter(code=code).first()
    if item_id and item is None:
        raise ValidationError('所选往来不属于当前账套及角色。')
    if item and (not item.enabled or (not item_id and item.name.strip() != name)):
        raise ValidationError('项目停用或与正式档案名称冲突，请核实原项目。')
    if item is None:
        item = items.create(category=category, code=code, name=name, creator=actor)
    if items.filter(code__in=[key, code]).exclude(pk=item.pk).exists():
        raise ValidationError('来源编码已对应其他项目。')
    links = PartnerBinding.objects.filter(item__category=category).filter(Q(end_date=None) | Q(end_date__gt=start))
    if (links.filter(Q(master=master) | Q(source_code__in=[key, code])).exclude(item=item).exists()
            or links.filter(item=item).exclude(master=master).exists()):
        raise ValidationError('往来身份与有效期冲突。')
    for source in dict.fromkeys([code, key]):
        current = links.filter(item=item, source_code=source).first()
        if current and current.effective_date > start:
            raise ValidationError('已存在后续生效的映射。')
        if not current:
            current = PartnerBinding.objects.create(
                master=master, item=item, source_code=source, effective_date=start, creator=actor, evidence=evidence)
    return current


def with_names(items, params, request):
    """只投影允许读取的主档列。别名指向同一主档时合并。"""
    from django.db.models import OuterRef, Subquery, Exists, Case, When, CharField
    from rest_framework import serializers
    from plugins.erp_base.source_material_display import MaterialNames
    access = MaterialNames(request)
    model = apps.get_model('erp_base.SourceDyePCustomer')
    names = {}
    if not access.can_read_source(model,['old_customer_id']):
        return items, []
    day = serializers.DateField().run_validation(params['day']) if params.get('day') else timezone.localdate()
    links = PartnerBinding.objects.filter(item=OuterRef('pk'), master__in=access.source_scope(model),
        effective_date__lte=day,item__category__code__in=('customer','supplier')
        ).filter(Q(end_date=None)|Q(end_date__gt=day)).exclude(master__old_is_stop=True).order_by()
    from django.db.models import Count
    ambiguous = Exists(links.values('item_id').annotate(n=Count('master_id',distinct=True)).filter(n__gt=1))
    for key,column in [('short_name','old_short_name'),('full_name','old_name_c')]:
        if access.allowed(model,column):
            names[key] = Case(When(~ambiguous,then=Subquery(links.values('master__'+column)[:1])),
                              output_field=CharField())
    return items.annotate(**names), list(names)
