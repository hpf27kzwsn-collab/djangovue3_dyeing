from operator import eq, ge, gt, le, lt, ne

from django.core.exceptions import ValidationError

from system.models import Dept, Post, Role, Users
from system.roles import users_for_roles

from .forms import decimal_value, schema_fields

OPERATORS = {'eq': eq, 'ne': ne, 'gt': gt, 'gte': ge, 'lt': lt, 'lte': le}
REFERENCES = {'user', 'role', 'post', 'dept_leader', 'supervisor_chain', 'initiator_pick', 'initiator', 'form_user'}
MODES = {'or', 'and', 'seq'}


def children(node):
    if node.get('type') == 4:
        for branch in node['conditionNodes']:
            if branch.get('childNode'):
                yield branch['childNode']
    if node.get('childNode'):
        yield node['childNode']


def nodes(root):
    yield root
    for child in children(root):
        yield from nodes(child)


def every_path_approves(node):
    if not node:
        return False
    if node['type'] == 1 or every_path_approves(node.get('childNode')):
        return True
    return node['type'] == 4 and all(every_path_approves(branch.get('childNode')) for branch in node['conditionNodes'])


def validate_config(schema, root, extra_fields=(), financial_fields=()):
    fields = schema_fields(schema)
    keys = set()
    conditions = {'initiator', 'department', *extra_fields}
    editable = {*fields, *financial_fields}
    for key, item in fields.items():
        if item.get('condition') or item.get('amount'):
            conditions.add(key)
            if item['kind'] == 'daterange':
                conditions.add(key + '_days')
                conditions.add(key + '_hours')

    def validate_node(node, root_node=False):
        if not isinstance(node, dict):
            raise ValidationError('请填写有效的流程节点。')
        kind = node.get('type')
        if kind not in ({0} if root_node else {1, 2, 4, 5}):
            raise ValidationError('请选择有效的节点类型。')
        if kind in (1, 2, 5):
            key = node.get('key', '')
            if not isinstance(key, str) or not key or len(key) > 64 or key in keys or not node.get('nodeName'):
                raise ValidationError('办理节点须有唯一编码及名称。')
            keys.add(key)
            rule = node.get('settype')
            if rule not in REFERENCES or node.get('mode', 'or') not in MODES:
                raise ValidationError('请选择有效的办理人规则及审批方式。')
            if rule == 'post':
                posts = set(node.get('posts', []))
                if not posts or Post.objects.filter(pk__in=posts, status=1).count() != len(posts):
                    raise ValidationError('请为指定岗位节点选择有效岗位。')
            role_keys = node.get('roles', []) if rule != 'post' else []
            if role_keys and Role.objects.filter(key__in=set(role_keys), status=True).count() != len(set(role_keys)):
                raise ValidationError('流程引用了未启用或不存在的角色。')
            user_ids = node.get('users', [])
            if rule == 'user' and (not user_ids or Users.objects.filter(pk__in=set(user_ids), is_active=True).count() != len(set(user_ids))):
                raise ValidationError('请为指定人员节点选择启用账号。')
            if rule == 'role' and not role_keys:
                raise ValidationError('请为角色节点选择角色。')
            if rule in ('dept_leader', 'supervisor_chain') and not 1 <= int(node.get('level', 1)) <= 20:
                raise ValidationError('请输入有效的主管层级。')
            if rule == 'form_user' and fields.get(node.get('field'), {}).get('kind') != 'user':
                raise ValidationError('请选择表单人员字段。')
            for field in node.get('editable_fields', []):
                if field not in editable or field in conditions:
                    raise ValidationError('节点可编辑字段须存在，且不参与提交时的条件判断。')
        if kind == 4:
            branches = node.get('conditionNodes', [])
            if len(branches) < 2 or sum(not branch.get('conditionList') for branch in branches) != 1:
                raise ValidationError('条件分支至少两条，并设置一条兜底。')
            for branch in branches:
                for condition in branch.get('conditionList', []):
                    if condition.get('field') not in conditions or condition.get('op') not in OPERATORS:
                        raise ValidationError('条件使用了未配置的字段或运算符。')
        for child in children(node):
            validate_node(child)

    validate_node(root, True)
    if not every_path_approves(root):
        raise ValidationError('每条审批路径至少要有一个审批节点。')


def condition_matches(condition, values):
    left = values.get(condition['field'])
    right = condition.get('value')
    op = condition['op']
    if left is None or right is None:
        return op == 'eq' and left is right
    try:
        return OPERATORS[op](decimal_value(left), decimal_value(right))
    except ValidationError:
        return OPERATORS[op](str(left), str(right))


def route(root, values):
    if not root:
        return []
    kind = root['type']
    following = route(root.get('childNode'), values)
    if kind == 4:
        branches = sorted(root['conditionNodes'], key=lambda item: item.get('priorityLevel', 0))
        fallback = next(branch for branch in branches if not branch.get('conditionList'))
        chosen = next((branch for branch in branches if branch.get('conditionList') and
                       all(condition_matches(c, values) for c in branch['conditionList'])), fallback)
        return route(chosen.get('childNode'), values) + following
    return ([root['key']] if kind else []) + following


def active_users():
    return Users.objects.filter(is_active=True)


def candidate_users(node):
    users = active_users()
    if node['settype'] != 'post' and node.get('roles'):
        users = users_for_roles(Role.objects.filter(key__in=node['roles']))
    return users


def resolve(node, initiator, department_id, data, picks):
    rule = node['settype']
    users = active_users()
    if rule == 'post':
        return list(users.filter(post__in=node['posts'], post__status=1)
                    .order_by('pk').values_list('pk', flat=True).distinct())
    if rule == 'role':
        return list(candidate_users(node).order_by('pk').values_list('pk', flat=True))
    if rule in ('dept_leader', 'supervisor_chain'):
        leaders = []
        department = Dept.objects.select_related('owner').filter(pk=department_id, status=True).first()
        level = int(node.get('level', 1))
        for _ in range(level):
            if department is None:
                break
            leader = department.owner_id if department.owner_id and department.owner.is_active else None
            leaders.append(leader)
            if rule == 'supervisor_chain' and leader and node.get('roles') and candidate_users(node).filter(pk=leader).exists():
                break
            department = department.parent
        if rule == 'dept_leader':
            return [leaders[-1]] if leaders and len(leaders) == level and leaders[-1] else []
        return list(dict.fromkeys(leader for leader in leaders if leader))
    if rule == 'initiator_pick':
        selected = picks.get(node['key'], [])
        allowed = set(candidate_users(node).filter(pk__in=selected).values_list('pk', flat=True))
        return [key for key in dict.fromkeys(selected) if key in allowed]
    if rule == 'user':
        selected = node.get('users', [])
    elif rule == 'initiator':
        selected = [initiator.pk]
    else:
        selected = [data.get(node.get('field'))]
    allowed = set(users.filter(pk__in=selected).values_list('pk', flat=True))
    return [key for key in dict.fromkeys(selected) if key in allowed]
