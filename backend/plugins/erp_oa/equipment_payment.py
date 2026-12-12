from decimal import Decimal

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from plugins.erp_finance import generation, trade_invoices
from plugins.erp_finance.models import VoucherGenerationLog
from . import engine, finance_bridge as fb
from .equipment_models import EquipmentOrder
from .finance_models import EquipmentPaymentAllocation, OaPayment
from .models import OaTemplate


def orders_for(user):
    from .api import visible
    return EquipmentOrder.objects.filter(instance__in=visible(user), instance__status='approved')


def estimates(order):
    return VoucherGenerationLog.objects.filter(
        rule__code='equipment-in', voucher__book=order.book, is_active=True, voucher__voided_at__isnull=True,
        source_pk__in=order.acceptances.filter(status='confirmed').values('pk'))


def targets(order):
    return VoucherGenerationLog.objects.filter(matched__in=estimates(order), rule__code='invoice',
        is_active=True, partner=order.supplier.code, voucher__voided_at__isnull=True).select_related('matched','rule')


def options(order):
    return [dict(id=log.pk, label=f'{log.business_reference} · {log.matched.business_reference}', available=left)
            for log in targets(order) if (left := generation.open_amount(log)) > 0]


class PlanRow(serializers.Serializer):
    match = serializers.IntegerField(min_value=1)
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal('0.01'))


def save_plan(form, data):
    form.allocations.all().delete()
    if not form.equipment_order_id:
        return
    rows = PlanRow(many=True).run_validation(data.get('allocations', []))
    if len({row['match'] for row in rows}) != len(rows):
        raise ValidationError('同一设备应付来源只可填写一行。')
    for row in rows:
        get_object_or_404(targets(form.equipment_order),pk=row['match'])
        EquipmentPaymentAllocation.objects.create(request=form,source_id=row['match'],amount=row['amount'])
    validate(form)


def validate(form):
    reason = plan_error(form)
    if reason:
        raise ValidationError(reason)


def plan_error(form):
    plan = list(form.allocations.select_related('source__rule'))
    if form.prepayment:
        if plan or not form.amount or form.amount > form.equipment_order.instance.amount:
            return '设备预付须在批准采购金额内，不能同时核销发票。'
        order = form.equipment_order
        paid = VoucherGenerationLog.objects.filter(voucher__book=order.book, is_active=True,
            voucher__voided_at__isnull=True, source_values__equipment_order=order.pk,
            rule__code__in=['bank-payment','cash-payment'])
        total = sum(row.allocated_amount if row.matched_id else row.advance_amount for row in paid)
        if form.amount + total > order.instance.amount:
            return '累计付款超过批准的采购金额。'
        return
    if not plan or sum(row.amount for row in plan) != form.amount:
        return '拟核销合计须等于本次申请金额。'
    available = {row.pk:generation.open_amount(row) for row in targets(form.equipment_order)}
    if any(row.amount > available.get(row.source_id, 0) for row in plan):
        return '原设备应付已失效或余额不足，请按最新余额重新申请。'


def advances(order):
    return VoucherGenerationLog.objects.filter(voucher__book=order.book, is_active=True,
        voucher__voided_at__isnull=True, source_values__equipment_order=order.pk,
        rule__code__in=['bank-payment','cash-payment'], advance_amount__gt=0)


def details(order, user, result):
    from .api import visible
    from .equipment import can_confirm
    can_view = fb.can_view_voucher(user, order.book)
    grant = fb.grant(user, order.book)
    result['invoice_actions'] = [code for code in ('invoices','invoice-add','invoice-confirm','invoice-void')
        if grant and grant.allows('finance_generation:' + code) and grant.allows('finance_vouchers:reference')
        and (code != 'invoice-confirm' or grant.allows('finance_generation:links'))]
    if visible(user).filter(pk=order.instance_id).exists():
        template = OaTemplate.objects.filter(code='pay-request', finance_kind='payment').first()
        if template and engine.can_start(template,user):
            result['payment_template'] = template.pk
    if not (result.get('payment_template') or can_view or can_confirm(user,order.book)):
        return
    by_line = {line['id']:line for line in result['lines']}
    received = {line['id']:line['line'] for r in result['receipts'] for line in r['lines']}
    sources = list(estimates(order))
    remaining = trade_invoices.open_quantities(sources,purchase=True)
    for line in by_line.values():
        line.update(invoiced=0, estimate=0, payable=0, posted_payable=0)
    for log in sources:
        row = by_line[received[log.source_line_pk]]
        row['invoiced'] += log.allocated_quantity - remaining[log.pk]
        row['estimate'] += log.allocated_amount - generation.active_amount(
            generation.estimate_allocations(log),'estimate_cleared')
    invoices = []
    matched = targets(order).select_related('voucher')
    applications = {p.voucher_id: dict(id=p.instance_id, number=p.instance.number)
                    for p in OaPayment.objects.filter(status='paid', instance__in=visible(user),
                        voucher__generation_rows__matched__in=matched).select_related('instance')}
    for log in matched:
        row = by_line[received[log.matched.source_line_pk]]
        left = generation.open_amount(log)
        row['payable'] += left
        if log.voucher.status == 'posted':
            row['posted_payable'] += generation.open_amount(log,posted=True)
        invoices.append(dict(id=log.pk, number=log.business_reference, receipt=log.matched.source_number,
            line=row['number'], name=row['name'], amount=log.allocated_amount, remaining=left,
            voucher=fb.voucher_summary(log.voucher) if can_view else None,
            payments=[dict(amount=p.allocated_amount, application=applications.get(p.voucher_id),
                journal=p.voucher.lines.filter(
                    cash_journal__isnull=False).values_list('cash_journal__pk',flat=True).first() if can_view else None,
                voucher=fb.voucher_summary(p.voucher) if can_view else None,
                purpose=p.rule.name) for p in log.allocations.filter(is_active=True).select_related('voucher','rule')]))
    result['invoices'] = invoices
    result['advances'] = [dict(amount=a.advance_amount, remaining=generation.open_amount(a),
        number=a.business_reference, voucher=fb.voucher_summary(a.voucher) if can_view else None) for a in advances(order)]
