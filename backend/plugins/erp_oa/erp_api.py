from django.shortcuts import get_object_or_404
from rest_framework.views import APIView

from core.responses import success

from . import api, engine, erp_bridge


class Bindings(APIView):
    def get(self, request):
        entity = erp_bridge.document_label(request.query_params.get('entity'))
        if entity:
            return success({'enabled': bool(erp_bridge.binding(entity))})
        api.require_admin(request.user)
        return success([{'entity': entity, 'label': name, 'fields': [
            {'key': key, 'label': erp_bridge.FIELD_NAMES[key], 'condition': True, 'source': True}
            for key in erp_bridge.condition_fields(entity)
        ]} for entity, name in erp_bridge.DOCUMENTS.items()])


class Status(APIView):
    def get(self, request):
        entity = erp_bridge.document_label(request.query_params.get('entity'))
        pk = request.query_params.get('object_id')
        template = erp_bridge.binding(entity)
        if not template:
            return success({'enabled': False})
        model = erp_bridge.document_model(entity)
        can_write = erp_bridge.scoped(model, request.user, 'PATCH', pk).filter(pk=pk).exists()
        query = model.objects.all() if can_write else erp_bridge.scoped(model, request.user, 'GET', pk)
        item = get_object_or_404(query, pk=pk)
        record = erp_bridge.instances(item).order_by('-pk').first()
        public = {'enabled': True, 'can_submit': can_write and engine.can_start(template, request.user) and
                  erp_bridge.source_services.stage(item) != 'approved' and erp_bridge.value(item, ('SheetStatus',)) != '9'
                  and (not record or record.status != 'running'), 'instance': None}
        if record and api.visible(request.user).filter(pk=record.pk).exists():
            public['instance'] = api.instance_row(record)
            public['people'] = list(record.tasks.filter(status='pending').values_list('assignee__name', flat=True))
        public['state'] = erp_bridge.source_services.stage(item)
        if public['can_submit']:
            version = record.version if (record and record.status == 'returned' and record.template_id == template.pk
                                         and record.initiator_id == request.user.pk) else template.current_version
            public['flow_json'] = version.flow_json
        return success(public)


class Submit(APIView):
    def post(self, request):
        item = erp_bridge.submit(request.data.get('entity'), request.data.get('object_id'),
                                 request.user, request.data.get('picks', {}))
        return success(api.instance_row(item))


class Original(APIView):
    def get(self, request, pk):
        instance = get_object_or_404(api.visible(request.user).exclude(biz_entity=''), pk=pk)
        return success(erp_bridge.facts(instance))
