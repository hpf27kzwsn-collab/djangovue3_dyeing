from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from plugins.erp_base.source_sequences import SourceIdentitySequence
from system.roles import effective_roles
from . import attachments, forms, notify, workflow
from .models import OaActionLog, OaAttachment, OaCc, OaInstance, OaTask, OaTemplate

Status = OaInstance.Status
LIVE_TASKS = ('pending', 'waiting')


def admin(user):
    return user.is_superuser or effective_roles(user).filter(key='oa_admin').exists()


def template_admin(template, user):
    return admin(user) or template.admins.filter(pk=user.pk).exists()


def can_start(template, user):
    if not template.enabled or not template.current_version_id:
        return False
    restricted = template.initiator_roles.exists() or template.initiator_depts.exists()
    return (not restricted or user.is_superuser or
            template.initiator_roles.filter(pk__in=effective_roles(user)).exists() or
            template.initiator_depts.filter(pk=user.dept_id).exists())


def require_initiator(instance, user):
    if instance.initiator_id != user.pk:
        raise PermissionDenied('只有发起人可以操作。')


def log(instance, action, actor=None, task=None, comment='', **detail):
    return OaActionLog.objects.create(instance=instance, action=action, actor=actor, task=task,
                                      comment=comment, detail=detail)


def locked_instance(pk):
    instance = get_object_or_404(OaInstance, pk=pk)
    if instance.biz_entity:
        from .erp_bridge import lock_business
        lock_business(instance)
    return OaInstance.objects.select_for_update().get(pk=pk)


def node_map(version):
    return {node['key']: node for node in workflow.nodes(version.flow_json) if 'key' in node}


def current_node(instance):
    return node_map(instance.version)[instance.route[instance.current_index]]


def new_number():
    month = timezone.localdate().strftime('%Y%m')
    record, _ = SourceIdentitySequence.objects.get_or_create(namespace='erp_oa.OaInstance:' + month)
    record = SourceIdentitySequence.objects.select_for_update().get(pk=record.pk)
    record.last_number += 1
    record.save(update_fields=['last_number', 'update_datetime'])
    return f'OA-{month}-{record.last_number:04d}'


def normalize_picks(version, picks):
    if not isinstance(picks, dict):
        raise ValidationError('自选审批人配置无效。')
    result = {}
    for key, node in node_map(version).items():
        if node['settype'] == 'initiator_pick' and key in picks:
            selected = picks[key]
            if not isinstance(selected, list) or any(type(pk) is not int for pk in selected):
                raise ValidationError('请选择有效的审批人。')
            result[key] = list(dict.fromkeys(selected))
            if workflow.candidate_users(node).filter(pk__in=result[key]).count() != len(result[key]):
                raise ValidationError('自选审批人超出节点允许范围。')
    return result


def write_form(instance, data, picks, actor, submitting=False):
    schema = instance.version.form_schema
    instance.form_data = forms.clean_data(schema, data, actor, submitting, instance=instance)
    selected = normalize_picks(instance.version, picks)
    if selected:
        instance.form_data['_picks'] = selected
    amount_field = next((field['key'] for field in schema if field.get('amount')), '')
    instance.amount = instance.form_data.get(amount_field)
    instance.save(update_fields=['form_data', 'amount', 'update_datetime'])
    instance.attachments.exclude(field_key='@comment').delete()
    OaAttachment.objects.bulk_create([
        OaAttachment(instance=instance, field_key=field, file_id=file_id)
        for field, file_id in set(forms.attachment_ids(schema, instance.form_data))
    ])


@transaction.atomic
def save_application(actor, payload, pk=None):
    if pk is not None:
        instance = locked_instance(pk)
        require_initiator(instance, actor)
        if instance.status not in (Status.DRAFT, Status.RETURNED) or instance.biz_entity:
            raise ValidationError('当前单据不可修改。')
    else:
        template = get_object_or_404(OaTemplate, pk=payload.get('template'))
        if template.kind == OaTemplate.Kind.ERP or not can_start(template, actor):
            raise PermissionDenied('该模板不可发起。')
        instance = OaInstance.objects.create(template=template, version=template.current_version,
                                             title=template.name, initiator=actor, initiator_dept=actor.dept,
                                             creator=actor, dept_belong=actor.dept)
    title = payload.get('title', instance.title).strip()
    if not title or len(title) > 160:
        raise ValidationError('标题须为 1 至 160 字。')
    instance.title = title
    instance.save(update_fields=['title'])
    write_form(instance, payload.get('form_data', {}), payload.get('picks', {}), actor)
    if instance.template.kind == OaTemplate.Kind.FINANCE:
        from . import finance_bridge
        finance_bridge.save_request(instance, payload.get('finance', {}))
    elif instance.template.kind == OaTemplate.Kind.EQUIPMENT:
        from .equipment import purchase
        purchase(payload.get('equipment'), instance)
    return instance


def preview(template, actor, data, picks, instance=None, finance=None, equipment=None):
    if template.kind == OaTemplate.Kind.ERP or not can_start(template, actor):
        raise PermissionDenied('该模板不可发起。')
    version = instance.version if instance else template.current_version
    clean = forms.clean_data(version.form_schema, data, actor, instance=instance)
    values = forms.condition_values(version.form_schema, clean, actor)
    if template.kind == OaTemplate.Kind.FINANCE:
        from .finance_bridge import preview_amount
        values['amount'] = str(preview_amount(template.finance_kind, finance or {}))
    elif template.kind == OaTemplate.Kind.EQUIPMENT:
        from .equipment import purchase
        values['amount'] = str(purchase(equipment))
    keys = workflow.route(version.flow_json, values)
    config = node_map(version)
    picks = normalize_picks(version, picks)
    result = []
    for key in keys:
        node = config[key]
        ids = workflow.resolve(node, actor, actor.dept_id, clean, picks)
        names = dict(workflow.active_users().filter(pk__in=ids).values_list('id', 'name'))
        result.append({'key': key, 'name': node['nodeName'], 'type': node['type'],
                       'users': [{'id': pk, 'name': names[pk]} for pk in ids]})
    return result


def start(instance, actor, values):
    instance.number = instance.number or new_number()
    instance.route = workflow.route(instance.version.flow_json, values)
    instance.current_index = 0
    instance.status = Status.RUNNING
    instance.submitted_at = timezone.now()
    instance.finished_at = None
    instance.save()
    log(instance, 'submitted', actor, values=values, route=instance.route)
    advance(instance, actor)


@transaction.atomic
def submit(pk, actor):
    instance = locked_instance(pk)
    require_initiator(instance, actor)
    if instance.biz_entity:
        raise ValidationError('请在 ERP 单据页面提交。')
    if instance.status not in (Status.DRAFT, Status.RETURNED) or not can_start(instance.template, actor):
        raise ValidationError('当前申请不可提交。')
    write_form(instance, instance.form_data, instance.form_data.get('_picks', {}), actor, submitting=True)
    values = forms.condition_values(instance.version.form_schema, instance.form_data, actor)
    if instance.template.kind == OaTemplate.Kind.FINANCE:
        from . import finance_bridge
        finance_bridge.submit(instance)
        values['amount'] = str(instance.amount)
    elif instance.template.kind == OaTemplate.Kind.EQUIPMENT:
        from .equipment import total
        instance.amount = total(instance.equipment.lines.values('price','quantity','tax'))
        values['amount'] = str(instance.amount)
    start(instance, actor, values)
    return instance


def finish(instance, state, actor, comment=''):
    instance.tasks.filter(status__in=LIVE_TASKS).update(status='canceled')
    if state == Status.APPROVED and instance.biz_entity:
        from .erp_bridge import finalize
        finalize(instance, actor)
    if instance.template.kind == OaTemplate.Kind.FINANCE:
        from . import finance_bridge
        finance_bridge.finish(instance, state, actor)
    instance.status = state
    instance.finished_at = timezone.now() if state != Status.RETURNED else None
    instance.save(update_fields=['status', 'finished_at', 'pay_status', 'update_datetime'])
    log(instance, state, actor, comment=comment)
    notify.send(instance, [instance.initiator_id], instance.get_status_display(), actor)


def activate(instance, node, people, actor):
    mode = 'seq' if node['settype'] == 'supervisor_chain' else node.get('mode', 'or')
    tasks = OaTask.objects.bulk_create([
        OaTask(instance=instance, node_key=node['key'], node_index=instance.current_index,
               assignee_id=person, seq=seq, status='waiting' if mode == 'seq' and seq else 'pending')
        for seq, person in enumerate(people)
    ])
    log(instance, 'assigned', actor, index=instance.current_index, people=people)
    notify.send(instance, [task.assignee_id for task in tasks if task.status == 'pending'], '待办理', actor)


def last_approval(instance, before_index=None):
    events = instance.actions.filter(action='node_completed', create_datetime__gte=instance.submitted_at).order_by('-id')
    if before_index is not None:
        events = events.filter(detail__index__lt=before_index)
    return events.first()


def auto_approve(instance, node, people):
    if (instance.template.kind != OaTemplate.Kind.FORM or node['type'] != 1 or
            len(people) != 1 or node.get('mode', 'or') != 'or' or node['settype'] == 'supervisor_chain'):
        return False
    config = instance.version.settings
    if config.get('auto_pass_initiator') and people == [instance.initiator_id]:
        return 'initiator'
    previous = last_approval(instance, instance.current_index)
    if config.get('dedupe_adjacent') and previous and previous.detail.get('people') == people:
        return 'adjacent'
    return False


def advance(instance, actor, returning=False):
    definitions = node_map(instance.version)
    while instance.current_index < len(instance.route):
        index = instance.current_index
        node = definitions[instance.route[index]]
        people = workflow.resolve(node, instance.initiator, instance.initiator_dept_id,
                                  instance.form_data, instance.form_data.get('_picks', {}))
        if node['type'] == 2:
            copied = []
            for person in people:
                _, added = OaCc.objects.get_or_create(instance=instance, node_key=node['key'], user_id=person)
                if added:
                    copied.append(person)
            log(instance, 'copied', actor, index=index, people=copied)
            notify.send(instance, copied, '抄送', actor)
        elif not people:
            log(instance, 'unassigned', index=index, node=node['key'])
            notify.send(instance, instance.template.admins.filter(is_active=True).values_list('pk', flat=True),
                        '请指定审批人', actor)
            return
        else:
            reason = False if returning else auto_approve(instance, node, people)
            if not reason:
                activate(instance, node, people, actor)
                return
            log(instance, 'auto_approved', index=index, people=people, reason=reason)
        instance.current_index += 1
        instance.save(update_fields=['current_index', 'update_datetime'])
    finish(instance, Status.APPROVED, actor)


@transaction.atomic
def act(task_id, actor, action, payload):
    reference = get_object_or_404(OaTask, pk=task_id, assignee=actor)
    instance = locked_instance(reference.instance_id)
    task = instance.tasks.get(pk=task_id)
    if task.status != 'pending' or instance.status != Status.RUNNING or task.node_index != instance.current_index:
        raise ValidationError('任务已处理。')
    node = current_node(instance)
    note = payload.get('comment', '').strip()
    if action in ('reject', 'return') and not note:
        raise ValidationError('请填写处理意见。')
    if action == 'transfer':
        target = get_object_or_404(workflow.active_users().exclude(pk__in=[actor.pk, instance.initiator_id]), pk=payload.get('user'))
        if instance.tasks.filter(node_index=task.node_index, status__in=LIVE_TASKS, assignee=target).exists():
            raise ValidationError('该人员已有当前节点的任务。')
        replacement = OaTask.objects.create(instance=instance, node_key=task.node_key, node_index=task.node_index,
                                            assignee=target, origin_assignee=task.origin_assignee or actor, seq=task.seq)
        notify.send(instance, [target.pk], '转交待办', actor)
        log(instance, 'transferred', actor, task, note, to=target.pk, replacement=replacement.pk)
    previous = None
    if action == 'return' and payload.get('target') == 'previous':
        previous = last_approval(instance, instance.current_index)
        if previous is None:
            raise ValidationError('当前节点可退回发起人。')
    if action == 'approve':
        apply_task_fields(instance, node, actor, task, payload.get('fields', {}))
    task.status = {'approve': 'approved', 'reject': 'rejected', 'return': 'returned', 'transfer': 'transferred'}[action]
    task.comment = note
    task.acted_at = timezone.now()
    task.save(update_fields=['status', 'comment', 'acted_at', 'update_datetime'])
    if action != 'transfer':
        log(instance, task.status, actor, task, note)
    if action == 'reject':
        finish(instance, Status.TERMINATED, actor, note)
    elif action == 'return':
        if previous is None:
            finish(instance, Status.RETURNED, actor, note)
        else:
            instance.tasks.filter(status__in=LIVE_TASKS).update(status='canceled')
            instance.current_index = previous.detail['index']
            instance.save(update_fields=['current_index', 'update_datetime'])
            log(instance, 'returned_previous', actor, task, note, index=instance.current_index)
            advance(instance, actor, returning=True)
    elif action == 'approve':
        complete_task(instance, node, actor)
    return instance


def apply_task_fields(instance, node, actor, task, values):
    allowed = node.get('editable_fields', [])
    if not values:
        return
    if 'lines' in values and 'lines' in allowed and instance.template.kind == OaTemplate.Kind.FINANCE:
        from . import finance_bridge
        finance_bridge.edit_lines(instance, actor, task, values['lines'])
        values = {key: value for key, value in values.items() if key != 'lines'}
    if not values:
        return
    schema = [field for field in instance.version.form_schema if field['key'] in allowed]
    if set(values) - {field['key'] for field in schema}:
        raise ValidationError('提交了当前节点不可修改的字段。')
    clean = forms.clean_data(schema, values, actor, instance=instance)
    before = {key: instance.form_data.get(key) for key in values}
    instance.form_data.update({key: clean.get(key) for key in values})
    instance.save(update_fields=['form_data', 'update_datetime'])
    for key in values:
        instance.attachments.filter(Q(field_key=key) | Q(field_key__startswith=key + '.')).delete()
    OaAttachment.objects.bulk_create([OaAttachment(instance=instance, file_id=file_id, field_key=key)
                                     for key, file_id in set(forms.attachment_ids(schema, clean))])
    log(instance, 'fields_edited', actor, task, before=before, after={key: clean.get(key) for key in values})


def complete_task(instance, node, actor):
    mode = 'seq' if node['settype'] == 'supervisor_chain' else node.get('mode', 'or')
    current = instance.tasks.filter(node_index=instance.current_index)
    outstanding = current.filter(status__in=LIVE_TASKS)
    if mode == 'seq':
        following = outstanding.filter(status='waiting').order_by('seq').first()
        if following:
            following.status = 'pending'
            following.save(update_fields=['status', 'update_datetime'])
            notify.send(instance, [following.assignee_id], '待办理', actor)
            return
    elif mode == 'and' and outstanding.exists():
        return
    people = list(outstanding.values_list('assignee_id', flat=True))
    completed = current.filter(status='approved').order_by('-acted_at', '-pk').first()
    outstanding.update(status='canceled')
    if node['type'] == 1:
        log(instance, 'node_completed', actor, index=instance.current_index,
            people=[completed.assignee_id] if mode == 'or' and not people else [])
    instance.current_index += 1
    instance.save(update_fields=['current_index', 'update_datetime'])
    advance(instance, actor)


@transaction.atomic
def instance_action(pk, actor, action, payload):
    instance = locked_instance(pk)
    if action == 'reassign':
        if not template_admin(instance.template, actor):
            raise PermissionDenied('无权转交此流程的任务。')
        if instance.status != Status.RUNNING:
            raise ValidationError('仅审批中的任务可转交。')
        live = instance.tasks.filter(node_index=instance.current_index, status__in=LIVE_TASKS)
        task = get_object_or_404(live.select_related('assignee'), pk=payload.get('task'))
        target = get_object_or_404(workflow.active_users(), pk=payload.get('user'))
        if target.pk == instance.initiator_id or live.filter(assignee=target).exists():
            raise ValidationError('不能转给发起人或本节点已有任务的人员。')
        replacement = instance.tasks.create(
            node_key=task.node_key, node_index=task.node_index, seq=task.seq, status=task.status,
            assignee=target, origin_assignee_id=task.origin_assignee_id or task.assignee_id)
        task.status = 'transferred'
        task.save(update_fields=['status', 'update_datetime'])
        log(instance, 'reassigned', actor, task, payload.get('comment', '').strip(),
            previous=task.assignee_id, to=target.pk, previous_name=str(task.assignee),
            new_name=str(target), replacement=replacement.pk)
        if replacement.status == 'pending':
            notify.send(instance, [target.pk], '转交待办', actor)
    elif action == 'assign':
        if not template_admin(instance.template, actor):
            raise PermissionDenied('只有模板管理员可以指定处理人。')
        if instance.status != Status.RUNNING or instance.tasks.filter(status__in=LIVE_TASKS).exists():
            raise ValidationError('仅缺少有效处理人的节点可以指定。')
        node = current_node(instance)
        people = list(workflow.candidate_users(node).filter(pk__in=payload.get('users', [])).order_by('pk').values_list('pk', flat=True))
        if not people:
            raise ValidationError('请选择有效的处理人。')
        activate(instance, node, people, actor)
    elif action == 'comment':
        note = payload.get('comment', '').strip()
        if not note:
            raise ValidationError('请填写评论。')
        keys = attachments.reference_ids(payload.get('attachments', []), actor, instance)
        for key in keys:
            OaAttachment.objects.get_or_create(instance=instance, field_key='@comment', file_id=key)
        log(instance, 'comment', actor, comment=note, attachments=keys)
    else:
        require_initiator(instance, actor)
        if action == 'withdraw':
            untouched = instance.version.settings.get('withdraw_policy') == 'untouched'
            if instance.status not in (Status.RUNNING, Status.RETURNED) or (untouched and
                    instance.tasks.filter(acted_at__gte=instance.submitted_at).exists()):
                raise ValidationError('当前审批不能撤回。')
            finish(instance, Status.WITHDRAWN, actor)
        elif action == 'remind':
            if instance.status != Status.RUNNING:
                raise ValidationError('只有进行中的审批可以催办。')
            now = timezone.now()
            tasks = instance.tasks.filter(status='pending').exclude(reminded_at__gt=now-timedelta(minutes=30))
            people = list(tasks.values_list('assignee_id', flat=True))
            if not people:
                raise ValidationError('当前没有可催办的待办任务。')
            tasks.update(reminded_at=now)
            log(instance, 'reminded', actor, people=people)
            notify.send(instance, people, '审批催办', actor)
    return instance
