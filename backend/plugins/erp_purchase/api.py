from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from rest_framework import serializers
from rest_framework.decorators import action

from core.api import CoreSerializer
from core.responses import success
from plugins.erp_base.business import persist, record, snapshot
from plugins.erp_finance.material_items import ARCHIVE_FIELDS, archive_queryset, archive_records
from system.views import ResourceViewSet

from . import pricing
from .models import PurchasePrice


class PurchasePriceSerializer(CoreSerializer):
    material_name = serializers.ReadOnlyField()
    last_usable_date = serializers.DateField(required=False, allow_null=True)

    def get_fields(self):
        fields = super().get_fields()
        fields.pop('expires_on')
        fields.pop('unit_group')
        return fields

    def get_material_name(self, item):
        archive = item.archive_type
        columns = ARCHIVE_FIELDS[archive][1:3]
        row = archive_queryset(archive, self.context['request']).filter(pk=item.archive_id).values_list(*columns).first()
        return ' · '.join(value.strip() for value in row if value and value.strip()) if row else ''

    def to_representation(self, instance):
        from datetime import timedelta
        instance.last_usable_date = instance.expires_on - timedelta(days=1) if instance.expires_on else None
        instance.material_name = self.get_material_name(instance)
        return super().to_representation(instance)

    def validate(self, values):
        from datetime import date, timedelta
        instance = self.instance
        values = super().validate(values)
        if 'last_usable_date' in values:
            last = values.pop('last_usable_date')
            if last == date.max:
                raise serializers.ValidationError({'last_usable_date': '最后可用日期超出可保存范围。'})
            values['expires_on'] = last + timedelta(days=1) if last else None
        if 'supplier_id' in values:
            values['supplier_id'] = (values['supplier_id'] or '').strip() or None
            if values['supplier_id']:
                from plugins.erp_base.reports import Reader
                model = pricing.apps.get_model('erp_base', 'SourceDyePCustomer')
                suppliers = Reader(self.context['request']).source(model, ['old_customer_id', 'old_cust_kind_id'])
                supplier = suppliers.filter(old_customer_id__iexact=values['supplier_id'], old_cust_kind_id='1').values_list(
                    'old_customer_id', flat=True).first()
                if supplier is None:
                    raise serializers.ValidationError({'supplier_id': '请选择供应商档案，零散采购可留空。'})
                values['supplier_id'] = supplier.strip()
        if 'quote_unit' in values:
            values['quote_unit'] = pricing.unit(values['quote_unit'])
            if not values['quote_unit']:
                raise serializers.ValidationError({'quote_unit': '请填写报价单位。'})
            values['unit_group'] = pricing.group(values['quote_unit'])
        if 'currency' in values:
            values['currency'] = values['currency'].strip().upper()
        archive = values.get('archive_type', instance.archive_type if instance else None)
        pk = values.get('archive_id', instance.archive_id if instance else None)
        if not archive_queryset(archive, self.context['request']).filter(pk=pk).exists():
            raise serializers.ValidationError({'archive_id': '请选择可查询的物料档案。'})
        return values

    @transaction.atomic
    def create(self, validated_data):
        return persist(PurchasePrice(**validated_data))

    @transaction.atomic
    def update(self, instance, validated_data):
        instance = PurchasePrice.objects.select_for_update().get(pk=instance.pk)
        references = list(instance.purchase_lines.values_list('source_model', 'source_line_id'))
        changed = {key: value for key, value in validated_data.items() if getattr(instance, key) != value}
        locked_fields = changed.keys() - {'expires_on', 'modifier'}
        if references and locked_fields:
            raise serializers.ValidationError({key: '该报价已被采购明细采用，请新增调价记录。' for key in locked_fields})
        expires = changed.get('expires_on')
        if expires is not None:
            for label, pk in references:
                row = pricing.apps.get_model(label).objects.get(pk=pk)
                day = pricing.purchase_day(pricing.parent(row))
                if day is not None and expires <= day:
                    raise serializers.ValidationError({'last_usable_date': '最后可用日期须覆盖已采用该报价的采购日期。'})
        before = snapshot(instance)
        for key, value in changed.items():
            setattr(instance, key, value)
        result = persist(instance)
        if changed:
            record(instance, 'purchase_price_edit', before, self.context['request'].user)
        return result


class PurchasePriceViewSet(ResourceViewSet):
    def excel_columns(self, mode, queryset=None):
        columns = super().excel_columns(mode, queryset)
        instructions = {
            'supplier_id': '填供应商档案编码。新增留空表示零散采购报价，更新用 #NULL 清空。',
            'currency': '填写报价币别，并与采购单的币别一致。',
            'quote_unit': '填报价实际单位，例如 kg、吨、g、米、件、箱。',
            'price': '按报价单位填写单价，0 是明确零价，新增必填。',
            'effective_date': '含生效当天。相同供应商范围、物料、币别及计价组在同一生效日只能有一条报价。',
            'last_usable_date': '含最后可用日。新增留空表示长期有效，更新用 #NULL 清空截止日期。',
        }
        for column in columns:
            if column['key'] == 'archive_id':
                column.update(key='material_code', title='物料编码', aliases=(), kind='text', required=mode == 'create',
                              guide='按「物料档案」所选类别填现有档案编码，保留前导零。')
            elif column['key'] in instructions:
                column['guide'] = instructions[column['key']]
        order = ('__pk', 'supplier_id', 'archive_type', 'material_code', 'currency',
                 'quote_unit', 'price', 'effective_date', 'last_usable_date')
        positions = {key: index for index, key in enumerate(order)}
        return sorted(columns, key=lambda column: positions.get(column['key'], len(order)))

    def excel_rows(self, queryset, columns, update=False):
        include_code = any(column['key'] == 'material_code' for column in columns)
        if not include_code:
            yield from super().excel_rows(queryset, columns, update)
            return
        serializer = self.get_serializer()
        for quote in self.excel_records(queryset, columns):
            row = dict(serializer.to_representation(quote))
            if 'archive_id' in row:
                row['material_code'] = archive_queryset(quote.archive_type, self.request).filter(
                    pk=quote.archive_id,
                ).values_list('archive_code', flat=True).first()
            if update:
                row['__pk'] = quote.pk
            yield row

    def excel_prepare(self, data, instance, context):
        data = super().excel_prepare(data, instance, context)
        archive = data.get('archive_type', instance.archive_type if instance else None)
        if archive not in ARCHIVE_FIELDS:
            raise serializers.ValidationError({'archive_type': '请选择物料档案类别。'})
        if 'material_code' not in data and instance is not None and archive == instance.archive_type:
            return data
        code = data.pop('material_code', None)
        if code is None or not code.strip():
            raise serializers.ValidationError({'material_code': '请填写所选档案类别的物料编码。'})
        records = archive_records(archive, code, self.request)
        if instance is not None and archive == instance.archive_type and records.filter(pk=instance.archive_id).exists():
            data['archive_id'] = instance.archive_id
            return data
        matches = list(records.values_list('pk', flat=True)[:2])
        if len(matches) != 1:
            raise serializers.ValidationError({'material_code': '物料编码在所选档案中不存在或对应多条记录。'})
        data['archive_id'] = matches[0]
        return data

    def search_predicate(self, queryset, search, predicate):
        if not self.get_serializer().field_permissions.get('archive_id', {}).get('is_query', True):
            return predicate
        for archive, (_, code, name, *_rest) in ARCHIVE_FIELDS.items():
            matches = archive_queryset(archive, self.request).filter(
                Q(**{name + '__icontains': search}) | Q(**{code + '__icontains': search}),
            )
            predicate |= Q(archive_type=archive, archive_id__in=matches.values('pk'))
        return predicate

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError as error:
            raise ModelValidationError('已有采购明细采用该报价。') from error

    @action(methods=['delete'], detail=False)
    def multiple_delete(self, request, *args, **kwargs):
        try:
            return super().multiple_delete(request, *args, **kwargs)
        except ProtectedError as error:
            raise ModelValidationError('已有采购明细采用所选报价。') from error
