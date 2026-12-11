from io import BytesIO
from zipfile import BadZipFile

from django.apps import apps
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import MultiPartParser
from rest_framework.views import APIView

from core.permissions import ApiPermission, grants, whitelist
from core.responses import success
from plugins.erp_base.excel_caption_history import LEGACY_HEADER_ALIASES
from plugins.erp_base.source_inventory_queries import FAMILIES

from . import counting
from .models import InventoryCount, InventoryCountLine


class Scope(serializers.Serializer):
    family = serializers.ChoiceField(choices=list(FAMILIES))
    warehouse = serializers.CharField(max_length=10)
    location = serializers.CharField(max_length=100, allow_blank=True, default='')
    material = serializers.CharField(max_length=60, allow_blank=True, default='')


class NewCount(Scope):
    baseline_at = serializers.DateTimeField()


class Line(serializers.Serializer):
    id = serializers.IntegerField(min_value=1, required=False)
    dimensions = serializers.DictField(required=False, default=dict)
    actual = serializers.DictField(default=dict)
    adopted = serializers.DictField(required=False)
    notes = serializers.CharField(max_length=255, allow_blank=True, default='')


class Confirmation(serializers.Serializer):
    empty = serializers.BooleanField(default=False)


def validated(serializer, data, **kwargs):
    result = serializer(data=data, **kwargs)
    result.is_valid(raise_exception=True)
    return result.validated_data


def header(item):
    return {'id': item.pk, 'number': item.number, 'family': item.family, 'warehouse': item.warehouse,
            'location': item.location, 'material': item.material, 'baseline_at': item.baseline_at,
            'status': item.status, 'confirmed_at': item.confirmed_at}


def schema(family):
    ledger, dimensions, quantities = counting.spec(family)
    labels = dict(counting.FAMILIES[family][-1])
    return {
        'dimensions': [{'name': key, 'title': str(ledger._meta.get_field(ledger.SOURCE_FIELDS[key]).verbose_name)}
                       for key in dimensions],
        'quantities': [{'name': key, 'title': labels[key]} for key in quantities],
    }


def material_rows(request, family, rows):
    from plugins.erp_base.source_material_display import MaterialNames, STOCK_ARCHIVES, normalize

    material = FAMILIES[family][2]
    names = MaterialNames(request).names(STOCK_ARCHIVES[family], (row['dimensions'].get(material) for row in rows))
    for row in rows:
        row['material_name'] = names.get(normalize(row['dimensions'].get(material)))
    return rows


def document(request, item):
    from plugins.erp_base.source_context import SourceDocumentContext

    adjustment = SourceDocumentContext.objects.filter(
        entity='erp_warehouse.SourceDye' + counting.ADJUSTMENTS[item.family] + 'StockAdjust',
        effects__inventory_count__id=item.pk,
    ).values('object_id', 'entity').first()
    if adjustment:
        adjustment['entity'] = adjustment['entity'].lower().replace('.', '_')
    lines = list(item.lines.values('id', 'dimensions', 'book', 'actual', 'adopted', 'notes'))
    return {**header(item), **schema(item.family), 'adjustment': adjustment,
            'lines': material_rows(request, item.family, lines)}


class InventoryView(APIView):
    permission_classes = [ApiPermission]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not (request.user.is_superuser or any(entry.data_range == 3 for entry in grants(request))
                or any(not entry.enable_datasource for entry in whitelist(request))):
            raise PermissionDenied('盘点和现存量需要完整的仓储数据权限。')

    def lookup(self, kind, pk):
        return get_object_or_404(InventoryCount, pk=pk, kind=kind)


class Counts(InventoryView):
    def get(self, request, kind):
        warehouses = apps.get_model('erp_base.SourceDyePWareHouse').objects.exclude(old_ware_house_id='')
        return success({
            'documents': [header(item) for item in InventoryCount.objects.filter(kind=kind).order_by('-pk')],
            'families': [{'value': key, 'label': family[1]} for key, family in FAMILIES.items()],
            'warehouses': list(warehouses.order_by('old_ware_house_id').values('old_ware_house_id', 'old_name').distinct()),
            'as_of': timezone.now(),
        })

    def post(self, request, kind):
        data = validated(NewCount, request.data)
        if not apps.get_model('erp_base.SourceDyePWareHouse').objects.filter(old_ware_house_id=data['warehouse']).exists():
            raise serializers.ValidationError({'warehouse': '请选择已有仓库。'})
        return success(document(request, counting.start({**data, 'kind': kind}, request.user)))


class CountDetail(InventoryView):
    def get(self, request, kind, pk):
        return success(document(request, self.lookup(kind, pk)))

    def put(self, request, kind, pk):
        item = self.lookup(kind, pk)
        lines = validated(Line, request.data, many=True)
        return success(document(request, counting.save_lines(item, lines)))


class Confirm(InventoryView):
    def post(self, request, kind, pk):
        item = self.lookup(kind, pk)
        data = validated(Confirmation, request.data)
        return success(document(request, counting.confirm(item, request.user, **data)))


class Balances(InventoryView):
    def get(self, request, kind):
        data = validated(Scope, request.query_params)
        family = data['family']
        _, keys, _ = counting.spec(family)
        at = timezone.now()
        opening = counting.enabled_opening(family, data['warehouse'], at)
        totals = counting.balance_rows(**data, at=at, opening=opening)
        return success({
            **schema(family), 'opening_number': opening.number if opening else None,
            'opening_at': opening.baseline_at if opening else None,
            'rows': material_rows(request, family, [
                {'dimensions': dict(zip(keys, key)), 'amounts': counting.encoded(values)}
                for key, values in totals.items() if any(values.values())]),
        })


def excel_columns(item):
    definitions = schema(item.family)
    dimensions, quantities = definitions['dimensions'], definitions['quantities']
    measure = [(prefix + field['name'], prefix + field['title'])
               for prefix in ('账面 ', '实盘 ', '复盘 ') for field in quantities]
    dimension_columns = [(field['name'], field['title']) for field in dimensions]
    columns = [('盘点单号', str(InventoryCount._meta.get_field('number').verbose_name)), ('明细编号', '明细编号'),
               *dimension_columns, *measure, ('备注', str(InventoryCountLine._meta.get_field('notes').verbose_name))]
    return [field['name'] for field in dimensions], [field['name'] for field in quantities], columns


class CountExcel(InventoryView):
    parser_classes = [MultiPartParser]

    def get(self, request, kind, pk):
        item = self.lookup(kind, pk)
        dimensions, quantities, columns = excel_columns(item)
        book = Workbook()
        sheet = book.active
        sheet.title = '盘点明细'
        sheet.freeze_panes = 'C2'
        sheet.append([title for _, title in columns])
        for line in item.lines.all():
            sheet.append([item.number, line.pk, *[line.dimensions.get(key) for key in dimensions],
                          *[line.book.get(key) for key in quantities], *[line.actual.get(key) for key in quantities],
                          *[line.adopted.get(key) for key in quantities], line.notes])
        buffer = BytesIO()
        book.save(buffer)
        buffer.seek(0)
        return FileResponse(buffer, as_attachment=True, filename=item.number + '.xlsx')

    def post(self, request, kind, pk):
        item = self.lookup(kind, pk)
        dimensions, quantities, columns = excel_columns(item)
        upload = request.FILES.get('file')
        if upload is None:
            raise serializers.ValidationError({'file': '请选择盘点 Excel。'})
        try:
            book = load_workbook(upload, read_only=True, data_only=True)
        except (BadZipFile, InvalidFileException) as exc:
            raise serializers.ValidationError({'file': '请上传 XLSX 工作簿。'}) from exc
        try:
            rows = book.active.values
            header = next(rows, ())
            if item.family == 'stuff' and len(header) == len(columns) + 1:
                # Existing workbooks placed the former lot column after the location.
                lot_index = dimensions.index('StorageUnitIDs') + 3
                if header[lot_index] in ('批号', 'LotNo'):
                    header = header[:lot_index] + header[lot_index + 1:]
                    rows = (values[:lot_index] + values[lot_index + 1:] for values in rows)
            ledger, _, _ = counting.spec(item.family)
            history = LEGACY_HEADER_ALIASES.get(ledger._meta.label, {})
            if len(header) != len(columns) or any(
                value not in (key, title, *history.get(ledger.SOURCE_FIELDS.get(key), ()))
                for value, (key, title) in zip(header, columns)
            ):
                raise serializers.ValidationError({'file': '请使用这张盘点单下载的 Excel。'})
            payload = []
            for values in rows:
                if not any(value is not None for value in values):
                    continue
                row = {key: value for (key, _), value in zip(columns, values)}
                if row['盘点单号'] != item.number:
                    raise serializers.ValidationError({'file': 'Excel 中有其他盘点单的明细。'})
                data = {'dimensions': {key: row[key] for key in dimensions},
                        'actual': {key: row['实盘 ' + key] for key in quantities},
                        'adopted': {key: row['复盘 ' + key] for key in quantities},
                        'notes': row['备注'] or ''}
                if row['明细编号'] is not None:
                    data['id'] = row['明细编号']
                payload.append(data)
            return success(document(request, counting.save_lines(item, validated(Line, payload, many=True))))
        finally:
            book.close()
