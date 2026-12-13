from collections import defaultdict
from copy import deepcopy
from decimal import Decimal

from django.apps import apps
from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from core.responses import success

from . import configuration as config, posting, statements
from .integration_models import VoucherRuleLine
from .material_items import ARCHIVE_FIELDS, RULE_ARCHIVES, archive_queryset, archive_records
from .models import Account, AccountingPeriod, AuxCategory, AuxItem, FinanceConfiguration, MaterialArchive
from .source_adapters import source_queryset
from .voucher_rules import PURCHASE_ESTIMATES
from .views import FinanceView, reference, validated


class AccountInput(serializers.ModelSerializer):
    parent_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    aux_category_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False)

    class Meta:
        model = Account
        fields = ('code', 'name', 'parent_id', 'direction', 'is_quantity', 'unit', 'enabled', 'aux_category_ids')


class ItemInput(serializers.ModelSerializer):
    category_id = serializers.IntegerField(min_value=1)
    archive_id = serializers.IntegerField(min_value=1, required=False)

    class Meta:
        model = AuxItem
        fields = ('category_id', 'code', 'name', 'enabled', 'source_archive', 'archive_id')


class AccountSettings(FinanceView):
    @transaction.atomic
    def post(self, request):
        book = posting.lock_book(self.book().pk)
        if isinstance(request.data, list):
            if not request.data:
                raise serializers.ValidationError('请选择包含科目的导入表。')
            for index, row in enumerate(request.data, 2):
                try:
                    self.save(book, request, row=row)
                except serializers.ValidationError as exc:
                    raise serializers.ValidationError({f'第{index}行':exc.detail}) from exc
            return success({'count':len(request.data)})
        return self.save(book, request)

    @transaction.atomic
    def put(self, request, pk):
        book = posting.lock_book(self.book().pk)
        return self.save(book, request, get_object_or_404(Account, book=book, pk=pk))

    def save(self, book, request, account=None, *, row=None):
        if row is not None:
            row = dict(row)
            parent = row.pop('parent_code','')
            if parent:
                row['parent_id'] = Account.objects.filter(book=book,code=parent).values_list('pk',flat=True).first()
                if not row['parent_id']:
                    raise serializers.ValidationError('请在下级之前填写上级科目，或核对上级编码。')
        data = validated(AccountInput, row if row is not None else request.data)
        pool = Account.objects.filter(book=book).exclude(pk=account.pk if account else None)
        parent = pool.filter(pk=data.get('parent_id')).first()
        if data.get('parent_id') and parent is None:
            raise serializers.ValidationError('请选择同账套的上级科目。')
        ancestor = parent
        while account and ancestor:
            if ancestor.pk == account.pk:
                raise serializers.ValidationError('科目不能移到自己的下级。')
            ancestor = ancestor.parent
        if parent and parent.voucherline_set.exists() and (not account or parent.pk != account.parent_id):
            raise serializers.ValidationError('上级已有记账分录，请另设汇总科目。')
        categories = data.get('aux_category_ids', [])
        if AuxCategory.objects.filter(book=book, pk__in=categories).count() != len(categories):
            raise serializers.ValidationError('请选择本账套的核算类别，每类选择一次。')
        if pool.filter(code=data['code']).exists():
            raise serializers.ValidationError('科目编码已存在。')
        if data.get('is_quantity') and not data.get('unit'):
            raise serializers.ValidationError('数量科目须指定计量单位。')
        if account:
            structural = {'code', 'parent_id', 'direction', 'unit', 'is_quantity', 'aux_category_ids'}
            before = {key: getattr(account, key) for key in data}
            if any(data[key] != before[key] for key in structural & data.keys()):
                if account.voucherline_set.exists() or account.children.exists() or referenced(book, account.pk):
                    raise serializers.ValidationError('已有引用的科目请保留原编码和核算口径，变更请按期间配置。')
            for key, value in data.items():
                setattr(account, key, value)
            account.save()
            log_change(book, request.user, 'account', account.pk, before, data)
        else:
            account = Account.objects.create(book=book, creator=request.user, **data)
            log_change(book, request.user, 'account', account.pk, {}, data)
        return success({'id': account.pk})

    @transaction.atomic
    def delete(self, request, pk):
        book = posting.lock_book(self.book().pk)
        row = get_object_or_404(Account, book=book, pk=pk)
        if referenced(book, pk) or row.code in protected_codes():
            raise serializers.ValidationError('科目仍用于制证、报表或期末业务。')
        remove(row, book, request.user, 'account')
        return success()


class ItemSettings(FinanceView):
    @transaction.atomic
    def post(self, request):
        book = posting.lock_book(self.book().pk)
        return self.save(book, request)

    @transaction.atomic
    def put(self, request, pk):
        book = posting.lock_book(self.book().pk)
        return self.save(book, request, get_object_or_404(AuxItem, category__book=book, pk=pk))

    def save(self, book, request, item=None):
        data = validated(ItemInput, request.data)
        category = get_object_or_404(AuxCategory, book=book, pk=data['category_id'])
        archive_id = data.pop('archive_id', None)
        archive = data.setdefault('source_archive', item.source_archive if item else '')
        if item is None and category.code == 'material' and not (archive and archive_id):
            raise serializers.ValidationError('新增存货核算项目须选择一条物料档案。')
        if archive and category.code != 'material':
            raise serializers.ValidationError('只有存货核算项目可绑定物料档案。')
        if archive and (archive_id or item is None or (archive, data['code']) != (item.source_archive, item.code)):
            records = list(archive_records(archive, data['code'], request).values_list('pk', flat=True)[:2])
            if len(records) != 1 or (archive_id and records[0] != archive_id):
                raise serializers.ValidationError('请确认编码与所选档案唯一对应。')
        if AuxItem.objects.filter(category=category, source_archive=archive, code=data['code']).exclude(
            pk=item.pk if item else None,
        ).exists():
            raise serializers.ValidationError('该类别及档案已有相同项目编码。')
        before = {key: getattr(item, key) for key in data} if item else {}
        if item:
            if ((item.category_id, item.code) != (data['category_id'], data['code'])
                or item.source_archive and item.source_archive != archive) and (
                item.voucherlineaux_set.exists() or item_referenced(book, item.pk)
            ):
                raise serializers.ValidationError('该项目已被使用，请保留原编码、类别及已确认的档案。')
            for key, value in data.items():
                setattr(item, key, value)
            item.save()
        else:
            item = AuxItem.objects.create(creator=request.user, **data)
        log_change(book, request.user, 'aux_item', item.pk, before, data)
        return success({'id': item.pk})

    @transaction.atomic
    def delete(self, request, pk):
        book = posting.lock_book(self.book().pk)
        row = get_object_or_404(AuxItem, category__book=book, pk=pk)
        if item_referenced(book, pk):
            raise serializers.ValidationError('该核算项目仍用于物料科目配置。')
        remove(row, book, request.user, 'aux_item')
        return success()


def remove(row, book, actor, name):
    before = {'code': row.code, 'name': row.name}
    pk = row.pk
    try:
        row.delete()
    except ProtectedError as exc:
        raise serializers.ValidationError('该资料仍有账务引用，可停用。') from exc
    log_change(book, actor, name, pk, before, {})


def log_change(book, actor, action, pk, before, after):
    from .permissions_api import log_access
    log_access(book, actor, 'finance_' + action, {'id': pk, **before}, {'id': pk, **after}, '')


def settings_sets(book):
    return FinanceConfiguration.objects.filter(book=book).values_list('values', flat=True)


def referenced(book, pk):
    for row in settings_sets(book):
        if str(pk) in row.get('dimensions', {}) or pk in row.get('cost', {}).values():
            return True
        if any(line.get('account') == pk for line in row.get('rules', {}).values()):
            return True
        if any(entry.get('account') == pk or pk in entry.get('items', {}).values() or pk in entry.get('by_code', {}).values()
               for entry in row.get('materials', {}).values()):
            return True
        if any(term['account'] == pk for group in row.get('reports', {}).values()
               for terms in group.values() for term in terms):
            return True
    return False


def item_referenced(book, pk):
    return any(str(pk) in entry.get('items', {}) for row in settings_sets(book)
               for entry in row.get('materials', {}).values())


def protected_codes():
    return (set(config.STOCK_DEFAULT.values()) | set(config.COST_DEFAULT.values())
            | {code for layout in (*statements.REPORT_LAYOUTS.values(), statements.RECLASSIFICATION)
               for _, _, codes in layout for code in codes})


ARCHIVES = {
    'partners': ('erp_base.SourceDyePCustomer', 'old_customer_id', 'old_name_c', '往来单位'),
    'department': ('erp_base.SourceDyePDept', 'old_dept_id', 'old_name', '部门'),
    **{kind: ('erp_base.' + model, code, name, kind.label)
       for kind, (model, code, name, *_rest) in ARCHIVE_FIELDS.items()},
}


def archive_options(request):
    archive = request.query_params['archive']
    label, code, name, _ = ARCHIVES[archive]
    query = source_queryset(apps.get_model(label), request).exclude(Q(**{code: ''}) | Q(**{name: ''}))
    if search := request.query_params.get('search', '').strip():
        query = query.filter(Q(**{code + '__icontains': search}) | Q(**{name + '__icontains': search}))
    if archive in ARCHIVE_FIELDS:
        _, _, _, kind, stopped, _ = ARCHIVE_FIELDS[archive]
        if category := request.query_params.get('kind'):
            query = query.filter(**{kind: category})
        offset = serializers.IntegerField(min_value=0).run_validation(request.query_params.get('offset', 0))
        rows = list(query.exclude(Q(**{code + '__isnull': True}) | Q(**{name + '__isnull': True}))
                    .order_by(code, 'pk').values_list('pk', code, name, kind, stopped)[offset:offset + 51])
        return {'rows': [{'id': pk, 'code': key.strip(), 'name': display.strip()[:100],
                          'kind': category, 'stopped': stop == 1}
                         for pk, key, display, category, stop in rows[:50]], 'more': len(rows) > 50}
    return [{'id': pk, 'code': key.strip(), 'name': display.strip()[:100]} for pk, key, display in
            query.exclude(Q(**{code + '__isnull': True}) | Q(**{name + '__isnull': True}))
            .order_by(code, 'pk').values_list('pk', code, name)[:50]]


def material_categories():
    types = {values[-1]: archive for archive, values in ARCHIVE_FIELDS.items()}
    options = {archive: [] for archive in ARCHIVE_FIELDS}
    table = apps.get_model('erp_base', 'SourceDyePFieldValid')
    rows = table.objects.filter(old_field_type__in=types).order_by('old_code', 'pk')
    for kind, code, name in rows.values_list('old_field_type', 'old_code', 'old_name'):
        options[types[kind]].append({'code': code, 'name': name})
    return options


def add_archive_details(items, request):
    codes = defaultdict(set)
    for item in items:
        if archive := item['source_archive']:
            codes[archive].add(item['code'].strip())
    records = defaultdict(list)
    for archive, keys in codes.items():
        _, _, _, kind, stopped, _ = ARCHIVE_FIELDS[archive]
        matches = archive_queryset(archive, request).filter(archive_code__in=keys)
        for pk, code, category, stop in matches.values_list('pk', 'archive_code', kind, stopped):
            records[archive, code].append({'id': pk, 'kind': category, 'stopped': stop == 1})
    for item in items:
        if archive := item['source_archive']:
            matches = records[archive, item['code'].strip()]
            item['archive_record'] = matches[0] if len(matches) == 1 else None
            item['archive_issue'] = '同码档案重复' if len(matches) > 1 else '档案缺失' if not matches else ''


class ReportTerm(serializers.Serializer):
    account = serializers.IntegerField(min_value=1)
    children = serializers.BooleanField(default=False)
    sign = serializers.ChoiceField(choices=[1, -1], default=1)
    mode = serializers.ChoiceField(choices=['net', 'debit', 'credit'], default='net')


DISCLOSURE_ROWS = {'bond_preferred', 'bond_perpetual', 'equity_preferred', 'equity_perpetual',
                   'interest_expense', 'interest_income', 'joint_investment', 'derecognition',
                   'defined_benefit', 'equity_permanent', 'equity_fair_value', 'credit_risk',
                   'equity_reclassified', 'debt_fair_value', 'reclassification', 'debt_provision',
                   'cash_hedge', 'exchange', 'oci_permanent', 'discontinued'}


class SettingInput(serializers.Serializer):
    period = serializers.IntegerField(min_value=1)
    area = serializers.ChoiceField(choices=['rules', 'materials', 'dimensions', 'reports', 'cost', 'sales'])
    key = serializers.CharField(max_length=80)
    value = serializers.JSONField(allow_null=True)


class RuleSetting(serializers.Serializer):
    account = serializers.IntegerField(min_value=1)
    aux = serializers.DictField(child=serializers.CharField(max_length=24))


class StockSetting(serializers.Serializer):
    account = serializers.IntegerField(min_value=1)
    items = serializers.DictField(child=serializers.IntegerField(min_value=1), default=dict)

    by_code = serializers.DictField(child=serializers.IntegerField(min_value=1), default=dict)

    def validate_items(self, value):
        if any(not key.isascii() or not key.isdigit() or not int(key) for key in value):
            raise serializers.ValidationError('请选择有效存货项目。')
        return value


def rule_dimension_sources(rule):
    supplier = rule in PURCHASE_ESTIMATES | {'invoice', 'outwork', 'semi-outwork'}
    choices = {'supplier' if supplier else 'customer': ['partner']}
    if rule in config.STOCK_DEFAULT:
        choices['material'] = ['material', 'source-material']
    if rule == 'delivery':
        choices.update(material=['source-material'], project=['project'])
    if rule == 'repair-service':
        choices.update(department=['department'], project=['confirmed-project'])
    return choices


def check_report_overlap(book, mappings, group, key):
    if key in DISCLOSURE_ROWS:
        return
    family = statements.account_family(book)
    charts = statements.editable_rows()

    def scope(area, row, prefixes):
        terms = mappings.get(area, {}).get(row)
        if terms is not None:
            included, deducted = set(), set()
            for term in terms:
                (included if term['sign'] > 0 else deducted).update(statements.term_codes(family, term))
            return included - deducted
        codes = tuple(prefixes)
        matches = {code for code, _ in family.values() if code.startswith(codes)}
        if area == 'income' and row == 'administration':
            matches = {code for code in matches if not code.startswith('660219')}
        if area == 'income' and row == 'research':
            matches.update(code for code, _ in family.values() if code.startswith('530101'))
        return matches

    original_prefixes = next(prefixes for row, _, prefixes in charts[group] if row == key)
    current = scope(group, key, original_prefixes)
    areas = ('income',) if group == 'income' else ('assets', 'liabilities', 'reclassification')
    for area in areas:
        for row, label, prefixes in charts[area]:
            if (area, row) != (group, key) and row not in DISCLOSURE_ROWS:
                if overlap := current & scope(area, row, prefixes):
                    raise serializers.ValidationError(f'科目 {", ".join(sorted(overlap))} 已归入「{label}」，请调整原取数范围。')


def validate_option(book, area, key, value):
    categories = set(AuxCategory.objects.filter(book=book).values_list('code', flat=True))
    leaf = Account.objects.filter(book=book, enabled=True, children__isnull=True)
    if area == 'rules':
        line_id, _, variant = key.partition('.')
        if not line_id.isascii() or not line_id.isdigit():
            raise serializers.ValidationError('请选择凭证模板分录。')
        line = get_object_or_404(VoucherRuleLine.objects.select_related('rule'), rule__book=book, pk=line_id)
        if variant and (line.rule.code != 'delivery' or variant not in config.DELIVERY_TYPES):
            raise serializers.ValidationError('当前分录不适用该交付类型。')
        if value is None:
            return
        value = validated(RuleSetting, value)
        account = get_object_or_404(leaf, pk=value['account'])
        if line.with_quantity and not account.is_quantity:
            raise serializers.ValidationError('请为该分录选择数量核算科目。')
        sources = rule_dimension_sources(line.rule.code)
        for category, source in value['aux'].items():
            if category not in categories or source not in sources.get(category, ()):
                raise serializers.ValidationError('核算类别或单据来源不可用于该分录。')
        if line.rule.code in config.STOCK_DEFAULT and line.side == 'D' and 'material' not in value['aux']:
            raise serializers.ValidationError('存货数量分录须带出原单的存货核算项目。')
        if line.rule.code == 'delivery' and line.side == 'D' and value['aux'].get('customer') != 'partner':
            raise serializers.ValidationError('交付应收分录须带出对应客户。')
    elif area == 'materials':
        if key not in config.STOCK_DEFAULT:
            raise serializers.ValidationError('请选择支持的库存类别。')
        if value is None:
            return
        entry = validated(StockSetting, value)
        codes = entry['by_code']
        if codes:
            matches=archive_queryset(RULE_ARCHIVES[key], None).filter(archive_code__in=codes).values_list('archive_code',flat=True)
            if sorted(matches)!=sorted(codes):
                raise serializers.ValidationError('单料例外必须唯一对应所属档案中的物料编码。')
        ids = set(entry['items'].values()) | set(codes.values()) | {entry['account']}
        if leaf.filter(pk__in=ids, is_quantity=True, direction='D').exclude(unit='').count() != len(ids):
            raise serializers.ValidationError('库存配置须选择启用、有计量单位的借方末级科目。')
        if AuxItem.objects.filter(category__book=book, category__code='material', enabled=True,
                                  source_archive__in=('', RULE_ARCHIVES[key]),
                                  pk__in=entry.get('items', {})).count() != len(entry.get('items', {})):
            raise serializers.ValidationError('请选择本账套的有效存货核算项目。')
    elif area == 'dimensions':
        get_object_or_404(Account, book=book, pk=key)
        if value is not None:
            dims = serializers.DictField(child=serializers.ChoiceField(choices=('required', 'optional')))
            value = dims.run_validation(value)
            if set(value) - categories:
                raise serializers.ValidationError('请选择有效核算类别和填写方式。')
    elif area == 'sales':
        fields = {
            'confirm_on': serializers.ChoiceField(choices=('outbound', 'signed')),
            'use_dispatch': serializers.BooleanField(),
            'split_advance': serializers.BooleanField(),
            'tax_rate': serializers.DecimalField(max_digits=7, decimal_places=6, min_value=Decimal('0'), max_value=Decimal('1')),
            'price_includes_tax': serializers.BooleanField(),
            'tax_at_delivery': serializers.BooleanField(),
        }
        if key not in fields:
            raise serializers.ValidationError('请选择有效的销售确认口径。')
        if value is not None:
            cleaned = fields[key].run_validation(value)
            return str(cleaned) if key == 'tax_rate' else cleaned
    elif area == 'cost':
        if key not in config.COST_DEFAULT:
            raise serializers.ValidationError('请选择支持的成本或期末业务。')
        if value:
            value = serializers.IntegerField(min_value=1).run_validation(value)
            account = get_object_or_404(leaf, pk=value)
            required = {'profit': ('4103',), 'retained': ('4104',), 'overhead': ('5001',),
                        'payroll': ('5001',), 'payroll-payable': ('2211',),
                        'production-transfer': ('1405', '6401')}.get(key)
            if required and not account.code.startswith(required):
                raise serializers.ValidationError('所选科目超出该业务适用的科目范围。')
    else:
        group, _, row = key.partition('.')
        if row not in {line[0] for line in statements.editable_rows().get(group, ())}:
            raise serializers.ValidationError('请选择可配置的报表取数行。')
        if value is None:
            return
        terms = ReportTerm(data=value, many=True)
        terms.is_valid(raise_exception=True)
        family = statements.account_family(book)
        taken = set()
        for term in terms.validated_data:
            if term['account'] not in family:
                raise serializers.ValidationError('请选择本账套科目。')
            codes = statements.term_codes(family, term)
            if group == 'reclassification' and (term['mode'] != 'net' or term['sign'] != 1):
                raise serializers.ValidationError('重分类的余额方向由报表规则计算。')
            if taken & codes and not (group == 'income' and row == 'administration' and term['sign'] == -1):
                raise serializers.ValidationError('同一报表行有重复的科目和下级范围。')
            taken.update(codes)
        return [dict(term) for term in terms.validated_data]
    return value


class Configurations(FinanceView):
    def get(self, request):
        if archive := request.query_params.get('archive'):
            if archive not in ARCHIVES:
                raise serializers.ValidationError('请选择可用业务档案。')
            return success(archive_options(request))
        book = self.book()
        periods = book.accountingperiod_set.order_by('-year', '-month')
        selected = request.query_params.get('period')
        period = get_object_or_404(periods, pk=selected) if selected else periods.filter(is_closed=False).first()
        if request.query_params.get('aux'):
            from .views import item_page
            items=AuxItem.objects.filter(category__book=book)
            archive=request.query_params.get('item_archive')
            kind=request.query_params.get('item_kind')
            if kind and archive in ARCHIVE_FIELDS:
                field=ARCHIVE_FIELDS[archive][3]
                items=items.filter(code__in=archive_queryset(archive, request).filter(**{field:kind}).values('archive_code'))
            data=item_page(items, request.query_params, request)
            add_archive_details(data['items'], request)
            return success(data)
        data = reference(book, request.finance_grant, used_items=True)
        data['rules'] = list(VoucherRuleLine.objects.filter(rule__book=book).order_by('rule_id', 'id').values(
            'id', 'rule__code', 'rule__name', 'account_id', 'component', 'side', 'with_auxiliary', 'with_quantity',
        ))
        data.update(period=period.pk if period else None, values=config.effective(book, period.starts) if period else {},
                    report_rows=statements.editable_rows(), cost_roles=config.COST_DEFAULT, stock_roles=config.STOCK_DEFAULT,
                    archives={kind: archive[3] for kind, archive in ARCHIVES.items()},
                    material_categories=material_categories(),
                    delivery_types=config.DELIVERY_TYPES,
                    dimension_sources={row['rule__code']: rule_dimension_sources(row['rule__code']) for row in data['rules']})
        return success(data)

    def prepare(self, book, data):
        period = get_object_or_404(AccountingPeriod, book=book, pk=data['period'])
        area, key, value = data['area'], data['key'], data['value']
        value = validate_option(book, area, key, value)
        state = deepcopy(config.effective(book, period.starts))
        values = state.setdefault(area, {})
        if area == 'reports':
            group, key = key.split('.', 1)
            values = values.setdefault(group, {})
        if value is None:
            values.pop(key, None)
        else:
            values[key] = value
        if area == 'reports':
            check_report_overlap(book, state['reports'], group, key)
        return period, state

    @transaction.atomic
    def put(self, request):
        book = posting.lock_book(self.book().pk)
        data = validated(SettingInput, request.data)
        period, state = self.prepare(book, data)
        period = posting.lock_period(book, period.pk)
        if book.accountingperiod_set.filter(
            Q(year__gt=period.year) | Q(year=period.year, month__gt=period.month), is_closed=True,
        ).exists() or FinanceConfiguration.objects.filter(book=book, effective_date__gt=period.starts).exists():
            raise serializers.ValidationError('后续期间已有配置或已结账，请选择当前有效期间。')
        previous = config.effective(book, period.starts)
        if state != previous:
            row = FinanceConfiguration.objects.create(book=book, effective_date=period.starts, values=state, creator=request.user)
            log_change(book, request.user, 'configuration', row.pk, {'effective': period.starts.isoformat(), **previous},
                       {'effective': period.starts.isoformat(), **state})
        return success(state)

    def post(self, request):
        book = self.book()
        data = validated(SettingInput, request.data)
        if data['area'] != 'reports':
            raise serializers.ValidationError('请选择需要试算的报表行。')
        period, state = self.prepare(book, data)
        group, key = data['key'].split('.', 1)
        if group == 'income':
            compute = lambda settings: statements.income_amounts(book, period.starts, period.ends, None, settings)
            groups = ('income',)
        else:
            groups = ('assets', 'liabilities') if group == 'reclassification' else (group,)
            def compute(settings):
                assets, liabilities, *_ = statements.balance_amounts(book, period.year, period.month, settings)
                return {'assets': assets, 'liabilities': liabilities}
        before = compute(config.effective(book, period.starts).get('reports', {}))
        after = compute(state['reports'])
        rows = []
        for group in groups:
            left = before if group == 'income' else before[group]
            right = after if group == 'income' else after[group]
            rows.extend({'row': label, 'before': left.get(code), 'after': right.get(code)}
                        for code, label, _ in statements.REPORT_LAYOUTS[group]
                        if code == key or left.get(code) != right.get(code))
        return success(rows)
