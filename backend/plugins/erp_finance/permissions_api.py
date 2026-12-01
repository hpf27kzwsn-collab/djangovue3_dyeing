from copy import deepcopy

from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from application.plugins import FINANCE_ACCESS_PREFIX
from core.responses import success
from plugins.erp_base.models import BusinessAction
from system.models import SystemConfig, Users

from . import posting
from .access import LOG_ENTITY, FinanceDenied, access_record, access_value, grant_for
from .actions import MANAGE, REFERENCE, catalog, codes, required_view
from .models import CashBankAccount, VoucherRule
from .views import FinanceView, reference, validated


class Reason(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class RoleInput(Reason):
    code = serializers.SlugField(max_length=64, required=False)
    name = serializers.CharField(max_length=80)
    permissions = serializers.ListField(child=serializers.CharField(max_length=100), max_length=200)
    cash_account_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_null=True, default=list)

    def validate_permissions(self, permissions):
        allowed = set(permissions)
        if allowed - codes():
            raise serializers.ValidationError('包含未登记的财务操作。')
        if any(required_view(code) not in allowed for code in allowed if required_view(code)):
            raise serializers.ValidationError('请同时授予此操作依赖的查询权限。')
        return sorted(allowed)


class MemberInput(Reason):
    role = serializers.SlugField(max_length=64)
    is_active = serializers.BooleanField(default=True)


def account_options(book, ids=None):
    accounts = CashBankAccount.objects.filter(book=book).order_by('code')
    if ids is not None:
        accounts = accounts.filter(pk__in=ids)
    return list(accounts.values('id', 'code', 'name'))


def effective_manager(state):
    members = state['members']
    ids = [
        int(key) for key, member in members.items()
        if member['is_active'] and MANAGE in state['roles'][member['role']]['permissions']
    ]
    return Users.objects.filter(pk__in=ids, is_active=True, is_superuser=False).exists()


def save_access(book, record, state, actor):
    if record is None:
        SystemConfig.objects.create(key=FINANCE_ACCESS_PREFIX + book.code, title='财务账套权限',
                                    status=False, value=state, creator=actor, modifier=actor)
    else:
        record.value, record.modifier = state, actor
        record.save(update_fields=['value', 'modifier', 'update_datetime'])


def log_access(book, actor, action, before, after, reason):
    BusinessAction.objects.create(
        entity=LOG_ENTITY, object_id=book.pk, action=action, before=before, after=after, reason=reason,
        creator=actor, modifier=actor, dept_belong_id=actor.dept_id,
    )


@transaction.atomic
def change_access(book_id, actor, collection, key, data, *, delete=False, create=False):
    book = posting.lock_book(book_id)
    record = access_record(book.code)
    before_state = access_value(record)
    grant = grant_for(actor, before_state)
    if not grant or not grant.allows(MANAGE):
        raise FinanceDenied('当前用户没有管理账套权限的授权。')
    state = deepcopy(before_state)
    entries = state[collection]
    before = entries.get(key)
    if collection == 'roles':
        if create and before is not None:
            raise serializers.ValidationError('角色编码已存在。')
        if not create and before is None:
            raise serializers.ValidationError('该财务角色不存在。')
        if delete:
            if any(member['role'] == key for member in state['members'].values()):
                raise serializers.ValidationError('该角色仍有成员使用。')
            del entries[key]
        else:
            if data['cash_account_ids'] is not None:
                ids = sorted(set(data['cash_account_ids']))
                if CashBankAccount.objects.filter(book=book, pk__in=ids).count() != len(ids):
                    raise serializers.ValidationError('请选择本账套内的资金账户。')
                data['cash_account_ids'] = ids
            entries[key] = {field: data[field] for field in ('name', 'permissions', 'cash_account_ids')}
    else:
        target = get_object_or_404(Users, pk=key)
        if data['is_active'] and (not target.is_active or target.is_superuser):
            raise serializers.ValidationError('请选择已启用的普通 ERP 用户。')
        if data['role'] not in state['roles']:
            raise serializers.ValidationError('该财务角色不存在。')
        entries[key] = {'role': data['role'], 'is_active': data['is_active']}

    after = entries.get(key)
    if before != after:
        if not actor.is_superuser and not effective_manager(state):
            raise serializers.ValidationError('请保留至少一名有效的普通财务权限管理员。')
        save_access(book, record, state, actor)
        log_access(book, actor, 'finance_' + collection, {'key': key, 'value': before},
                   {'key': key, 'value': after}, data['reason'])
    return after


def templates(actions):
    reads = {code for code, _, method, _ in actions if method == 0 and code != MANAGE}
    cashier = {
        REFERENCE, 'finance_cashbook:accounts', 'finance_cashbook:entries', 'finance_cashbook:add-entry',
        'finance_cash-journal:query', 'finance_bank-journal:query', 'finance_cash-reconcile:query',
    }
    return [
        {'name': name, 'permissions': sorted(permissions), 'cash_account_ids': cash}
        for name, permissions, cash in (
            ('财务主管', {MANAGE} | {code for code, *_ in actions if code.startswith('finance_settings:')}, []),
            ('总账会计', reads | {'finance_vouchers:create', 'finance_vouchers:update', 'finance_period_end:profit'}, None),
            ('审核会计', reads | {'finance_vouchers:audit', 'finance_vouchers:unaudit'}, None),
            ('出纳', cashier, []),
            ('只读审计', reads, None),
        )
    ]


class AutoVoucherInput(serializers.Serializer):
    auto_voucher = serializers.BooleanField()


class Settings(FinanceView):
    def get(self, request):
        book = self.book()
        grant = request.finance_grant
        data = reference(book, grant)
        data['book']['auto_voucher'] = book.auto_voucher
        data['cash_accounts'] = account_options(book, grant.cash_ids)
        data['rules'] = [] if grant.cash_only() else list(
            VoucherRule.objects.filter(book=book, enabled=True).order_by('code').values('code', 'name')
        )
        return success(data)

    @transaction.atomic
    def put(self, request):
        value = validated(AutoVoucherInput, request.data)['auto_voucher']
        book = posting.lock_book(self.book().pk)
        if book.auto_voucher != value:
            before = book.auto_voucher
            book.auto_voucher = value
            book.save(update_fields=['auto_voucher', 'update_datetime'])
            log_access(book, request.user, 'auto_voucher', {'auto_voucher': before}, {'auto_voucher': value}, '')
        return success({'auto_voucher': book.auto_voucher})


class Roles(FinanceView):
    def get(self, request):
        book = self.book()
        value = access_value(access_record(book.code))
        pages, actions = catalog()
        groups = {key: page[0] for key, page in pages.items()}
        return success({
            'roles': [{'code': code, **role} for code, role in sorted(value['roles'].items())],
            'actions': [{'code': code, 'name': name, 'group': groups[code.partition(':')[0]]}
                        for code, name, _, _ in actions],
            'templates': templates(actions),
            'cash_accounts': account_options(book),
        })

    def post(self, request):
        data = validated(RoleInput, request.data)
        if 'code' not in data:
            raise serializers.ValidationError({'code': '请填写角色编码。'})
        return success(change_access(self.book().pk, request.user, 'roles', data.pop('code'), data, create=True))

    def put(self, request, code):
        return success(change_access(self.book().pk, request.user, 'roles', code, validated(RoleInput, request.data)))

    def delete(self, request, code):
        return success(change_access(self.book().pk, request.user, 'roles', code, validated(Reason, request.data), delete=True))


class Members(FinanceView):
    def get(self, request):
        members = access_value(access_record(self.book().code))['members']
        users = Users.objects.order_by('username')
        if search := request.query_params.get('search', '').strip():
            candidates = users.filter(is_active=True, is_superuser=False).filter(
                Q(username__icontains=search) | Q(name__icontains=search),
            )
            return success(list(candidates.values('id', 'name', 'username', 'dept__name')[:30]))
        return success([
            {**user, **members[str(user['id'])]}
            for user in users.filter(pk__in=[int(key) for key in members]).values(
                'id', 'name', 'username', 'dept__name', user_active=F('is_active'),
            )
        ])

    def put(self, request, pk):
        return success(change_access(self.book().pk, request.user, 'members', str(pk), validated(MemberInput, request.data)))
