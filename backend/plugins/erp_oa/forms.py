import re
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.utils.dateparse import parse_date
from rest_framework import serializers

from core.permissions import ApiPermission, scoped_queryset
from system.catalog import ENTITIES
from system.dictionaries import dictionary_options
from system.models import Dept, Users

from .attachments import reference_ids

KINDS = {'text', 'textarea', 'number', 'money', 'date', 'datetime', 'daterange',
         'select', 'user', 'dept', 'attachment', 'table', 'erp_ref'}


def schema_fields(fields, *, nested=False):
    if not isinstance(fields, list):
        raise ValidationError('表单字段须为列表。')
    result = {}
    for field in fields:
        if not isinstance(field, dict):
            raise ValidationError('请填写有效的字段配置。')
        key = field.get('key', '')
        kind = field.get('kind')
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,47}', key) or key in result or not field.get('label'):
            raise ValidationError('字段编码须唯一，以小写字母开头，并填写字段名称。')
        if kind not in KINDS or (kind == 'table' and nested):
            raise ValidationError('请使用支持的字段类型。')
        if kind == 'table':
            schema_fields(field.get('fields', []), nested=True)
        if kind == 'erp_ref' and field.get('entity') not in ENTITIES:
            raise ValidationError('请选择有效的 ERP 资料。')
        if kind == 'select' and not isinstance(field.get('options', []), list):
            raise ValidationError('下拉选项须为列表。')
        result[key] = field
    if sum(bool(field.get('amount')) for field in result.values()) > 1:
        raise ValidationError('每张表单最多设置一个金额字段。')
    return result


def decimal_value(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValidationError('请输入有效数字。')
    if not number.is_finite():
        raise ValidationError('请输入有限的数字。')
    return number


def dropdown_options(field):
    return dictionary_options(field['dictionary']) if field.get('dictionary') else field.get('options', [])


def visible_resources(user, entity):
    model = ENTITIES[entity]
    scope = SimpleNamespace(user=user, method='GET', path=f'/api/system/{entity}/')
    return scoped_queryset(model.objects.all(), scope) if ApiPermission().has_permission(scope, None) else model.objects.none()


def reference(model, value, query=None):
    if isinstance(value, bool) or not str(value).isdigit():
        raise ValidationError('请选择有效记录。')
    key = int(value)
    if not (model.objects.all() if query is None else query).filter(pk=key).exists():
        raise ValidationError('所选记录不可用。')
    return key


def clean_value(field, value, actor, submitting, instance):
    kind = field['kind']
    if kind in ('text', 'textarea'):
        return serializers.CharField(max_length=4000).run_validation(value)
    if kind == 'money':
        return str(serializers.DecimalField(max_digits=18, decimal_places=2).run_validation(value))
    if kind == 'number':
        return str(decimal_value(value))
    if kind == 'date':
        return serializers.DateField().run_validation(value).isoformat()
    if kind == 'datetime':
        return serializers.DateTimeField().run_validation(value).isoformat()
    if kind == 'daterange':
        if not isinstance(value, list) or len(value) != 2:
            raise ValidationError('请选择开始和结束日期。')
        start, end = (serializers.DateField().run_validation(part) for part in value)
        if end < start:
            raise ValidationError('结束日期须晚于或等于开始日期。')
        return [start.isoformat(), end.isoformat()]
    if kind == 'select':
        options = dropdown_options(field)
        if value not in [item.get('value') if isinstance(item, dict) else item for item in options]:
            raise ValidationError('请选择有效选项。')
        return value
    if kind == 'user':
        return reference(Users, value, Users.objects.filter(is_active=True))
    if kind == 'dept':
        return reference(Dept, value, Dept.objects.filter(status=True))
    if kind == 'erp_ref':
        entity = field['entity']
        return reference(ENTITIES[entity], value, visible_resources(actor, entity))
    if not isinstance(value, list):
        raise ValidationError('请使用明细或附件列表。')
    if kind == 'attachment':
        return reference_ids(value, actor, instance)
    return [clean_data(field.get('fields', []), row, actor, submitting, instance=instance) for row in value]


def clean_data(schema, data, actor, submitting=False, *, instance=None):
    if not isinstance(data, dict):
        raise ValidationError('表单数据无效。')
    clean = {}
    for field in schema:
        key = field['key']
        value = data.get(key)
        try:
            if value in (None, '', []):
                if submitting and field.get('required'):
                    raise ValidationError('请填写此字段。')
                continue
            clean[key] = clean_value(field, value, actor, submitting, instance)
        except (ValidationError, serializers.ValidationError) as exc:
            messages = exc.messages if isinstance(exc, ValidationError) else exc.detail
            raise ValidationError({key: f'{field["label"]}：{messages[0]}'}) from exc
    return clean


def condition_values(schema, data, person):
    values = {'initiator': person.pk, 'department': person.dept_id}
    for field in schema:
        key = field['key']
        if key in data and (field.get('condition') or field.get('amount')):
            values[key] = data[key]
            if field['kind'] == 'daterange':
                start, end = map(parse_date, data[key])
                values[key + '_days'] = (end - start).days + 1
                values[key + '_hours'] = values[key + '_days'] * 24
    return values


def attachment_ids(schema, data, prefix=''):
    for field in schema:
        key = field['key']
        if field['kind'] == 'attachment':
            yield from ((prefix + key, item) for item in (data.get(key) or []))
        if field['kind'] == 'table':
            for row in data.get(key) or []:
                yield from attachment_ids(field.get('fields', []), row, prefix + key + '.')
