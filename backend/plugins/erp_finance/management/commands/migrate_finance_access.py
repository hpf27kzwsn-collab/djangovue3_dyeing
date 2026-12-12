import hashlib
import json
from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from system.models import RoleMenuButtonPermission, Users

from ... import posting
from ...access import access_record, access_value
from ...actions import MANAGE, PREFIX, catalog, required_view
from ...models import AccountBook
from ...permissions_api import log_access, save_access


def legacy_permissions():
    mapping = {(verb, path): code for code, _, verb, path in catalog()[1]
               if code not in {MANAGE, 'finance_settings:view'}}
    groups, unresolved = defaultdict(set), []
    grants = RoleMenuButtonPermission.objects.filter(
        Q(menu_button__api__startswith=PREFIX) | Q(menu_button__api__startswith='/api/system/erp_finance_'),
        data_range=3, role__status=True, role__users__is_active=True, role__users__is_superuser=False,
    ).values_list('role__users__pk', 'menu_button__method', 'menu_button__api').distinct()
    for user, method, path in grants:
        key = mapping.get((method, path))
        if key:
            groups[user].add(key)
        else:
            unresolved.append({'user_id': user, 'method': method, 'path': path})
    return groups, unresolved


class Command(BaseCommand):
    help = 'Compare legacy finance grants and optionally migrate matching grants to the configured book.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--operator')
        parser.add_argument('--reason')
        parser.add_argument('--book', help='非默认业务账套执行迁移时须明确指定账套代码。')

    @transaction.atomic
    def handle(self, *args, **options):
        from ...book_scope import active_code
        code = active_code()
        if options['book'] and options['book'] != code:
            raise CommandError('目标账套与 ERP_FINANCE_BOOK 不一致。')
        if options['apply'] and code != 'GENERAL' and not options['book']:
            raise CommandError('迁移到非默认账套须明确指定 --book。')
        book = AccountBook.objects.get(code=code)
        if options['apply']:
            operator = Users.objects.filter(username=options['operator'], is_active=True, is_superuser=True).first()
            if not operator or not (options['reason'] or '').strip():
                raise CommandError('执行迁移须指定已启用的 ERP 超级管理员和迁移原因。')
            book = posting.lock_book(book.pk)
        record = access_record(book.code)
        state = access_value(record)
        groups, unresolved = legacy_permissions()
        changes = {}
        for user, permissions in sorted(groups.items()):
            key = str(user)
            member = state['members'].get(key)
            if member:
                role = state['roles'][member['role']]
                current = set(role['permissions']) if member['is_active'] else set()
                if current != permissions or role['cash_account_ids'] is not None:
                    unresolved.append({'user_id': user, 'added': sorted(current - permissions),
                                       'missing': sorted(permissions - current), 'cash_scope': role['cash_account_ids']})
                continue
            missing = {required_view(code) for code in permissions if required_view(code)} - permissions
            if missing:
                unresolved.append({'user_id': user, 'missing_query_permissions': sorted(missing)})
                continue
            ordered = sorted(permissions)
            code = 'legacy-' + hashlib.sha256(json.dumps(ordered).encode()).hexdigest()[:16]
            role = {'name': '原财务授权 ' + code[7:], 'permissions': ordered, 'cash_account_ids': None}
            existing = state['roles'].get(code)
            if existing and existing != role:
                unresolved.append({'user_id': user, 'changed_migration_role': code})
                continue
            changes[key] = (code, role)

        self.stdout.write(json.dumps({
            'pending': [{'user_id': int(key), 'permissions': role['permissions']}
                        for key, (_, role) in changes.items()],
            'differences': unresolved,
        }, ensure_ascii=False))
        if not options['apply']:
            return
        if unresolved:
            raise CommandError('旧授权存在差异，请确认后再迁移。')
        for key, (code, role) in changes.items():
            state['roles'].setdefault(code, role)
            member = {'role': code, 'is_active': True}
            state['members'][key] = member
            log_access(book, operator, 'finance_migrate_member', {'key': key, 'value': None},
                       {'key': key, 'value': member, **role}, options['reason'].strip())
        if changes:
            save_access(book, record, state, operator)
        self.stdout.write(f'已承接 {len(changes)} 名用户的原有财务授权。')
