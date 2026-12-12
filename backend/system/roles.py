"""账号手工授权与当前任岗授权。"""
from django.db.models import Q

from .models import Role, Users


def effective_roles(user):
    return Role.objects.filter(
        Q(users=user) | Q(posts__users=user, posts__status=1), status=True,
    ).distinct()


def users_for_roles(roles):
    active = roles.filter(status=True)
    return Users.objects.filter(
        Q(role__in=active) | Q(post__roles__in=active, post__status=1), is_active=True,
    ).distinct()


def role_sources(user):
    """列表调用方预取 role 和 post__roles。"""
    sources = {}

    def add(role, post=None):
        if role.status:
            item = sources.setdefault(role.pk, {
                'id': role.pk, 'name': role.name, 'key': role.key, 'manual': False, 'posts': [],
            })
            if post:
                item['posts'].append(post.name)
            else:
                item['manual'] = True

    for role in user.role.all():
        add(role)
    for post in user.post.all():
        if post.status == 1:
            for role in post.roles.all():
                add(role, post)
    return list(sources.values())
