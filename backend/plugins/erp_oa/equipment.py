from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from plugins.erp_finance import cashbook, configuration, generation, phase4, posting
from plugins.erp_finance.models import Account, AccountBook, AuxItem, VoucherGenerationLog, VoucherRuleLine
from system.models import Dept
from system.roles import effective_roles
from . import attachments, engine, finance_bridge as finance, forms
from .equipment_models import AcceptedEquipment, EquipmentAcceptance, EquipmentLine, EquipmentOrder
from .models import OaAttachment


class LineInput(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    spec = serializers.CharField(max_length=100, allow_blank=True, default='')
    unit = serializers.CharField(max_length=16)
    quantity = serializers.IntegerField(min_value=1)
    price = serializers.DecimalField(max_digits=18, decimal_places=4, min_value=Decimal('0.0001'))
    tax = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0), default=Decimal(0))
    installation = serializers.BooleanField(default=False)


class OrderInput(serializers.Serializer):
    book = serializers.PrimaryKeyRelatedField(queryset=AccountBook.objects.all())
    supplier = serializers.PrimaryKeyRelatedField(queryset=AuxItem.objects.filter(enabled=True, category__code='supplier'))
    department = serializers.PrimaryKeyRelatedField(queryset=Dept.objects.filter(status=True))
    contract = serializers.CharField(max_length=100, allow_blank=True, default='')
    expected = serializers.DateField(allow_null=True, required=False)
    lines = LineInput(many=True, allow_empty=False)

    def validate(self, attrs):
        if attrs['supplier'].category.book_id != attrs['book'].pk:
            raise serializers.ValidationError('供应商与账套不一致。')
        return attrs


def total(rows):
    return sum(generation.cents(row['quantity'] * row['price']) + row['tax'] for row in rows)


def purchase(data, instance=None):
    form = OrderInput(data=data)
    form.is_valid(raise_exception=True)
    values = form.validated_data
    rows = values.pop('lines')
    amount = total(rows)
    if instance:
        order, _ = EquipmentOrder.objects.update_or_create(instance=instance, defaults=values)
        order.lines.all().delete()
        EquipmentLine.objects.bulk_create([EquipmentLine(order=order, **line) for line in rows])
        instance.amount = amount
        instance.save(update_fields=['amount'])
    return amount


def receiver(user):
    return user.is_superuser or effective_roles(user).filter(key='oa_equipment_receiver').exists()


def can_receive(user, order):
    return user.is_superuser or (receiver(user) and user.dept_id == order.department_id)


def can_confirm(user, grant):
    return bool(grant and grant.allows('finance_generation:generate') and (
        user.is_superuser or effective_roles(user).filter(key='oa_finance_reviewer').exists()))


def may_undo(grant, voucher):
    action = 'release' if voucher.status == 'posted' else 'withdraw'
    return grant.allows('finance_generation:' + action)


def confirmation_books(user):
    return [book.pk for book in AccountBook.objects.all() if can_confirm(user, finance.grant(user, book))]


def available(user):
    query = EquipmentOrder.objects.filter(instance__status='approved')
    if user.is_superuser:
        return query
    scope = Q(book_id__in=confirmation_books(user))
    if receiver(user):
        scope |= Q(department_id=user.dept_id)
    return query.filter(scope)


def occupied(line):
    used = line.receipts.filter(acceptance__status__in=['submitted', 'confirmed'])
    return used.aggregate(qty=Sum('quantity', default=0), amount=Sum('amount', default=0))


def set_asset(row, data, actor):
    row.serial = finance.short_text(data.get('serial', ''), 255)
    for field, entity in [('machine', 'erp_base_sourcedyepmachine'), ('computer', 'erp_base_sourcedyeitmanage')]:
        key = data.get(field)
        value = forms.clean_value({'kind':'erp_ref','entity':entity}, key, actor, True, None) if key else None
        setattr(row, field + '_id', value)


@transaction.atomic
def receive(pk, actor, data):
    order = get_object_or_404(EquipmentOrder.objects.select_for_update(), instance_id=pk, instance__status='approved')
    if not can_receive(actor, order):
        raise PermissionDenied('需要使用部门的设备验收权限。')
    receipt = order.acceptances.create(day=serializers.DateField().run_validation(data.get('day')),
                                       creator=actor, dept_belong=actor.dept)
    lines = finance.input_rows(data, 'lines')
    if not lines:
        raise ValidationError('请选择本次验收的设备。')
    seen = set()
    count = serializers.IntegerField(min_value=1)
    for item in lines:
        line = get_object_or_404(order.lines.select_for_update(), pk=count.run_validation(item.get('line')))
        if line.pk in seen:
            raise ValidationError('同一采购行请合并验收。')
        seen.add(line.pk)
        previous = occupied(line)
        qty = count.run_validation(item.get('quantity'))
        received = count.run_validation(item.get('received'))
        remaining = line.quantity - previous['qty']
        if qty > min(received, remaining):
            raise ValidationError(f'{line.name} 合格量超过实收量或剩余可验量 {remaining}。')
        amount = (generation.cents(line.price * line.quantity) - previous['amount']
                  if qty == remaining else generation.cents(line.price * qty))
        if amount <= 0:
            raise ValidationError('验收净额须大于零，请核对数量和单价。')
        row = AcceptedEquipment(acceptance=receipt, line=line, received=received, quantity=qty, amount=amount)
        set_asset(row, item, actor)
        row.save()
    for file_id in attachments.reference_ids(data.get('files', []), actor, None):
        OaAttachment.objects.create(instance=order.instance, field_key=receipt.number, file_id=file_id)
    engine.log(order.instance, 'equipment_submitted', actor, receipt=receipt.number)
    return receipt


def estimate_credit(book, day):
    lines = VoucherRuleLine.objects.filter(rule__book=book, rule__code='invoice', rule__enabled=True,
                                           component='estimate', side='D')
    try:
        line = lines.get()
    except (VoucherRuleLine.DoesNotExist, VoucherRuleLine.MultipleObjectsReturned):
        raise ValidationError(f'请为账套“{book.name}”配置唯一的采购到票暂估借方分录。')
    settings = configuration.effective(book, day)
    account_id = settings.get('rules', {}).get(str(line.pk), {}).get('account', line.account_id)
    credit = Account.objects.filter(book=book, pk=account_id, enabled=True, children__isnull=True).first()
    if not credit:
        raise ValidationError(f'请为账套“{book.name}”的采购到票规则指定已启用的暂估应付末级科目。')
    dimensions = configuration.dimensions(settings, credit)
    if dimensions is not None and 'supplier' not in dimensions:
        raise ValidationError(f'账套“{book.name}”的暂估科目 {credit.code} 未启用供应商核算。')
    return credit


def estimate(receipt, actor, choices, voucher_word):
    order = receipt.order
    book = order.book
    period = cashbook.open_on(book, receipt.day)
    word = posting.voucher_word(book, voucher_word)
    credit = estimate_credit(book, receipt.day)
    rows = list(receipt.lines.select_related('line'))
    picks = {item['id']:item for item in choices}
    if set(picks) != {row.pk for row in rows} or len(choices) != len(rows):
        raise ValidationError('请逐行确认设备入账科目。')
    lines, logs = [], []
    for row in rows:
        choice = picks[row.pk]
        code = '1604' if row.line.installation else '1601'
        account = Account.objects.filter(book=book, pk=choice.get('account'), enabled=True,
                                         children__isnull=True, code__startswith=code).first()
        if not account:
            raise ValidationError(f'请选择账套“{book.name}”中 {code} 下已启用的入账明细科目。')
        aux = serializers.ListField(child=serializers.IntegerField(min_value=1)).run_validation(choice.get('aux', []))
        reference = f'{order.instance.number} {receipt.number} {row.line.name} {row.line.spec}'.strip()[:100]
        lines.extend([dict(account=account.pk, debit=row.amount, aux_items=aux, summary=reference),
                      dict(account=credit.pk, credit=row.amount, aux_items=[order.supplier_id], summary=reference)])
        row.account = account
        row.save(update_fields=['account'])
        row.aux_items.set(aux)
        logs.append(dict(source_model=receipt._meta.label, source_pk=receipt.pk, source_line_pk=row.pk,
            source_number=receipt.number, business_reference=reference, partner=order.supplier.code,
            allocated_amount=row.amount, allocated_quantity=row.quantity, idempotency_key=f'equipment-in:{row.pk}',
            source_values={'invoice_unit':row.line.unit, 'order_id':order.pk,
                'finance_accounts':{'debit':account.pk, 'credit':credit.pk},
                'finance_aux':{'debit':aux, 'credit':[order.supplier_id]}}))
    voucher = phase4.mechanism(book, period, word, actor, 'equipment-in', '设备验收 '+receipt.number,
                               lines, logs, receipt.day)
    voucher.attachment_count = order.instance.attachments.filter(field_key=receipt.number).count()
    voucher.save(update_fields=['attachment_count'])
    return voucher


@transaction.atomic
def handle(pk, actor, action, data):
    source = get_object_or_404(EquipmentAcceptance, pk=pk)
    order = source.order
    if action in ('confirm', 'return', 'withdraw'):
        grant = finance.grant(actor, order.book)
        if not can_confirm(actor, grant):
            raise PermissionDenied('需要本账套财务审核和业务制证权限。')
        posting.lock_book(order.book_id)
    elif action not in ('cancel', 'identify') or not can_receive(actor, order):
        raise PermissionDenied('需要设备验收权限。')
    EquipmentOrder.objects.select_for_update().get(pk=order.pk)
    receipt = EquipmentAcceptance.objects.select_for_update().get(pk=pk)
    if action == 'identify' and receipt.status == 'confirmed':
        row = get_object_or_404(receipt.lines, pk=data.get('id'))
        set_asset(row, data, actor)
        row.save(update_fields=['serial', 'machine', 'computer'])
    elif action == 'withdraw' and receipt.status == 'confirmed':
        if not may_undo(grant, receipt.voucher):
            raise PermissionDenied('缺少撤销制证或冲销后释放权限。')
        receipt.reason = finance.short_text(data.get('reason', ''), 255)
        generation.withdraw(order.book_id, receipt.voucher_id, actor, receipt.reason, equipment=True,
                            after_red=receipt.voucher.status == 'posted')
        receipt.status = 'withdrawn'
    elif receipt.status != 'submitted':
        raise ValidationError('该验收单已处理。')
    elif action == 'confirm':
        receipt.voucher = estimate(receipt, actor, finance.input_rows(data, 'lines'), data.get('voucher_word'))
        receipt.status = 'confirmed'
    elif action in ('return', 'cancel'):
        receipt.reason = serializers.CharField(max_length=255).run_validation(data.get('reason'))
        receipt.status = 'returned' if action == 'return' else 'canceled'
    else:
        raise ValidationError('请先完成财务确认。')
    if action != 'identify':
        receipt.handled_by = actor
        receipt.save()
    engine.log(order.instance, 'equipment_'+action, actor, receipt=receipt.number, comment=receipt.reason)
    return receipt


def validate_estimate(log):
    ok = AcceptedEquipment.objects.filter(pk=log.source_line_pk, acceptance_id=log.source_pk,
        acceptance__status='confirmed', acceptance__voucher=log.voucher, amount=log.allocated_amount,
        quantity=log.allocated_quantity, account_id=log.source_values['finance_accounts']['debit']).exists()
    if not ok:
        raise ValidationError('设备验收记录与暂估凭证不符。')


def details(order, user):
    result = dict(OrderInput(order).data)
    result.update(id=order.pk, instance=order.instance_id, number=order.instance.number, book_name=order.book.name,
                  supplier_name=order.supplier.name, department_name=order.department.name, receipts=[])
    for index, (row, line) in enumerate(zip(result['lines'], order.lines.all()), 1):
        quantities = line.receipts.aggregate(
            waiting=Sum('quantity', filter=Q(acceptance__status='submitted'), default=0),
            confirmed=Sum('quantity', filter=Q(acceptance__status='confirmed'), default=0))
        row.update(id=line.pk, number=index, remaining=line.quantity-sum(quantities.values()), **quantities)
    if order.instance.status != 'approved':
        return result
    result['receive'] = can_receive(user, order)
    grant = finance.grant(user, order.book)
    result['confirm'] = can_confirm(user, grant)
    can_view = result['can_view_voucher'] = bool(grant and grant.allows('finance_vouchers:detail'))
    for receipt in order.acceptances.select_related('creator','handled_by','voucher').order_by('-pk'):
        files = order.instance.attachments.filter(field_key=receipt.number)
        voucher = finance.voucher_summary(receipt.voucher) if receipt.voucher_id else None
        undo = ''
        if result['confirm'] and receipt.status == 'confirmed' and may_undo(grant, receipt.voucher):
            if voucher['reversed']:
                undo = 'release'
            elif receipt.voucher.status == 'draft' and not receipt.voucher.voided_at:
                undo = 'withdraw'
        result['receipts'].append(dict(id=receipt.pk, number=receipt.number, day=receipt.day,
            actor=str(receipt.creator), status=receipt.status, reason=receipt.reason,
            handler=str(receipt.handled_by or ''), files=list(files.values('file_id','file__name')),
            undo=undo, voucher=voucher if can_view else None,
            lines=[dict(id=row.pk, line=row.line_id, name=row.line.name, spec=row.line.spec,
                        installation=row.line.installation, serial=row.serial, machine=row.machine_id,
                        computer=row.computer_id, received=row.received, quantity=row.quantity, amount=row.amount,
                        account=row.account_id, aux=list(row.aux_items.values_list('pk',flat=True)))
                   for row in receipt.lines.select_related('line')]))
    from .equipment_payment import details as payment_details
    payment_details(order, user, result, grant)
    return result
