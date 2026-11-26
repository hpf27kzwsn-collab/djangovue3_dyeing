"""新办理明确采用的旧入口；历史未知入口保持未知。"""
from django.db import models
from .models import ErpModel


class SourceDocumentContext(ErpModel):
    entity = models.CharField('业务模型', max_length=100)
    object_id = models.BigIntegerField('业务记录ID')
    entry_name = models.CharField('原业务入口', max_length=100)
    effects = models.JSONField('业务生成及回写对应', default=dict, blank=True)

    class Meta:
        db_table = 'erp_base_sourcedocumentcontext'
        verbose_name = verbose_name_plural = '单据办理入口'
        constraints = [models.UniqueConstraint(fields=['entity', 'object_id'], name='erp_source_document_context_uniq')]


class SourceBusinessParameter(ErpModel):
    name = models.CharField('原业务参数名称', max_length=100, unique=True)
    value = models.TextField('原业务参数值', null=True, blank=True)

    class Meta:
        db_table = 'erp_base_sourcebusinessparameter'
        verbose_name = verbose_name_plural = '原业务参数'


def document_context(item):
    if hasattr(item, '_page_document_context'):
        return item._page_document_context
    return SourceDocumentContext.objects.filter(entity=item._meta.label, object_id=item.pk).first() if item.pk else None


def load_document_contexts(model, items):
    contexts = {
        row.object_id: row for row in SourceDocumentContext.objects.filter(
            entity=model._meta.label, object_id__in=[item.pk for item in items],
        )
    }
    for item in items:
        item._page_document_context = contexts.get(item.pk)
