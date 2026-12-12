from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import MultiPartParser
from rest_framework.views import APIView

from core.responses import Pagination, success
from system.models import Dept, Dictionary, FileList, Post, Role, Users
from system.dictionaries import dictionary_value
from system.roles import role_sources
from system.serializers import validate_attachment_size

from . import attachments, engine, workflow
from .models import OaCategory, OaInstance, OaTemplate, OaTemplateVersion


def require_admin(user):
    if not engine.admin(user):
        raise PermissionDenied('需要 OA 管理员权限。')


def visible(user):
    records = OaInstance.objects.select_related('template__category', 'version', 'initiator')
    if engine.admin(user):
        return records
    return records.filter(Q(initiator=user) | Q(tasks__assignee=user) | Q(copies__user=user) |
                          Q(template__admins=user)).distinct()


def serialize_version(version):
    return {'id': version.pk, 'version': version.version, 'form_schema': version.form_schema,
            'flow_json': version.flow_json, 'settings': version.settings, 'published_at': version.published_at}


def template_row(template, management=False):
    result = {'id': template.pk, 'code': template.code, 'name': template.name, 'kind': template.kind,
              'category': template.category.name, 'enabled': template.enabled, 'biz_entity': template.biz_entity,
              'finance_kind': template.finance_kind,
              'version': serialize_version(template.current_version) if template.current_version_id else None}
    if management:
        result.update(category_id=template.category_id, draft=template.draft,
                      initiator_roles=list(template.initiator_roles.values_list('pk', flat=True)),
                      initiator_depts=list(template.initiator_depts.values_list('pk', flat=True)),
                      admins=list(template.admins.values_list('pk', flat=True)))
    return result


def instance_row(item):
    summary = []
    for field in item.version.form_schema:
        if field.get('summary') and field['key'] in item.form_data:
            summary.append({'label': field['label'], 'value': item.form_data[field['key']]})
    return {'id': item.pk, 'number': item.number, 'title': item.title, 'template': item.template.name,
            'template_id': item.template_id, 'kind': item.template.kind, 'status': item.status,
            'status_label': item.get_status_display(), 'initiator': str(item.initiator),
            'initiator_id': item.initiator_id, 'amount': item.amount, 'submitted_at': item.submitted_at,
            'finished_at': item.finished_at, 'biz_entity': item.biz_entity, 'biz_object_id': item.biz_object_id,
            'biz_number': item.biz_number, 'pay_status': item.pay_status, 'summary': summary}


def instance_detail(item, user):
    result = instance_row(item)
    definitions = engine.node_map(item.version)
    running = item.status == OaInstance.Status.RUNNING
    tasks = list(item.tasks.select_related('assignee').order_by('node_index', 'seq', 'pk'))
    current = definitions[item.route[item.current_index]] if running else None
    live = [task for task in tasks if task.status in engine.LIVE_TASKS]
    editable = item.initiator_id == user.pk and item.status in (OaInstance.Status.DRAFT, OaInstance.Status.RETURNED)
    manager = running and engine.template_admin(item.template, user)
    my_task = next((task for task in live if task.assignee_id == user.pk and task.status == 'pending'), None)
    result.update(version=serialize_version(item.version), form_data=item.form_data,
                  current=current, my_task=my_task.pk if my_task else None,
                  can_edit=editable and not item.biz_entity, can_assign=manager and not live,
                  can_reassign=manager and bool(live), can_return_previous=bool(
                      running and engine.last_approval(item, item.current_index)),
                  can_withdraw=item.initiator_id == user.pk and item.status in ('running', 'returned') and
                  (item.version.settings.get('withdraw_policy') != 'untouched' or
                   not any(task.acted_at and task.acted_at >= item.submitted_at for task in tasks)),
                  can_remind=item.initiator_id == user.pk and running and bool(live),
                  can_comment=item.initiator_id == user.pk or any(task.assignee_id == user.pk for task in tasks) or
                  item.copies.filter(user=user).exists(),
                  tasks=[{'id': task.pk, 'node': definitions[task.node_key]['nodeName'],
                          'assignee': str(task.assignee), 'assignee_id': task.assignee_id, 'status': task.status,
                          'acted_at': task.acted_at, 'comment': task.comment} for task in tasks],
                  copies=list(item.copies.values('user_id', 'user__name', 'read_at')),
                  actions=[{'id': entry.pk, 'action': entry.action, 'actor': str(entry.actor) if entry.actor_id else '',
                            'time': entry.create_datetime, 'comment': entry.comment, 'detail': entry.detail}
                           for entry in item.actions.select_related('actor')],
                  attachments=[{'id': entry.file_id, 'name': entry.file.name, 'field': entry.field_key,
                                'mime': entry.file.mime_type} for entry in item.attachments.select_related('file')])
    from . import finance_bridge
    if item.template.kind == OaTemplate.Kind.FINANCE:
        details = result['finance'] = finance_bridge.details(item)
        if details and details['travel']:
            details['travel']['can_open'] = visible(user).filter(pk=details['travel_instance']).exists()
        if details and details['voucher'] and not finance_bridge.can_view_voucher(user, item.finance.book):
            details['voucher'] = {'status': details['voucher']['status']}
    if item.template.kind == OaTemplate.Kind.EQUIPMENT:
        from . import equipment
        result['equipment'] = equipment.details(item.equipment, user)
    if item.template.code == 'travel':
        result['expenses'] = finance_bridge.trip_expenses(item, visible(user))
        if item.initiator_id == user.pk and item.status == 'approved':
            claim = OaTemplate.objects.filter(code='expense-claim', finance_kind='expense').first()
            if claim and engine.can_start(claim, user):
                result['claim_template'] = claim.pk
    return result


class TemplateInput(serializers.ModelSerializer):
    draft = serializers.DictField()

    class Meta:
        model = OaTemplate
        fields = ('code', 'name', 'category', 'kind', 'biz_entity', 'finance_kind',
                  'initiator_roles', 'initiator_depts', 'admins', 'draft')
        validators = []

    def validate(self, attrs):
        from .erp_bridge import DOCUMENTS
        from .finance_bridge import FINANCE_KINDS

        kind = attrs.get('kind', getattr(self.instance, 'kind', OaTemplate.Kind.FORM))
        entity = attrs.get('biz_entity', getattr(self.instance, 'biz_entity', ''))
        finance_kind = attrs.get('finance_kind', getattr(self.instance, 'finance_kind', ''))
        errors = {}
        if kind == OaTemplate.Kind.ERP and entity not in DOCUMENTS:
            errors['biz_entity'] = '请选择支持的 ERP 单据类型。'
        elif kind != OaTemplate.Kind.ERP and entity:
            errors['biz_entity'] = '仅 ERP 审批模板可绑定单据类型。'
        if kind == OaTemplate.Kind.FINANCE and finance_kind not in FINANCE_KINDS:
            errors['finance_kind'] = '请选择借款、费用报销或付款申请。'
        elif kind != OaTemplate.Kind.FINANCE and finance_kind:
            errors['finance_kind'] = '仅财务模板可设置财务业务类型。'
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class ApplicationInput(serializers.Serializer):
    template = serializers.IntegerField(required=False, min_value=1)
    instance = serializers.IntegerField(required=False, min_value=1)
    title = serializers.CharField(required=False, max_length=160)
    form_data = serializers.DictField(default=dict)
    picks = serializers.DictField(default=dict)
    finance = serializers.DictField(required=False)
    equipment = serializers.DictField(required=False)


def application_payload(request):
    form = ApplicationInput(data=request.data)
    form.is_valid(raise_exception=True)
    return form.validated_data


class Templates(APIView):
    available = False

    def get(self, request):
        templates = OaTemplate.objects.select_related('category', 'current_version').order_by('category__sort', 'name')
        if self.available:
            templates = templates.filter(enabled=True, category__enabled=True).exclude(kind=OaTemplate.Kind.ERP)
            return success([template_row(item) for item in templates if engine.can_start(item, request.user)])
        require_admin(request.user)
        return success([template_row(item, True) for item in templates])

    def post(self, request):
        require_admin(request.user)
        data = TemplateInput(data=request.data)
        data.is_valid(raise_exception=True)
        return success(template_row(data.save(creator=request.user), True))


class Template(APIView):
    def get(self, request, pk):
        item = get_object_or_404(OaTemplate, pk=pk)
        manager = engine.admin(request.user)
        if not manager and (item.kind == OaTemplate.Kind.ERP or not engine.can_start(item, request.user)):
            raise PermissionDenied('该模板不可发起。')
        return success(template_row(item, manager))

    @transaction.atomic
    def put(self, request, pk):
        require_admin(request.user)
        item = get_object_or_404(OaTemplate.objects.select_for_update(), pk=pk)
        data = TemplateInput(item, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        if item.current_version_id and any(key in data.validated_data and data.validated_data[key] != getattr(item, key)
                                           for key in ('kind', 'biz_entity', 'finance_kind')):
            raise ValidationError('发布后请保留已建立的业务类型。')
        return success(template_row(data.save(modifier=request.user), True))


class TemplateActions(APIView):
    def get(self, request, pk):
        require_admin(request.user)
        item = get_object_or_404(OaTemplate, pk=pk)
        return success([serialize_version(version) for version in item.versions.all()])

    @transaction.atomic
    def post(self, request, pk, action):
        require_admin(request.user)
        item = get_object_or_404(OaTemplate.objects.select_for_update(), pk=pk)
        extra_fields = []
        financial_fields = []
        if item.kind == OaTemplate.Kind.ERP:
            from plugins.erp_base.numbering import lock_model
            from .erp_bridge import condition_fields, document_model
            lock_model(document_model(item.biz_entity))
            extra_fields = condition_fields(item.biz_entity)
        elif item.kind == OaTemplate.Kind.FINANCE:
            from .finance_bridge import FINANCE_KINDS
            if item.finance_kind not in FINANCE_KINDS:
                raise ValidationError('请选择借款、费用报销或付款申请。')
            extra_fields = ['amount']
            financial_fields = ['lines'] if item.finance_kind != 'loan' else []
        elif item.kind == OaTemplate.Kind.EQUIPMENT:
            extra_fields = ['amount']
        if action == 'publish':
            draft = item.draft
            schema, flow = draft.get('form_schema', []), draft.get('flow_json', {})
            if item.kind == OaTemplate.Kind.ERP and (schema or any(node.get('editable_fields') for node in workflow.nodes(flow))):
                raise ValidationError('ERP 审批使用原单字段。')
            workflow.validate_config(schema, flow, extra_fields=extra_fields, financial_fields=financial_fields)
            last = item.versions.first()
            item.current_version = OaTemplateVersion.objects.create(
                template=item, version=(last.version + 1 if last else 1), form_schema=schema, flow_json=flow,
                settings=draft.get('settings', {}), published_by=request.user,
            )
            if item.kind != OaTemplate.Kind.ERP:
                item.enabled = True
        elif action == 'enable':
            if not item.current_version_id:
                raise ValidationError('请先发布模板。')
            if item.kind == OaTemplate.Kind.ERP and OaTemplate.objects.filter(
                    biz_entity=item.biz_entity, kind=item.kind, enabled=True).exclude(pk=pk).exists():
                raise ValidationError('该单据类型已有启用的审批模板。')
            item.enabled = True
        elif action == 'disable':
            if item.kind == OaTemplate.Kind.ERP and item.instances.filter(status='running').exists():
                raise ValidationError('该绑定仍有进行中的审批。')
            item.enabled = False
        else:
            raise ValidationError('请选择发布、启用或停用。')
        item.save(update_fields=['current_version', 'enabled', 'update_datetime'])
        return success(template_row(item, True))


class Lookup(APIView):
    def get(self, request):
        users = Users.objects.filter(is_active=True).order_by('name', 'pk').prefetch_related('role', 'post__roles')
        people = [{'id': user.pk, 'name': user.name, 'dept_id': user.dept_id,
                   'role_keys': [role['key'] for role in role_sources(user)]} for user in users]
        dictionaries = {}
        for row in Dictionary.objects.filter(is_value=True,status=True,parent__status=True).select_related('parent'):
            dictionaries.setdefault(row.parent.value, []).append({'label':row.label,'value':dictionary_value(row)})
        return success({'users': people, 'roles': list(Role.objects.filter(status=True).values('id','key','name')),
                        'posts': list(Post.objects.filter(status=1).values('id', 'code', 'name')),
                        'depts': list(Dept.objects.filter(status=True).values('id','name','parent_id')),
                        'dictionaries':dictionaries,
                        'categories': list(OaCategory.objects.filter(enabled=True).values('id','name'))})

    def post(self, request):
        require_admin(request.user)
        field = serializers.CharField(max_length=64)
        name = field.run_validation(request.data.get('name'))
        cat, _ = OaCategory.objects.get_or_create(name=name)
        return success({'id': cat.pk, 'name': cat.name})


def todo_instances(query, user):
    assigned = Q(tasks__assignee=user, tasks__status='pending')
    missing = Q(status='running') & ~Q(tasks__status__in=engine.LIVE_TASKS)
    if not engine.admin(user):
        missing &= Q(template__admins=user)
    return query.filter(assigned | missing).distinct()


class Instances(APIView):
    def get(self, request):
        box = request.query_params.get('box', 'mine')
        user, query = request.user, visible(request.user)
        todo = todo_instances(query, user)
        manages_all = engine.admin(user)
        can_manage = manages_all or OaTemplate.objects.filter(admins=user).exists()
        if box == 'handover':
            if not can_manage:
                raise PermissionDenied('无权查看在途交接。')
            if not manages_all:
                query = query.filter(template__admins=user)
            query = query.filter(status='running', tasks__status__in=engine.LIVE_TASKS).distinct()
        elif box == 'todo':
            query = todo
        elif box == 'done':
            query = query.filter(tasks__assignee=user, tasks__acted_at__isnull=False).distinct()
        elif box == 'cc':
            query = query.filter(copies__user=user)
        elif box == 'mine':
            query = query.filter(initiator=user)
        else:
            raise ValidationError('请选择审批列表。')
        if request.query_params.get('status'):
            query = query.filter(status=request.query_params['status'])
        if request.query_params.get('template'):
            query = query.filter(template_id=request.query_params['template'])
        if request.query_params.get('search'):
            text = request.query_params['search']
            query = query.filter(Q(title__icontains=text) | Q(number__icontains=text))
        for name, op in [('from', 'gte'), ('to', 'lte')]:
            if request.query_params.get(name):
                day = serializers.DateField().run_validation(request.query_params[name])
                query = query.filter(**{f'create_datetime__date__{op}': day})
        counts = {'todo': todo.count()}
        pages = Pagination()
        rows = pages.paginate_queryset(query.order_by('-pk'), request)
        return success({'rows': [instance_row(row) for row in rows], 'counts': counts,
                        'total': pages.page.paginator.count, 'can_manage': can_manage})

    def post(self, request):
        return success(instance_row(engine.save_application(request.user, application_payload(request))))


class AttachmentUpload(APIView):
    parser_classes = [MultiPartParser]

    def post(self, request):
        upload = serializers.FileField(max_length=255).run_validation(request.data.get('file'))
        file = attachments.upload_file(validate_attachment_size(upload), request.user)
        return success({'id': file.pk, 'name': file.name})


class InstanceAttachment(APIView):
    def get(self, request, pk, file_id):
        from plugins.erp_finance.attachments import Original, original_response

        item = get_object_or_404(visible(request.user), pk=pk)
        file = get_object_or_404(FileList.objects.filter(oa_references__instance=item).distinct(), pk=file_id)
        original = Original('source', file.pk, file.name, 'oa-file:' + file.url.name, file.size, file.mime_type)
        return original_response(request, original)


class Instance(APIView):
    def get(self, request, pk):
        item = get_object_or_404(visible(request.user), pk=pk)
        item.copies.filter(user=request.user, read_at__isnull=True).update(read_at=timezone.now())
        return success(instance_detail(item, request.user))

    def put(self, request, pk):
        return success(instance_row(engine.save_application(request.user, application_payload(request), pk)))


class Preview(APIView):
    def post(self, request):
        data = application_payload(request)
        template = get_object_or_404(OaTemplate, pk=data.get('template'))
        instance = (get_object_or_404(OaInstance, pk=data['instance'], template=template, initiator=request.user)
                    if 'instance' in data else None)
        return success(engine.preview(template, request.user, data['form_data'], data['picks'], instance,
                                      data.get('finance'), data.get('equipment')))


class InstanceActions(APIView):
    def post(self, request, pk, action):
        if action not in {'submit', 'assign', 'reassign', 'withdraw', 'remind', 'comment'}:
            raise ValidationError('审批操作无效。')
        item = get_object_or_404(visible(request.user), pk=pk)
        if action == 'comment' and not (item.initiator_id == request.user.pk or
                                        item.tasks.filter(assignee=request.user).exists() or
                                        item.copies.filter(user=request.user).exists()):
            raise PermissionDenied('仅审批参与人可评论。')
        item = (engine.submit(pk, request.user) if action == 'submit' else
                engine.instance_action(pk, request.user, action, request.data))
        return success(instance_detail(item, request.user))


class TaskActions(APIView):
    def post(self, request, pk, action):
        if action not in {'approve', 'return', 'reject', 'transfer'}:
            raise ValidationError('审批操作无效。')
        return success(instance_detail(engine.act(pk, request.user, action, request.data), request.user))
