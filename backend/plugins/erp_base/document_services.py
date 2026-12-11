"""整单主从事务；参数类型和页面权限由接口明确处理。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from .business_policies import document_children
from . import source_services
from .source_phase6_save_timing import document_formulas


class DocumentRowError(ValidationError):
    def __init__(self, error, *, child_model=None, **location):
        super().__init__(error)
        self.child_model = child_model
        self.location = location


def write_row(model, data, item, actor, department, *, submitted_index=None):
    values = dict(data, modifier=actor)
    if item is None:
        values.update(creator=actor, dept_belong_id=department)
    values.pop('modifier')
    try:
        return source_services.write(model, values, item, actor, apply_effects=False)
    except ValidationError as error:
        if submitted_index is None:
            raise DocumentRowError(error) from error
        location = {'row_id': item.pk} if item is not None else {'submitted_index': submitted_index}
        raise DocumentRowError(error, child_model=model, **location) from error


@transaction.atomic
@document_formulas()
def save_document(item, actor, head, children):
    model = type(item)
    allowed = document_children(model)
    if set(children) - set(allowed):
        raise ValidationError({'children': '明细类型不属于本表头。'})
    source_services.lock_job_for_write(model)
    for child in children:
        source_services.lock_job_for_write(child)
    item = source_services.lock_chain(item)[-1]
    source_services.editable(source_services.chain(item))
    item = write_row(model, head, item, actor, item.dept_belong_id)
    for child, changes in children.items():
        parent_key = allowed[child]
        for index, change in enumerate(changes['upsert']):
            previous, data = change['instance'], dict(change['data'])
            if parent_key in data:
                raise ValidationError({parent_key: '所属表头由整单保存确定。'})
            if previous is not None:
                previous = child.objects.get(pk=previous.pk, **{parent_key: item})
            else:
                data[parent_key] = item
            write_row(child, data, previous, actor, item.dept_belong_id, submitted_index=index)
        keys = changes['delete']
        if keys:
            rows = child.objects.filter(pk__in=keys, **{parent_key: item})
            if rows.count() != len(set(keys)):
                raise ValidationError({'children': '待删除明细不属于本表头。'})
            source_services.delete(rows,actor,apply_effects=False)
    source_services.finish(source_services.chain(item), actor)
    item.refresh_from_db()
    return item
