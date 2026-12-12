"""Finance-only approval and cost calculation actions."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from core.responses import success
from . import configuration, generation, partners, phase4, posting, valuation
from .models import (Account, CostLot, MaterialPolicy, OpeningSource, VoucherGenerationLog,
                     VoucherLine, VoucherRule, MONEY, QUANTITY)
from .views import FinanceView, validated


class DispatchInput(serializers.Serializer):
    period = serializers.IntegerField(min_value=1)
    action = serializers.ChoiceField(choices=['sign', 'return', 'list', 'sold', 'signed-list'])
    dispatch = serializers.IntegerField(min_value=1, required=False)
    voucher_word = serializers.IntegerField(min_value=1, required=False)
    day = serializers.DateField(required=False)
    reference = serializers.CharField(max_length=90, required=False)
    quantity = serializers.DecimalField(**QUANTITY, min_value=Decimal('0.000001'), required=False)
    billing_unit = serializers.ChoiceField(choices=['kg', '吨', '米', '条'], default='kg')
    billing_quantity = serializers.DecimalField(**QUANTITY, min_value=Decimal('0.000001'), required=False)
    net = serializers.DecimalField(**MONEY, min_value=Decimal('0.01'), required=False)
    tax = serializers.DecimalField(**MONEY, min_value=Decimal('0'), required=False)
    return_id = serializers.IntegerField(min_value=1, required=False)
    sale = serializers.IntegerField(min_value=1, required=False)

    def validate(self, data):
        for key in {'sign': ['dispatch', 'voucher_word', 'day', 'reference', 'quantity', 'net', 'tax'],
                    'sold': ['dispatch', 'sale', 'return_id', 'voucher_word'], 'signed-list': [],
                    'return': ['dispatch', 'return_id'], 'list': []}[data['action']]:
            if key not in data:
                raise serializers.ValidationError({key: '请填写此项。'})
        return data


class DispatchView(FinanceView):
    @transaction.atomic
    def post(self, request):
        from django.apps import apps
        from django.utils import timezone
        from . import dispatch, trade_movements
        from .source_adapters import source_queryset

        book = posting.lock_book(self.book().pk)
        if request.data.get('stock_source'):
            from .inventory_matching import dispatch_event
            from .inventory_mode import resolve_mode
            period = posting.lock_period(book, request.data.get('period'))
            if not resolve_mode(book,period.starts):
                raise serializers.ValidationError('本期未启用统一计价。')
            return success(dispatch_event(period, request.user, request.data))
        data = validated(DispatchInput, request.data)
        period = posting.lock_period(book, data['period'])
        from .inventory_mode import resolve_mode
        if resolve_mode(book,period.starts) and data['action'] not in ('list','signed-list'):
            raise ValidationError('请先读取切换月收发，在库存核算页按原发出商品结存签收或退回。')
        if data['action'] == 'signed-list':
            sales = VoucherGenerationLog.objects.filter(
                voucher__book=book, rule__code='delivery', is_active=True, source_values__has_key='dispatch_event',
                voucher__status='posted', voucher__voided_at=None, voucher__voucher_date__lte=period.ends)
            sales = sales.annotate(used=Sum('allocations__allocated_quantity',
                filter=Q(allocations__is_active=True, allocations__rule__code='delivery-return')))
            return success([{'id': sale.pk, 'dispatch': sale.source_values['dispatch_event'],
                             'unit': sale.source_values['invoice_unit'],
                             'reference': sale.business_reference, 'remaining': str(sale.allocated_quantity - (sale.used or 0))}
                            for sale in sales.order_by('-pk') if sale.allocated_quantity > (sale.used or 0)])
        if data['action'] == 'list':
            rows = VoucherGenerationLog.objects.filter(voucher__book=book, rule__code='delivery-dispatch',
                voucher__status='posted', is_active=True, voucher__voided_at=None, voucher__voucher_date__lte=period.ends)
            rows = rows.annotate(used=Sum('allocations__allocated_quantity',
                filter=Q(allocations__is_active=True, allocations__rule__code__in=['delivery-cost', 'delivery-dispatch-return'])))
            return success([{'id': row.pk, 'line': row.source_pk, 'reference': row.business_reference,
                             'remaining': str(row.allocated_quantity - (row.used or 0))}
                            for row in rows.order_by('-pk') if row.allocated_quantity > (row.used or 0)])
        if data['action'] in ('return', 'sold'):
            row = get_object_or_404(source_queryset(apps.get_model('erp_warehouse.SourceDyeProdIn'), request),
                                    pk=data['return_id'])
            posting.check_date(period, timezone.localdate(row.old_sheet_date))
            origin = generation.match_log(book, data['dispatch'], {'delivery-dispatch'}, linked=True)
            if trade_movements.movement_payload(row)['line'] != origin.source_pk:
                raise ValidationError('退货单未引用该发出明细。')
            if data['action'] == 'sold':
                return success({'voucher': dispatch.return_sold(book, period, request.user, row, data).pk})
            result = trade_movements.generate_for_movement(book.pk, row, request.user, cost_return=True,
                                                           unsold=True)
        else:
            posting.check_date(period, data['day'])
            result = dispatch.sign(book, period, request.user, request, data)
        return success({'voucher': result.pk if result else None})


class Approval(serializers.Serializer):
    action = serializers.ChoiceField(choices=['partner', 'policy', 'opening', 'receipt-type'])
    head = serializers.IntegerField(min_value=1, required=False)
    nature = serializers.ChoiceField(choices=['purchase', 'opening', 'transfer'], required=False)
    period = serializers.IntegerField(min_value=1)
    evidence = serializers.CharField(max_length=255)
    master = serializers.IntegerField(min_value=1, required=False)
    role = serializers.ChoiceField(choices=['supplier', 'customer'], required=False)
    alias = serializers.CharField(max_length=40, required=False, allow_blank=True)
    item = serializers.IntegerField(min_value=1, required=False)
    method = serializers.ChoiceField(choices=['lot', 'monthly'], required=False)
    cost_by_batch = serializers.BooleanField(default=False)
    variance_account = serializers.IntegerField(min_value=1, required=False)
    reference = serializers.CharField(max_length=100, required=False)
    line = serializers.IntegerField(min_value=1, required=False)
    amount = serializers.DecimalField(**MONEY, min_value=Decimal('0.01'), required=False)
    quantity = serializers.DecimalField(**QUANTITY, min_value=Decimal('0.000001'), required=False)
    stock_line = serializers.IntegerField(min_value=1, required=False)
    location = serializers.CharField(max_length=150, required=False)
    balance_qty = serializers.DecimalField(**QUANTITY, min_value=Decimal('0'), required=False)
    balance_cost = serializers.DecimalField(**MONEY, min_value=Decimal('0'), required=False)
    original_qty = serializers.DecimalField(**QUANTITY, min_value=Decimal('0.000001'), required=False)
    origin_id = serializers.IntegerField(min_value=1, required=False)
    rule = serializers.ChoiceField(choices=['stuff-in', 'fabric-in', 'article-in', 'delivery',
              'production-transfer', 'delivery-dispatch', 'inventory-lot', 'bank-receipt', 'bank-payment', 'invoice'], required=False)

    def validate(self, data):
        fields = {'partner': ['master', 'role'], 'policy': ['item', 'method'], 'receipt-type': ['head', 'nature'],
                  'opening': ['line', 'reference', 'amount', 'quantity', 'rule']}
        if data['action'] == 'opening':
            if data.get('rule') in ('production-transfer', 'delivery-dispatch'):
                fields['opening'].append('origin_id')
            if data.get('rule') in ('bank-receipt', 'bank-payment', 'invoice'):
                data['quantity'] = Decimal('0')
        for field in fields[data['action']]:
            if field not in data:
                raise serializers.ValidationError({field: '请填写此项。'})
        return data


def opening_lot(book, actor, period, data, receipt, account):
    if not {'original_qty', 'balance_qty', 'balance_cost'} <= data.keys():
        raise ValidationError('请分开填写原净实收量、盘点结存量和批次结存金额。')
    qty, amount = data['balance_qty'], data['balance_cost']
    if (not qty) != (not amount) or max(qty, receipt.allocated_quantity) > data['original_qty']:
        raise ValidationError('未到票量或结存超过原净实收量，或库存量额不一致。')
    if qty:
        if not data.get('stock_line') or not data.get('location'):
            raise ValidationError('请指定期初存货分录及仓位。')
        line = get_object_or_404(VoucherLine, voucher__book=book, voucher__is_opening=True,
                                voucher__status='posted', voucher__voided_at=None, pk=data['stock_line'],
                                account=account, aux_links__item=receipt.material)
        prefix = f'opening:{line.pk}:'
        used = CostLot.objects.filter(book=book, source__startswith=prefix).aggregate(
            qty=Sum('quantity'), amount=Sum('amount'))
        if (used['qty'] or 0) + qty > line.quantity or (used['amount'] or 0) + amount > line.debit:
            raise ValidationError('批次合计超过原期初存货分录。')
    else:
        prefix = 'consumed:'
    CostLot.objects.create(book=book, material=receipt.material, receipt=receipt, location=data.get('location', ''),
                           quantity=qty, amount=amount, creator=actor, evidence=data['evidence'],
                           day=period.starts, source=prefix + str(receipt.pk))


def opening_source(book, actor, period, data, request):
    if book.opening_date != period.starts:
        raise ValidationError('请按已确认的启用月份承接期初。')
    line = get_object_or_404(VoucherLine, pk=data['line'], voucher__book=book, voucher__is_opening=True,
                            voucher__status='posted', voucher__voided_at=None)
    code = data['rule']
    from .opening_origins import inventory_lot, product
    if code == 'inventory-lot':
        return inventory_lot(book, period, actor, line, data)
    stock = code in ('fabric-in', 'stuff-in', 'article-in')
    goods = code in ('production-transfer', 'delivery-dispatch')
    advance = code in ('bank-receipt', 'bank-payment')
    family, account_code, side = ('supplier', '220202', 'credit')
    if code == 'production-transfer':
        family, account_code, side = 'project', '1405', 'debit'
    elif code == 'delivery-dispatch':
        family, account_code, side = 'project', '1406', 'debit'
    elif code == 'invoice':
        family, account_code, side = 'supplier', '220201', 'credit'
    elif code == 'bank-receipt':
        family, account_code, side = 'customer', '2204', 'credit'
        if configuration.effective(book, period.starts).get('sales', {}).get('split_advance'):
            raise ValidationError('已拆税预收须核实税额分录，不能按单行全额承接。')
    elif code == 'bank-payment':
        family, account_code, side = 'supplier', '1123', 'debit'
    elif code == 'delivery':
        family, account_code, side = 'customer', '1122', 'debit'
    item = line.aux_links.filter(category__code=family).first()
    if (not item and not goods) or line.account.code != account_code:
        raise ValidationError('期初分录与核算对象或业务科目不符。')
    material = phase4.item_for(book, data.get('item'), 'material') if stock else None
    if stock and not material:
        raise ValidationError('请指定暂估对应的存货。')
    key = 'opening:' + str(book.pk) + ':' + data['reference']
    existing = OpeningSource.objects.filter(book=book, reference=data['reference']).first()
    if existing:
        row = existing.generation
        if goods and row.source_pk != data['origin_id']:
            raise ValidationError('已承接的产品原始行不一致。')
        if (existing.line_id, row.rule.code, row.material_id, row.allocated_amount, row.allocated_quantity) != (
                line.pk, code, material.pk if material else None, data['amount'], data['quantity']):
            raise ValidationError('期初来源已登记且内容不同。')
        return row
    used = OpeningSource.objects.filter(line=line).aggregate(value=Sum('generation__allocated_amount'),
                                                            qty=Sum('generation__allocated_quantity'))
    if ((used['value'] or 0) + data['amount'] > getattr(line, side)
            or (line.quantity and (used['qty'] or 0) + data['quantity'] > line.quantity)):
        raise ValidationError('已超过原期初分录可分配额度。')
    accounts = {side: line.account_id}
    aux = {side: list(line.aux_links.values_list('item_id', flat=True))}
    unit = line.unit or 'kg'
    if stock:
        from .material_items import RULE_ARCHIVES
        if material.source_archive and material.source_archive != RULE_ARCHIVES[code]:
            raise ValidationError('存货档案与原采购类型不符。')
        account = configuration.stock_account(book, configuration.effective(book, period.starts), code, material)
        accounts['debit'], aux['debit'], unit = account.pk, [material.pk], account.unit
    identity, extra = product(book, period, data, request, line, accounts, aux) if goods else ({}, {})
    if advance:
        extra['advance_account'] = line.account_id
    row = VoucherGenerationLog.objects.create(
        voucher=line.voucher, creator=actor, rule=VoucherRule.objects.get(book=book, code=code),
        business_reference=data['reference'], idempotency_key=key, material=material,
        **identity, advance_amount=data['amount'] if advance else 0,
        allocated_amount=data['amount'], allocated_quantity=data['quantity'],
        partner_item=item.item if family != 'project' else None, partner=item.code if family != 'project' else '',
        source_values={**extra, 'opening_line': line.pk, 'finance_accounts': accounts, 'finance_aux': aux,
                       'opening_received': str(data.get('original_qty', data['quantity'])),
                       'invoice_unit': unit, 'project': item.code if family == 'project' and item else ''})
    if stock:
        policy = valuation.policy_for(material, period.starts)
        if policy and policy.method == 'lot':
            opening_lot(book, actor, period, data, row, account)
    OpeningSource.objects.create(book=book, reference=data['reference'], line=line, generation=row,
                                 creator=actor, evidence=data['evidence'])
    return row


class BindingSearch(serializers.Serializer):
    action = serializers.ChoiceField(choices=['find-partner', 'find-receipt'])
    period = serializers.IntegerField(min_value=1)
    search = serializers.CharField(required=False, allow_blank=True, max_length=100, default='')


def binding_candidates(book, period, request, data):
    from django.apps import apps
    from django.db.models import Exists, OuterRef
    from .models import ReceiptDecision
    from .source_adapters import SOURCES, source_queryset
    search = data['search']
    if data['action'] == 'find-partner':
        masters = source_queryset(apps.get_model('erp_base.SourceDyePCustomer'), request).exclude(old_is_stop=True)
        if search:
            masters = masters.filter(Q(old_customer_id__icontains=search) | Q(old_detail_cust_name__icontains=search)
                                     | Q(old_name_c__icontains=search))
        return [{'id': row.pk, 'label': f'{row.old_customer_id} · {row.old_detail_cust_name or row.old_name_c}'}
                for row in masters.order_by('old_customer_id', 'pk')[:60]]
    source = SOURCES['stuff-in'].head
    receipts = source_queryset(apps.get_model(source), request).filter(
        old_sheet_date__date__range=(period.starts, period.ends), old_sheet_kind__in=[11, 13])
    receipts = receipts.exclude(Exists(ReceiptDecision.objects.filter(book=book, head_id=OuterRef('pk'))))
    receipts = receipts.exclude(Exists(VoucherGenerationLog.objects.filter(
        voucher__book=book, source_model=source, source_pk=OuterRef('pk'), is_active=True)))
    if search:
        receipts = receipts.filter(Q(old_sheet_no__icontains=search) | Q(old_supplier_id__icontains=search))
    return [{'id': row.pk, 'label': f"{row.old_sheet_kind} 类 · {row.old_sheet_no} · {row.old_supplier_id or '无供应商'}"}
            for row in receipts.order_by('-old_sheet_kind', 'pk')[:60]]


class BindingView(FinanceView):
    @transaction.atomic
    def post(self, request):
        if request.data.get('action') in ('find-partner', 'find-receipt'):
            from .models import AccountingPeriod
            data = validated(BindingSearch, request.data)
            book = self.book()
            period = get_object_or_404(AccountingPeriod, pk=data['period'], book=book)
            return success(binding_candidates(book, period, request, data))
        data = validated(Approval, request.data)
        book = posting.lock_book(self.book().pk)
        period = posting.lock_period(book, data['period'])
        if data['action'] == 'partner':
            from django.apps import apps
            from .source_adapters import source_queryset
            get_object_or_404(source_queryset(apps.get_model('erp_base.SourceDyePCustomer'), request),
                              pk=data['master'])
            binding = partners.bind_partner(book, request.user, data['master'], data['role'], period.starts,
                                            data['evidence'], alias=data.get('alias', ''), item_id=data.get('item'))
            return success({'id': binding.pk, 'item': binding.item_id})
        if data['action'] == 'receipt-type':
            from django.apps import apps
            from .models import ReceiptDecision
            from .source_adapters import SOURCES, source_queryset
            head = get_object_or_404(source_queryset(apps.get_model(SOURCES['stuff-in'].head), request),
                                     pk=data['head'], old_sheet_kind__in=[11, 13])
            from django.utils import timezone
            if not head.old_sheet_date:
                raise ValidationError('入库单缺少业务日期。')
            posting.check_date(period, timezone.localdate(head.old_sheet_date))
            if VoucherGenerationLog.objects.filter(voucher__book=book, source_model=head._meta.label,
                                                    source_pk=head.pk, is_active=True).exists():
                raise ValidationError('原单已有财务凭证，请先核实原有处理。')
            if data['nature'] == 'purchase' and not (head.old_supplier_id or '').strip():
                raise ValidationError('自购入库缺少供应商。')
            row, _ = ReceiptDecision.objects.get_or_create(book=book, head=head, defaults={
                'nature': data['nature'], 'kind': head.old_sheet_kind, 'evidence': data['evidence'],
                'creator': request.user})
            if row.nature != data['nature'] or row.kind != head.old_sheet_kind:
                raise ValidationError('已有不同的入库性质确认记录。')
            return success({'id': row.pk})
        if data['action'] == 'opening':
            return success({'id': opening_source(book, request.user, period, data, request).pk})
        material = phase4.item_for(book, data['item'], 'material')
        from .inventory_mode import resolve_mode
        from .models import InventoryCostRun
        from django.db.models import Q
        monthly = resolve_mode(book,period.starts)
        if data['cost_by_batch'] and (not monthly or data['method']!='monthly'):
            raise ValidationError('按批号月均只能在统一计价月份使用。')
        if InventoryCostRun.objects.filter(period__book=book,status='confirmed').filter(
                Q(period__year__gt=period.year)|Q(period__year=period.year,period__month__gte=period.month)).exists():
            raise ValidationError('该生效范围已有确认结果。')
        if material.source_archive not in ('fabric', 'stuff', 'article') or (
                not monthly and material.source_archive == 'fabric' and data['method'] != 'lot'):
            raise ValidationError('应选正式物料档案，专批坯布须按批次计价。')
        if MaterialPolicy.objects.filter(material=material, start__gte=period.starts).exists():
            raise ValidationError('本月或后续期间已有生效政策。')
        if VoucherGenerationLog.objects.filter(material=material, is_active=True, voucher__voucher_date__gte=period.starts,
                                               rule__code__in=phase4.COST_SOURCES).exists():
            raise ValidationError('生效月份后已发生领用制证，请选择后续月份。')
        account = None
        if data.get('variance_account'):
            account = get_object_or_404(Account, pk=data['variance_account'], book=book,
                                        enabled=True, children__isnull=True, code__startswith='6')
            if not account.code.startswith(('64', '66')):
                raise ValidationError('请指定经批准的成本或差异明细科目。')
        policy = MaterialPolicy.objects.create(material=material, method=data['method'], start=period.starts,
                                               cost_by_batch=data['cost_by_batch'],
                                               variance_account=account, creator=request.user, evidence=data['evidence'])
        return success({'id': policy.pk})


class ReturnPair(serializers.Serializer):
    kind = serializers.ChoiceField(choices=['stuff-cost', 'article-cost', 'dye-cost'])
    issue_id = serializers.IntegerField(min_value=1)
    return_id = serializers.IntegerField(min_value=1)


class ValuationInput(serializers.Serializer):
    page = serializers.IntegerField(min_value=1, default=1)
    pairs = ReturnPair(many=True, required=False)
    action = serializers.ChoiceField(choices=['trial', 'confirm', 'receipt', 'move', 'reverse', 'list'])
    period = serializers.IntegerField(min_value=1)
    material_item = serializers.IntegerField(min_value=1)
    department = serializers.IntegerField(min_value=1, required=False)
    voucher_word = serializers.IntegerField(min_value=1, required=False)
    receipt = serializers.IntegerField(min_value=1, required=False)
    lot = serializers.IntegerField(min_value=1, required=False)
    run = serializers.IntegerField(min_value=1, required=False)
    origin = serializers.CharField(max_length=150, required=False)
    destination = serializers.CharField(max_length=150, required=False)
    reference = serializers.CharField(max_length=100, required=False)
    evidence = serializers.CharField(max_length=255, required=False)
    day = serializers.DateField(required=False)
    quantity = serializers.DecimalField(**QUANTITY, min_value=Decimal('0.000001'), required=False)

    def validate(self, data):
        required = {'confirm': ['run', 'voucher_word'], 'receipt': ['receipt', 'destination', 'evidence'],
                    'move': ['lot', 'origin', 'destination', 'quantity', 'day', 'reference', 'evidence'],
                    'reverse': ['lot', 'reference', 'day', 'evidence']}
        for key in required.get(data['action'], ()):
            if key not in data:
                raise serializers.ValidationError({key: '请填写此项。'})
        return data


class ValuationView(FinanceView):
    @transaction.atomic
    def post(self, request):
        data = validated(ValuationInput, request.data)
        book = posting.lock_book(self.book().pk)
        period = posting.lock_period(book, data['period'])
        from .inventory_mode import legacy_only
        legacy_only(period)
        material = phase4.item_for(book, data['material_item'], 'material')
        policy = valuation.policy_for(material, period.starts)
        mode = data['action']
        if not policy:
            raise ValidationError('该物料尚未批准计价政策。')
        lots = valuation.active_lots(book, period.ends).filter(material=material).filter(
            Q(receipt=None) | Q(receipt__is_active=True, receipt__voucher__status='posted', receipt__voucher__voided_at=None))
        if mode == 'list':
            from .models import LotMovement
            if policy.method != 'lot':
                return success({'method': policy.method, 'lots': [], 'page': data['page'], 'total': 0})
            from django.db.models import Prefetch
            active_moves = LotMovement.objects.filter(day__lte=period.ends).filter(
                Q(generation=None) | Q(generation__is_active=True))
            offset = (data['page'] - 1) * 100
            ordered = lots.order_by('-pk').prefetch_related(Prefetch('moves', queryset=active_moves, to_attr='flows'))
            positions = []
            for lot in ordered[offset:offset + 100]:
                for location, (qty, amount) in valuation.locations(lot, lot.flows).items():
                    if qty:
                        positions.append({'id': lot.pk, 'source': lot.source, 'origin': location,
                                          'quantity': str(qty), 'amount': str(amount)})
            return success({'method': policy.method, 'lots': positions, 'page': data['page'], 'total': lots.count()})
        if mode in ('trial', 'confirm'):
            if mode == 'confirm' and not request.finance_grant.allows('finance_period_end:cost'):
                raise ValidationError('缺少领用制证权限。')
            run = (valuation.trial(book, period, policy, request.user, data.get('pairs')) if mode == 'trial' else
                   valuation.confirm(book, period, policy, request.user, data))
            vouchers = list(run.vouchers.order_by('pk').values_list('pk', flat=True))
            return success({'id': run.pk, 'voucher': vouchers[0] if vouchers else None, 'vouchers': vouchers,
                            **run.snapshot})
        if period.inventory_closed:
            raise ValidationError('库存已关账，不得修改本期批次流转。')
        if policy.method != 'lot':
            raise ValidationError('仅批次计价允许此操作。')
        if mode == 'receipt':
            row = generation.match_log(book, data['receipt'], {'stuff-in', 'article-in', 'fabric-in'})
            if (row.material_id != material.pk or row.voucher.is_opening or row.allocated_quantity <= 0
                    or not row.source_line_pk or row.voucher.voucher_date > period.ends
                    or row.voucher.voucher_date < policy.start or row.allocations.filter(is_active=True).exists()):
                raise ValidationError('请核实原采购入库明细、物料、启用期和已分配额度。历史余额请按期初承接。')
            lot, _ = CostLot.objects.get_or_create(
                book=book, source=f'{row.source_model}:{row.source_line_pk}',
                defaults=dict(receipt=row, material=material, creator=request.user, day=row.voucher.voucher_date,
                              location=data['destination'], quantity=row.allocated_quantity, amount=row.allocated_amount,
                              evidence=data['evidence']))
            if lot.receipt_id != row.pk or lot.location != data['destination']:
                raise ValidationError('原始来源已有不同批次登记。')
            return success({'id': lot.pk})
        lot = get_object_or_404(lots, pk=data['lot'])
        posting.check_date(period, data['day'])
        operation = valuation.relocate if mode == 'move' else valuation.reverse_move
        movement = operation(lot, data['day'], request.user, data)
        return success({'id': movement.pk, 'amount': str(movement.amount)})
