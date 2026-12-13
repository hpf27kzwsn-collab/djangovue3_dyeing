from collections import defaultdict
from decimal import Decimal

from django.shortcuts import get_object_or_404
from rest_framework import serializers

from core.responses import Pagination, success

from . import generation
from .configuration import DELIVERY_TYPES
from .integration_models import VoucherGenerationLog, VoucherRule
from .models import MONEY, QUANTITY, AccountingPeriod, FinanceInvoice, Voucher
from .serializers import ActionInput, VoucherList
from .source_adapters import COST_SOURCES, ISSUE_RETURNS, SOURCES, issue_stock, pending_rows, period_sources
from .views import FinanceView, MISSING, validated
from .voucher_rules import PAYABLES, PURCHASE_ESTIMATES, QUALITY_AR, RECEIPTS, RULES, STOCK_RECEIPTS


TARGET_RULES = {
    'receivable': {'delivery'}, 'receipt': RECEIPTS, 'inventory': PURCHASE_ESTIMATES, 'issue': COST_SOURCES,
    'invoice-sale': {'delivery'}, 'invoice-purchase': PURCHASE_ESTIMATES,
    'cash-receivable': {'delivery'}, 'payable': PAYABLES,
    'customer-advance': RECEIPTS, 'supplier-advance': {'bank-payment', 'cash-payment'},
}


class MatchInput(serializers.Serializer):
    match = serializers.IntegerField(min_value=1)
    amount = serializers.DecimalField(**MONEY, min_value=Decimal('0.01'))


class Confirmation(serializers.Serializer):
    source_id = serializers.IntegerField(min_value=1, required=False)
    reference = serializers.CharField(max_length=100,required=False)
    partner_item = serializers.IntegerField(min_value=1,required=False)
    material_item = serializers.IntegerField(min_value=1, required=False)
    net = serializers.DecimalField(**MONEY, min_value=Decimal('0.01'), required=False)
    tax = serializers.DecimalField(**MONEY, min_value=Decimal('0.00'), default=Decimal('0.00'))
    quantity = serializers.DecimalField(**QUANTITY, min_value=Decimal('0.000001'), required=False)
    unit = serializers.CharField(max_length=16, required=False)
    department = serializers.IntegerField(min_value=1, required=False)
    project = serializers.IntegerField(min_value=1, required=False)
    match = serializers.IntegerField(min_value=1, required=False)
    variance_account = serializers.IntegerField(min_value=1, required=False)
    advance = serializers.IntegerField(min_value=1, required=False)
    trade = serializers.ChoiceField(choices=tuple(DELIVERY_TYPES), required=False)
    billing_basis = serializers.ChoiceField(choices=('gross','net'),required=False)
    allocations = MatchInput(many=True, max_length=50, default=list)


class GenerationInput(serializers.Serializer):
    rule = serializers.ChoiceField(choices=(*RULES,"delivery-return"))
    period = serializers.IntegerField(min_value=1)
    voucher_word = serializers.IntegerField(min_value=1)
    voucher_date = serializers.DateField()
    source_dates = serializers.BooleanField(default=False)
    group_by = serializers.ChoiceField(choices=('per_doc', 'by_day', 'by_partner'), default='per_doc')
    items = Confirmation(many=True, allow_empty=False, max_length=50)
    acceptance_only = serializers.BooleanField(default=False)

    def validate(self, attrs):
        code = attrs['rule']
        if attrs['acceptance_only'] and code != 'repair-service':
            raise serializers.ValidationError('仅外修服务支持单独确认验收。')
        if code=='delivery-return':
            if any(not row.get('source_id') for row in attrs['items']):
                raise serializers.ValidationError('请选择实际退货单。')
            return attrs
        required={'partner_item','reference'}
        if code in SOURCES:
            required.add('source_id')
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
            if len({row['match'] for row in item['allocations']}) != len(item['allocations']):
                raise serializers.ValidationError(f'第 {index} 项请合并同一笔应收的核销金额。')
            if item['allocations'] and code not in RECEIPTS:
                raise serializers.ValidationError('仅实际收款可录入一款多单分配。')
            if item.get('trade') and code != 'delivery':
                raise serializers.ValidationError('交付结算类型仅用于交付确认收入。')
        return attrs


class PendingFilter(serializers.Serializer):
    rule = serializers.ChoiceField(choices=(*SOURCES,"delivery-return"), required=False)
    search = serializers.CharField(max_length=80, required=False)
    voucher = serializers.IntegerField(min_value=1, required=False)
    period = serializers.IntegerField(min_value=1, required=False)
    targets = serializers.ChoiceField(choices=tuple(TARGET_RULES), required=False)
    partner = serializers.CharField(max_length=80, required=False)
    partner_item = serializers.IntegerField(min_value=1, required=False)
    active_only = serializers.BooleanField(default=False)
    include_unclassified = serializers.BooleanField(default=False)
    invoice = serializers.IntegerField(min_value=1, required=False)


def search_pending(rows, book, family, term):
    from django.db.models import Count, Exists, OuterRef, Q
    from django.db.models.functions import Trim, TruncDate
    from .models import AuxItem, PartnerBinding

    rows = rows.alias(_partner_code=Trim('fin_partner'), _business_date=TruncDate('fin_day'))
    items = AuxItem.objects.filter(category__book=book,category__code=family,enabled=True)
    bindings = PartnerBinding.objects.filter(item__category__book=book, item__category__code=family,
                                             source_code=OuterRef('_partner_code'))
    active = bindings.filter(item__enabled=True,effective_date__lte=OuterRef('_business_date')).filter(
        Q(end_date=None)|Q(end_date__gt=OuterRef('_business_date'))).exclude(master__old_is_stop=True)
    ambiguous = active.order_by().values('source_code').annotate(n=Count('item_id',distinct=True)).filter(n__gt=1)
    manual = items.filter(source_archive='',code=OuterRef('_partner_code'),name__icontains=term)
    return rows.filter(Q(fin_number__icontains=term)|Q(fin_partner__icontains=term)|
        (Exists(active.filter(item__name__icontains=term)) & ~Exists(ambiguous))|
        (~Exists(bindings) & Exists(manual)))


class Pending(FinanceView):
    def get(self, request):
        book = self.book()
        filters = validated(PendingFilter, request.query_params)
        rule = filters.get('rule')
        if rule is None:
            entries = list(VoucherRule.objects.filter(book=book, enabled=True, code__in=(*RULES,"delivery-return")).order_by('id').values('code', 'name'))
            if filters.get('period'):
                from .inventory_mode import resolve_mode
                period = get_object_or_404(AccountingPeriod, book=book, pk=filters['period'])
                monthly = bool(resolve_mode(book, period.starts))
                entries = [e for e in entries if e['code'] not in (STOCK_RECEIPTS if monthly else {'delivery-return'})]
            for entry in entries:
                entry['source_dates'] = entry['code'] in generation.DATED_RULES
                if entry['code'] == 'delivery':
                    entry['trade_types'] = DELIVERY_TYPES
            return success(entries)
        get_object_or_404(VoucherRule, book=book, enabled=True, code=rule)
        if rule=='delivery-return':
            from .trade_movements import pending_returns,prepare_sales_return
            from django.core.exceptions import ValidationError
            from django.utils import timezone
            from calendar import monthrange
            period=get_object_or_404(AccountingPeriod,book=book,pk=filters['period']) if filters.get('period') else None
            rows=pending_returns(book,request,period)
            if filters.get('search'):
                rows=rows.filter(old_sheet_series__icontains=filters['search'])
            page=Pagination()
            result=[]
            selected=VoucherRule.objects.get(book=book,code=rule)
            for row in page.paginate_queryset(rows,request,view=self):
                day=timezone.localdate(row.old_sheet_date) if row.old_sheet_date else None
                try:
                    if not day:
                        raise ValidationError('请补充客户实退日期。')
                    prepared=prepare_sales_return(book,selected,row.pk,request,period.ends if period else day.replace(day=monthrange(day.year,day.month)[1]),{})
                    log=prepared['logs'][0]
                    original=log['matched']
                    message=f"原交付 {original.source_number}，冲回 {log['allocated_quantity']:f}，应收 {log['allocated_amount']:.2f} 元"
                    date=max(day,original.voucher.voucher_date)
                    ready=True
                except ValidationError as e:
                    message=' '.join(e.messages)
                    date,ready=day,False
                result.append(dict(id=row.pk,fin_day=day,fin_number=row.old_sheet_series,fin_partner=row.old_customer_id,
                    pending_reason=message,ready=ready,posting_day=date))
            return page.get_paginated_response(result)
        rows = pending_rows(book, rule, request, include_unclassified=filters['include_unclassified'])
        if period_id := filters.get('period'):
            period = get_object_or_404(AccountingPeriod, book=book, pk=period_id)
            rows = period_sources(rows, rule, period.starts, period.ends, candidates=True)
        family='supplier' if rule in PURCHASE_ESTIMATES | {'invoice','outwork','semi-outwork','repair-service'} else 'customer'
        if filters.get('search'):
            rows = search_pending(rows,book,family,filters['search'])
        page = Pagination()
        from .automatic import pending_reason
        if SOURCES[rule].detail and rule in {'stuff-in', 'article-in', 'fabric-in', 'delivery'}:
            rows = rows.select_related('source_parent_1')
        result = page.paginate_queryset(rows, request, view=self)
        stock = issue_stock(rule, result) if rule in COST_SOURCES or rule in ISSUE_RETURNS else {}
        if stock:
            from .valuation import policy_for
            from .material_items import material_candidate, RULE_ARCHIVES
            from django.utils import timezone
            repriced = issue_stock(rule, result, reprice=True)
            for row in result:
                material = material_candidate(book, RULE_ARCHIVES[rule], stock[row.pk]['material'])
                policy = policy_for(material, timezone.localdate(row.fin_day)) if material and row.fin_day else None
                if policy:
                    stock[row.pk] = repriced[row.pk]
                    if policy.method == 'monthly' and rule in COST_SOURCES and not stock[row.pk]['reason']:
                        stock[row.pk]['reason'] = '待月末加权计价'
        from .models import AuxItem, PartnerBinding
        from .inventory_mode import day_of
        codes = {(row.fin_partner or '').strip() for row in result}
        bindings = defaultdict(list)
        for binding in PartnerBinding.objects.filter(item__category__book=book, item__category__code=family,
                source_code__in=codes).select_related('item', 'master').only(
                    'source_code', 'effective_date', 'end_date', 'item__enabled', 'master__old_is_stop'):
            bindings[binding.source_code].append(binding)
        direct = dict(AuxItem.objects.filter(category__book=book, category__code=family, enabled=True,
            source_archive='', code__in=codes - bindings.keys()).values_list('code', 'pk'))
        def partner_item(row):
            code = (row.fin_partner or '').strip()
            if code not in bindings:
                return direct.get(code)
            day = day_of(row.fin_day)
            matched = {b.item_id for b in bindings[code] if b.item.enabled and not b.master.old_is_stop
                       and day and b.effective_date <= day and (not b.end_date or b.end_date > day)}
            return matched.pop() if len(matched) == 1 else None

        deliveries = {}
        if rule == 'delivery':
            from .automatic_facts import delivery_suggestions
            deliveries = delivery_suggestions(book, result)
        elif rule in ('outwork', 'semi-outwork'):
            from plugins.erp_base.source_context import SourceDocumentContext
            closures = SourceDocumentContext.objects.filter(entity=SOURCES[rule].head,
                object_id__in=[row.pk for row in result]).values_list('object_id', 'effects__outwork_closure')
            for pk, closure in closures:
                if closure and closure.get('state') == 'closed' and closure.get('settlement'):
                    deliveries[pk] = ({**closure['settlement'], 'confirmed': True}, '已确认加工费及税额')
        partner_ids={row.pk:partner_item(row) for row in result}
        names=dict(AuxItem.objects.filter(category__book=book,pk__in=partner_ids.values()).values_list('pk','name'))
        return page.get_paginated_response([
            {'id': row.pk, 'partner_item':partner_ids[row.pk], 'partner_name':names.get(partner_ids[row.pk]), 'fin_number': row.fin_number, 'fin_partner': row.fin_partner,
             'fin_day': row.fin_day, 'business_day':day_of(row.fin_day), 'suggestion': deliveries.get(row.pk, ({},))[0],
             'pending_reason': deliveries[row.pk][1] if row.pk in deliveries else (
                 stock[row.pk]['reason'] if row.pk in stock and (stock[row.pk]['reason'] or rule not in ISSUE_RETURNS)
                 else pending_reason(book, rule, row)),
             **({'source_entity': SOURCES[rule].detail.lower().replace('.', '_'), 'source_head': row.pk,
                 'acceptance': row.fin_acceptance,
                 'line_number': row.old_detail_no, 'material_code': row.old_article_id}
                if rule == 'repair-service' else {}),
             **({'stock': stock[row.pk]} if row.pk in stock else {})}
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
        return self.page(request)

    def page(self, request, *, prepay=False, refund=False, partner_id=None):
        from . import selection
        filters = validated(PendingFilter, request.query_params)
        book = self.book()
        rows = VoucherGenerationLog.objects.filter(voucher__book=book).select_related('rule', 'voucher__voucher_word','inventory_line','partner_item')
        original_id = None
        if filters.get('voucher'):
            rows = rows.filter(voucher_id=filters['voucher'])
        if filters['active_only']:
            rows = rows.filter(is_active=True)
        if kind := filters.get('targets'):
            statuses = [Voucher.Status.POSTED]
            if not prepay and kind in {'invoice-sale', 'invoice-purchase', 'cash-receivable', 'payable'}:
                statuses.extend([Voucher.Status.DRAFT, Voucher.Status.AUDITED])
            rule_ids = list(VoucherRule.objects.filter(book=book,code__in=TARGET_RULES[kind]).values_list('pk',flat=True))
            rows = rows.filter(rule_id__in=rule_ids, voucher__status__in=statuses,
                               voucher__voided_at__isnull=True, is_active=True)
            if kind != 'payable':
                rows = rows.filter(matched__isnull=True)
            if kind in {'customer-advance', 'supplier-advance'}:
                rows = rows.filter(advance_amount__gt=0)
                if refund:
                    rows = rows.filter(source_values__advance_account__isnull=False).exclude(source_values__advance_account=None)
        if partner_id:
            rows = rows.filter(partner_item_id=partner_id)
        if filters.get('partner_item'):
            rows = rows.filter(partner_item_id=filters['partner_item'])
        if filters.get('partner'):
            from django.db.models import Q
            rows = rows.filter(Q(partner_item__code=filters['partner']) |
                               Q(partner_item__isnull=True,partner=filters['partner']))
        if kind in (None, '', 'issue', 'receipt') and filters.get('search'):
            from django.db.models import Q
            rows = rows.filter(Q(business_reference__icontains=filters['search']) |
                               Q(source_number__icontains=filters['search']) |
                               Q(partner_item__name__icontains=filters['search']) |
                               Q(partner__icontains=filters['search']))
        if kind in {'invoice-purchase', 'invoice-sale'} and filters.get('invoice'):
            invoice = get_object_or_404(FinanceInvoice, book=book, pk=filters['invoice'])
            rows = rows.filter(partner_item_id=invoice.partner_id)
            original_id = invoice.original_id
            if original_id:
                rows = rows.filter(pk__in=invoice.original.allocations.values('source_id'))
        selectable = kind in {'invoice-purchase','invoice-sale','inventory','receivable','cash-receivable',
                              'payable','customer-advance','supplier-advance'}
        if selectable:
            rows = selection.source_query(rows,request,book,kind,request.query_params,original_id)
        else:
            rows = rows.order_by('-pk')
        page = Pagination()
        result = page.paginate_queryset(rows, request, view=self)
        numbers = selection.invoice_numbers(book,result) if kind=='payable' else {}
        quantity = kind in {'invoice-purchase','invoice-sale','inventory'}
        return page.get_paginated_response([
            {'id': row.pk, 'voucher': row.voucher_id, 'voucher_label':selection.voucher_label(row.voucher),
             'partner_name':row.partner_item.name if row.partner_item_id else '', 'status': row.voucher.status, 'rule': row.rule.name,
             'source': row.source_number, 'source_id': row.source_line_pk or row.source_pk,
             'source_head': row.source_pk,
             'source_entity': row.source_model.lower().replace('.', '_') if row.source_model else None,
             'reference': row.business_reference, 'partner': row.partner, 'matched': row.matched_id,
             'inventory_run': row.inventory_line.run_id if row.inventory_line_id else None,
             'inventory_line':row.inventory_line_id,
             'amount': format(row.allocated_amount, '.2f'), 'quantity': format(row.allocated_quantity, 'f'),
             'unit': row.source_values.get('invoice_unit') or ('件' if row.rule.code == 'article-in' else 'kg'),
             'open_amount': None,
             'voucher_date': row.voucher.voucher_date,
             'active': row.is_active, **(selection.summary(row,numbers,quantity) if selectable else {})}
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
