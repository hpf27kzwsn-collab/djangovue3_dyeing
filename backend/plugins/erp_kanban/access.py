from types import SimpleNamespace

from django.db.models import Q
from rest_framework.exceptions import PermissionDenied

from core.permissions import ApiPermission, field_access, grants
from system.models import Dept

DEPARTMENT = '08'
WORKSHOP = '染纱车间'


def authorize_workshop(request):
    if request.user.is_superuser:
        return
    permissions = grants(request)
    if any(grant.data_range == 3 for grant in permissions):
        return
    departments = Dept.objects.filter(status=True)
    department = departments.filter(key=DEPARTMENT).first()
    if department is None:
        matches = list(departments.filter(name=WORKSHOP)[:2])
        department = matches[0] if len(matches) == 1 else None
    if department is not None:
        user_department = request.user.dept_id
        ancestor = department
        ancestors = {ancestor.pk}
        while ancestor.parent_id and ancestor.parent_id not in ancestors:
            ancestor = ancestor.parent
            ancestors.add(ancestor.pk)
        for grant in permissions:
            if grant.data_range == 1 and user_department in ancestors:
                return
            if grant.data_range == 2 and user_department == department.pk:
                return
            if grant.data_range == 4 and any(dept.pk == department.pk for dept in grant.dept.all()):
                return
    raise PermissionDenied('没有染纱车间看板的数据权限。')


def source_fields(user, model, required, optional=(), *, allow_missing=False):
    if user.is_superuser:
        return (*required, *optional)
    source = SimpleNamespace(
        user=user, method='GET', path='/api/system/' + model._meta.label_lower.replace('.', '_') + '/',
    )
    access = field_access(user, model)
    granted = {name for name, rights in access.items() if rights['is_query']}
    if not ApiPermission().has_permission(source, None) or set(required) - granted - {'id'}:
        if allow_missing:
            return ()
        raise PermissionDenied(f'缺少{model._meta.verbose_name}的来源查询或字段权限。')
    return (*required, *(name for name in optional if name in granted))


def dye_machines(model):
    return model.objects.filter(
        Q(old_dept_id=DEPARTMENT) | Q(old_dept_id='') | Q(old_dept_id__isnull=True),
        old_station_id='06',
    )
