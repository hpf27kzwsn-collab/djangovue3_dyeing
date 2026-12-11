"""扫描客户本地员工卡、工卡及包装；相同标识的所有原行分别返回。"""
from django.apps import apps
from rest_framework import serializers
from rest_framework.views import APIView
from core.permissions import ApiPermission
from core.responses import success
from .reports import Reader
from .source_business_updates import matching
from .source_context import document_context, load_document_contexts
from .source_execution_state import package_record_state
from .source_lot_references import job_material_lots, package_receipt, visible_field

SCANS = {
    'employee': [('erp_base.SourceDyeHEmployee', {'card_identifier':'RFID','code':'EmpID'},
                  {'code':'EmpID','name':'Name'})],
    'workcard': [('erp_production.SourceDyeJobSheet', {'number':'SheetNo'},
                  {'number':'SheetNo','status':'SheetStatus'})],
    'package': [('erp_warehouse.SourceDyeRecordYield', {'barcode':'BarCode'},
                 {'code':'Guid','barcode':'BarCode','number':'JobSheetNo','status':'Status'}),
                ('erp_warehouse.SourceDyeGrayRecord', {'barcode':'BarCode'},
                 {'barcode':'BarCode','number':'JobSheetNo'})],
}


class Identify(APIView):
    permission_classes = [ApiPermission]
    def get(self, request, kind):
        keys = sorted({key for _,mapping,_ in SCANS[kind] for key in mapping})
        Input = type('IdentifyInput',(serializers.Serializer,),{
            'key':serializers.ChoiceField(choices=keys),
            'value':serializers.CharField(trim_whitespace=False,allow_blank=False)})
        data = Input(data=request.query_params);data.is_valid(raise_exception=True)
        values = data.validated_data; matches = []
        reader = Reader(request)
        for label, mapping, columns in SCANS[kind]:
            model = apps.get_model(label)
            field = model.SOURCE_FIELDS[mapping[values['key']]]
            names = {key:model.SOURCE_FIELDS[old] for key,old in columns.items()}
            query = matching(reader.source(model,[field,*names.values()]),
                             **{mapping[values['key']]:values['value']})
            items = list(query.order_by('pk'))
            package_matches = []
            is_package = model.SOURCE_TABLE == 'RecordYield'
            if is_package and items:
                load_document_contexts(model, items)
            for item in items:
                result = {'id':item.pk,'entity':model._meta.label_lower.replace('.','_'),
                          'source':str(model._meta.verbose_name),**{key:getattr(item,field) for key,field in names.items()}}
                if is_package:
                    context = document_context(item)
                    result['record_state'] = package_record_state(context.effects if context else {})
                    if lot := visible_field(reader.materials, item, 'old_lot_no'):
                        result['lot_no'] = lot
                    if receipt := package_receipt(reader.materials, item):
                        result['material_source'] = receipt
                    elif lots := job_material_lots(reader.materials, item):
                        result['job_material_lots'] = lots
                    package_matches.append(result)
                else:
                    matches.append(result)
            matches.extend(sorted(package_matches, key=lambda match: match['record_state'] != 'active'))
        return success({'matches':matches})
