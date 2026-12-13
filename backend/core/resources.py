def resource_options(model):
    return getattr(model._meta.app_config, 'resource_options', {}).get(model.__name__, {})


def relation_columns(model):
    fields = {field.name:field for field in model._meta.fields}
    configured = resource_options(model).get('label_field')
    if configured and configured in fields:
        return [configured]
    if hasattr(model,'SOURCE_FIELDS'):
        # 优先保留业务码和可读名称，单据优先业务单号。
        source = model.SOURCE_FIELDS
        code = next((source[k] for k in ('SheetNo','SheetSeries','JobSheetNo','CheckNo','CustomerID','EmpID',
            'DeptID','StuffID','GrayID','ArticleID','CookID','Code') if k in source),None)
        name = next((source[k] for k in ('ShortName','Name','NameC','DetailCustName','DisplayValue') if k in source),None)
        if code or name:
            return list(dict.fromkeys(k for k in (code,name) if k))
    return [next((k for k in ('name','title','label','username','code') if k in fields),model._meta.pk.name)]


def relation_label(instance,columns=None):
    return ' · '.join(str(getattr(instance,key)) for key in (columns or relation_columns(type(instance)))
                      if getattr(instance,key) not in ('',None))


def relation_scope(request,model):
    from types import SimpleNamespace
    from system.catalog import ENTITIES
    from .permissions import ApiPermission,field_access,scoped_queryset
    fields = relation_columns(model)
    if request.user.is_superuser:
        return fields,None
    entity = next((name for name, target in ENTITIES.items() if target==model),None)
    if not entity:
        return [],None
    scope = SimpleNamespace(user=request.user,method='GET',path=f'/api/system/{entity}/')
    if not ApiPermission().has_permission(scope,None):
        return [],None
    access = field_access(request.user,model)
    keys = [k for k in fields if k==model._meta.pk.name or access.get(k,{}).get('is_query',False)]
    return keys,scoped_queryset(model.objects.all(),scope)
