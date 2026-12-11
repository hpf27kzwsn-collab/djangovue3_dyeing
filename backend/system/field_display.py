from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.views import APIView

from core.resources import resource_options
from core.responses import success
from .catalog import ENTITIES
from .models import PageFieldDisplayRule


ORDER_ENTRY = 'erp_sales_sourcedyeordermain'
DOCUMENT_MODE = 'document-edit'
MENU_COMPONENT = 'page_field_display'
MENU = {
    'name': '页面字段显示', 'web_path': '/management/page-field-display',
    'component': 'pages/PageFieldDisplay', 'sort': 30,
}


def document_regions():
    options = resource_options(ENTITIES[ORDER_ENTRY])
    return {
        'head': {'entity': ORDER_ENTRY, 'title': '订单表头'},
        **{child['entity']: child for child in options['workflow']['children'] if child.get('atomic')},
    }


def region_fields(region):
    from .views import view_for
    from plugins.erp_base.source_material_display import fields_for

    model = ENTITIES[region['entity']]
    options = resource_options(model)
    parent_key = region.get('key')
    excluded = {model._meta.pk.name, parent_key, *options.get('exclude_fields', [])}
    for binding in options['workflow'].get('parent_bindings', []):
        if parent_key and binding['relation'] == parent_key:
            excluded.update(field['field'] for field in binding['fields'])
    fields = view_for(region['entity'], model).serializer_class().fields
    result = [
        {'key': key, 'title': str(fields[key].label)}
        for key in options['crud_fields'] if key in fields and key not in excluded
        and not fields[key].read_only and not fields[key].write_only
    ]
    result.extend({'key': field.key, 'title': field.title} for field in fields_for(model) if not field.inline)
    return result


def field_display_metadata(request, entity, fields):
    if request.query_params.get('field_display_entry') != ORDER_ENTRY:
        return {}
    region = request.query_params.get('field_display_region', 'head')
    if region == 'head' and entity != ORDER_ENTRY:
        return {}
    if document_regions().get(region, {}).get('entity') != entity:
        return {}
    rule = PageFieldDisplayRule.objects.filter(entry=ORDER_ENTRY, mode=DOCUMENT_MODE, region=region).first()
    available = {field['key'] for field in fields if field['is_query']}
    return {'field_display': {
        'entry': ORDER_ENTRY, 'mode': DOCUMENT_MODE, 'region': region, 'enabled': bool(rule and rule.enabled),
        'required_fields': [key for key in rule.required_fields if key in available] if rule else [],
    }}


class RuleInput(serializers.Serializer):
    entry = serializers.ChoiceField(choices=[ORDER_ENTRY])
    mode = serializers.ChoiceField(choices=[DOCUMENT_MODE])
    region = serializers.CharField(max_length=128)
    enabled = serializers.BooleanField()
    required_fields = serializers.ListField(child=serializers.CharField(max_length=128))

    def validate(self, attrs):
        region = document_regions().get(attrs['region'])
        if region is None:
            raise serializers.ValidationError({'region': '此表单区域未接入字段显示配置。'})
        allowed = {field['key'] for field in region_fields(region)}
        if set(attrs['required_fields']) - allowed:
            raise serializers.ValidationError({'required_fields': '包含当前区域不支持的字段。'})
        attrs['required_fields'] = list(dict.fromkeys(attrs['required_fields']))
        return attrs


class PageFieldDisplay(APIView):
    def check_permissions(self, request):
        super().check_permissions(request)
        if not request.user.is_superuser:
            raise PermissionDenied('仅超级管理员可配置页面字段显示。')

    def get(self, request):
        saved = {rule.region: rule for rule in PageFieldDisplayRule.objects.filter(entry=ORDER_ENTRY, mode=DOCUMENT_MODE)}
        rows = []
        for key, region in document_regions().items():
            rule = saved.get(key)
            fields = region_fields(region)
            available = {field['key'] for field in fields}
            rows.append({'entry': ORDER_ENTRY, 'mode': DOCUMENT_MODE, 'region': key,
                         'page_title': '染整订单 · 整单编辑', 'region_title': region['title'], 'fields': fields,
                         'enabled': rule.enabled if rule else False,
                         'required_fields': [field for field in rule.required_fields if field in available] if rule else []})
        return success(rows)

    def put(self, request):
        form = RuleInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        request._request.audit_data = dict(data)
        PageFieldDisplayRule.objects.update_or_create(
            entry=data['entry'], mode=data['mode'], region=data['region'],
            defaults={'enabled': data['enabled'], 'required_fields': data['required_fields']},
        )
        return success(data, '页面字段显示已保存')
