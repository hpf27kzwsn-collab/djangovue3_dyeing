from decimal import Decimal

from django.shortcuts import get_object_or_404
from rest_framework import serializers

from core.responses import Pagination, success

from . import generation
from .configuration import DELIVERY_TYPES
from .integration_models import VoucherGenerationLog, VoucherRule
from .models import MONEY, QUANTITY, AccountingPeriod, Voucher
from .serializers import ActionInput, VoucherList
from .source_adapters import COST_SOURCES, SOURCES, pending_rows
from .views import FinanceView, MISSING, validated
from .voucher_rules import QUALITY_AR, RECEIPTS, RULES, STOCK_RECEIPTS


class MatchInput(serializers.Serializer):
    match = serializers.IntegerField(min_value=1)
    amount = serializers.DecimalField(**MONEY, min_value=Decimal('0.01'))


class Confirmation(serializers.Serializer):
    source_id = serializers.IntegerField(min_value=1, required=False)
    reference = serializers.CharField(max_length=100)
    partner_item = serializers.IntegerField(min_value=1)
    material_item = serializers.IntegerField(min_value=1, required=False)
    net = serializers.DecimalField(**MONEY, min_value=Decimal('0.01'), required=False)
    tax = serializers.DecimalField(**MONEY, min_value=Decimal('0.00'), default=Decimal('0.00'))
    quantity = serializers.DecimalField(**QUANTITY, min_value=Decimal('0.000001'), required=False)
    unit = serializers.CharField(max_length=16, required=False)
    match = serializers.IntegerField(min_value=1, required=False)
    variance_account = serializers.IntegerField(min_value=1, required=False)
    advance = serializers.IntegerField(min_value=1, required=False)
    trade = serializers.ChoiceField(choices=tuple(DELIVERY_TYPES), required=False)
    allocations = MatchInput(many=True, max_length=50, default=list)


class GenerationInput(serializers.Serializer):
    rule = serializers.ChoiceField(choices=tuple(RULES))
    period = serializers.IntegerField(min_value=1)
    voucher_word = serializers.IntegerField(min_value=1)
    voucher_date = serializers.DateField()
    group_by = serializers.ChoiceField(choices=('per_doc', 'by_day', 'by_partner'), default='per_doc')
    items = Confirmation(many=True, allow_empty=False, max_length=50)

    def validate(self, attrs):
        code = attrs['rule']
        required = {'source_id'} if code in SOURCES else set()
        if code not in STOCK_RECEIPTS:
            required.add('net')
        if code in QUALITY_AR | {'invoice', 'advance-apply'}:
            required.add('match')
        if code == 'invoice':
            required.add('quantity')
        if code == 'advance-apply':
            required.add('advance')
        for index, item in enumerate(attrs['items'], 1):
            missing = required.difference(item)
            if missing:
                raise serializers.ValidationError(f'第 {index} 项缺少确认字段：{", ".join(sorted(missing))}。')
            if item['allocations'] and code not in RECEIPTS:
                raise serializers.ValidationError('仅实际收款可录入一款多单分配。')
            if item.get('trade') and code != 'delivery':
                raise serializers.ValidationError('交付结算类型仅用于交付确认收入。')
        return attrs


class PendingFilter(serializers.Serializer):
    rule = serializers.ChoiceField(choices=tuple(SOURCES), required=False)
    search = serializers.CharField(max_length=80, required=False)
    voucher = serializers.IntegerField(min_value=1, required=False)
    period = serializers.IntegerField(min_value=1, required=False)
    targets = serializers.ChoiceField(choices=('receivable', 'receipt', 'inventory', 'issue'), required=False)
    active_only = serializers.BooleanField(default=False)


class Pending(FinanceView):
    def get(self, request):
        book = self.book()
        filters = validated(PendingFilter, request.query_params)
        rule = filters.get('rule')
        if rule is None:
            entries = list(VoucherRule.objects.filter(book=book, enabled=True, code__in=RULES).order_by('id').values('code', 'name'))
            for entry in entries:
                if entry['code'] == 'delivery':
                    entry['trade_types'] = DELIVERY_TYPES
            return success(entries)
        get_object_or_404(VoucherRule, book=book, enabled=True, code=rule)
        rows = pending_rows(book, rule, request)
        if period_id := filters.get('period'):
            period = get_object_or_404(AccountingPeriod, book=book, pk=period_id)
            rows = rows.filter(fin_day__date__range=(period.starts, period.ends))
        if filters.get('search'):
            rows = rows.filter(fin_number__icontains=filters['search'])
        page = Pagination()
        from .automatic import pending_reason
        if SOURCES[rule].detail and rule in {'stuff-in', 'article-in', 'fabric-in'}:
            rows = rows.select_related('source_parent_1')
        result = page.paginate_queryset(rows, request, view=self)
        return page.get_paginated_response([
            {'id': row.pk, 'fin_number': row.fin_number, 'fin_partner': row.fin_partner,
             'fin_day': row.fin_day, 'pending_reason': pending_reason(book, rule, row)}
            for row in result
        ])


class Generate(FinanceView):
    preview = False

    def post(self, request):
        data = validated(GenerationInput, request.data)
        try:
            result = generation.generate(self.book().pk, request.user, data, request, preview=self.preview)
        except MISSING as exc:
            raise serializers.ValidationError('账套中找不到会计期间或凭证字。') from exc
        return success(result if self.preview else VoucherList(result, many=True).data)


class GeneratedLinks(FinanceView):
    def get(self, request):
        filters = validated(PendingFilter, request.query_params)
        rows = VoucherGenerationLog.objects.filter(voucher__book=self.book()).select_related('rule', 'voucher')
        if filters.get('voucher'):
            rows = rows.filter(voucher_id=filters['voucher'])
        if filters['active_only']:
            rows = rows.filter(is_active=True)
        if kind := filters.get('targets'):
            codes = {'receivable': {'delivery'}, 'receipt': RECEIPTS, 'inventory': STOCK_RECEIPTS, 'issue': COST_SOURCES}[kind]
            rows = rows.filter(rule__code__in=codes, matched__isnull=True,
                               voucher__status=Voucher.Status.POSTED, is_active=True)
        if filters.get('search'):
            rows = rows.filter(business_reference__icontains=filters['search'])
        page = Pagination()
        result = page.paginate_queryset(rows.order_by('-pk'), request, view=self)
        return page.get_paginated_response([
            {'id': row.pk, 'voucher': row.voucher_id, 'status': row.voucher.status, 'rule': row.rule.name,
             'source': row.source_number, 'source_id': row.source_line_pk or row.source_pk,
             'source_head': row.source_pk,
             'source_entity': row.source_model.lower().replace('.', '_') if row.source_model else None,
             'reference': row.business_reference, 'partner': row.partner, 'matched': row.matched_id,
             'amount': format(row.allocated_amount, '.2f'), 'quantity': format(row.allocated_quantity, 'f'),
             'active': row.is_active}
            for row in result
        ])


class Withdraw(FinanceView):
    after_red = False

    def post(self, request, pk):
        book = self.book()
        get_object_or_404(Voucher, book=book, pk=pk)
        data = validated(ActionInput, request.data)
        result = generation.withdraw(book.pk, pk, request.user, data['reason'], after_red=self.after_red)
        return success(VoucherList(result).data)
