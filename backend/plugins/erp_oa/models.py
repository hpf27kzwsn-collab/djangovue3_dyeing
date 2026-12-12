from django.conf import settings
from django.db import models

from core.models import CoreModel

USER = settings.AUTH_USER_MODEL


class OaCategory(CoreModel):
    name = models.CharField('分类', max_length=64, unique=True)
    sort = models.PositiveIntegerField(default=0)
    enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ['sort', 'id']


class OaTemplate(CoreModel):
    class Kind(models.TextChoices):
        FORM = 'form', '独立表单'
        ERP = 'erp_document', 'ERP 单据'
        FINANCE = 'finance', '财务流程'
        EQUIPMENT = 'equipment', '设备采购'

    code = models.SlugField('编码', max_length=48, unique=True)
    name = models.CharField('名称', max_length=100)
    category = models.ForeignKey(OaCategory, on_delete=models.PROTECT)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.FORM)
    enabled = models.BooleanField(default=False)
    biz_entity = models.CharField(max_length=90, blank=True)
    finance_kind = models.CharField(max_length=12, blank=True)
    initiator_roles = models.ManyToManyField('system.Role', blank=True)
    initiator_depts = models.ManyToManyField('system.Dept', blank=True)
    admins = models.ManyToManyField(USER, blank=True, related_name='managed_oa_templates')
    draft = models.JSONField(default=dict)
    current_version = models.ForeignKey('OaTemplateVersion', null=True, blank=True, on_delete=models.PROTECT,
                                        related_name='+')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['biz_entity'], condition=models.Q(kind='erp_document', enabled=True),
                                    name='oa_one_enabled_binding'),
        ]


class OaTemplateVersion(CoreModel):
    template = models.ForeignKey(OaTemplate, on_delete=models.PROTECT, related_name='versions')
    version = models.PositiveIntegerField()
    form_schema = models.JSONField(default=list)
    flow_json = models.JSONField(default=dict)
    settings = models.JSONField(default=dict)
    published_at = models.DateTimeField(auto_now_add=True)
    published_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['template', 'version'], name='oa_template_version_number')]
        ordering = ['-version']


class OaDeptLeader(CoreModel):
    dept = models.OneToOneField('system.Dept', on_delete=models.CASCADE)
    leader = models.ForeignKey(USER, on_delete=models.PROTECT, related_name='oa_departments_led')


class OaInstance(CoreModel):
    class Status(models.TextChoices):
        DRAFT = 'draft', '草稿'
        RUNNING = 'running', '审批中'
        RETURNED = 'returned', '退回发起人'
        APPROVED = 'approved', '已通过'
        WITHDRAWN = 'withdrawn', '已撤回'
        TERMINATED = 'terminated', '已拒绝'

    number = models.CharField(max_length=32, unique=True, null=True, blank=True)
    template = models.ForeignKey(OaTemplate, on_delete=models.PROTECT, related_name='instances')
    version = models.ForeignKey(OaTemplateVersion, on_delete=models.PROTECT)
    title = models.CharField(max_length=160)
    initiator = models.ForeignKey(USER, on_delete=models.PROTECT, related_name='oa_applications')
    initiator_dept = models.ForeignKey('system.Dept', null=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    form_data = models.JSONField(default=dict)
    amount = models.DecimalField(max_digits=18, decimal_places=2, null=True)
    route = models.JSONField(default=list)
    current_index = models.PositiveIntegerField(default=0)
    biz_entity = models.CharField(max_length=90, blank=True)
    biz_object_id = models.PositiveBigIntegerField(null=True)
    biz_number = models.CharField(max_length=100, blank=True)
    submitted_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    pay_status = models.CharField(max_length=10, default='none')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['biz_entity', 'biz_object_id'], condition=models.Q(status='running'),
                                    name='oa_one_running_document'),
        ]
        indexes = [models.Index(fields=['initiator', 'status']), models.Index(fields=['status', 'submitted_at'])]


class OaTask(CoreModel):
    instance = models.ForeignKey(OaInstance, on_delete=models.CASCADE, related_name='tasks')
    node_key = models.CharField(max_length=64)
    node_index = models.PositiveIntegerField()
    assignee = models.ForeignKey(USER, on_delete=models.PROTECT, related_name='oa_tasks')
    origin_assignee = models.ForeignKey(USER, null=True, on_delete=models.PROTECT, related_name='+')
    seq = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=12, default='pending')
    comment = models.TextField(blank=True)
    acted_at = models.DateTimeField(null=True)
    reminded_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=['assignee', 'status'])]
        ordering = ['id']


class OaCc(CoreModel):
    instance = models.ForeignKey(OaInstance, on_delete=models.CASCADE, related_name='copies')
    node_key = models.CharField(max_length=64)
    user = models.ForeignKey(USER, on_delete=models.PROTECT)
    read_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['instance', 'node_key', 'user'], name='oa_cc_recipient')]


class OaActionLog(CoreModel):
    instance = models.ForeignKey(OaInstance, on_delete=models.CASCADE, related_name='actions')
    task = models.ForeignKey(OaTask, null=True, on_delete=models.PROTECT)
    actor = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name='+')
    action = models.CharField(max_length=40)
    comment = models.TextField(blank=True)
    detail = models.JSONField(default=dict)

    class Meta:
        ordering = ['id']


class OaAttachment(CoreModel):
    instance = models.ForeignKey(OaInstance, on_delete=models.CASCADE, related_name='attachments')
    file = models.ForeignKey('system.FileList', on_delete=models.PROTECT, related_name='oa_references')
    field_key = models.CharField(max_length=64)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['instance', 'file', 'field_key'], name='oa_attachment_reference')]


# Django discovers the finance models with the rest of this application.
from . import equipment_models, finance_models  # noqa: E402, F401
