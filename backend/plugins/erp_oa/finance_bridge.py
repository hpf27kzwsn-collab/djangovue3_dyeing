from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Sum
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from plugins.erp_finance import access
from plugins.erp_finance.integration_models import VoucherGenerationLog
from plugins.erp_finance.models import Account, AccountBook, AuxItem, Voucher
from system.models import Dept, Role
from system.roles import effective_roles, users_for_roles

from . import engine, notify
from .finance_models import OaExpenseLine, OaExpenseType, OaFinanceRequest, OaLoanOffset, OaPayment
from .models import OaInstance

ZERO = Decimal('0.00')
FINANCE_KINDS = {'loan', 'expense', 'payment'}
SOURCE = 'erp_oa.OaInstance'


def amount(value, *, allow_zero=False):
    return serializers.DecimalField(max_digits=18, decimal_places=2,
                                    min_value=ZERO if allow_zero else Decimal('0.01')).run_validation(value)


def short_text(value, size=100):
    return serializers.CharField(max_length=size, allow_blank=True).run_validation(value)


def date_value(value):
    return serializers.DateField().run_validation(value) if value else None


def grant(user, book):
    return access.grant_for(user, access.access_value(access.access_record(book.code)))


def cashier(user):
    return user.is_superuser or effective_roles(user).filter(key='oa_cashier').exists()


def authorized_books(user):
    books = AccountBook.objects.all()
    if user.is_superuser:
        return books
    return books.filter(pk__in=[book.pk for book in books if grant(user, book)])


def require_cashier(actor, book, *, purpose):
    if not cashier(actor):
        raise PermissionDenied('需要 OA 出纳权限。')
    permission = grant(actor, book)
    if not permission or not any(permission.allows(code) for code in purpose):
        raise PermissionDenied('没有此账套的资金或制证权限。')
    return permission


def uses_header_amount(mode, partner):
    return mode == 'loan' or (mode == 'payment' and bool(partner))


def input_rows(data, field):
    try:
        return serializers.ListField(child=serializers.DictField()).run_validation(data.get(field, []))
    except serializers.ValidationError as exc:
        raise serializers.ValidationError({field: exc.detail}) from exc


def preview_amount(mode, data):
    if uses_header_amount(mode, data.get('partner')):
        value = data.get('amount')
        return ZERO if value in (None, '') else amount(value)
    return sum((amount(row['amount']) for row in input_rows(data, 'lines') if row.get('amount') not in (None, '')), ZERO)


def line_department(value, current=None):
    if value in (None, ''):
        return None
    field = serializers.IntegerField(min_value=1)
    try:
        key = field.run_validation(value)
    except serializers.ValidationError as exc:
        raise serializers.ValidationError({'dept': exc.detail}) from exc
    if key != current and not Dept.objects.filter(pk=key, status=True).exists():
        raise serializers.ValidationError({'dept': '请选择已启用的部门。'})
    return key


def trips(user):
    return OaInstance.objects.filter(template__code='travel', template__kind='form',
                                     initiator=user, status='approved').order_by('-submitted_at')


def trip_summary(item):
    return {'id': item.pk, 'number': item.number, **{
        key: item.form_data.get(key) for key in ('date_range', 'destination', 'reason', 'budget')}}


def trip_for(instance, pk):
    if pk is None:
        return None
    if instance.template.finance_kind != 'expense':
        raise ValidationError('仅费用报销可以关联出差。')
    return get_object_or_404(trips(instance.initiator), pk=serializers.IntegerField(min_value=1).run_validation(pk))


def trip_expenses(item, visible):
    groups = {}
    claims = visible.filter(finance__travel_instance=item).select_related('finance__book')
    for claim in claims:
        form = claim.finance
        group = groups.setdefault(form.book_id, dict(book=form.book.name, currency=form.book.currency,
            running=ZERO, approved=ZERO, offset=ZERO, paid=ZERO, rows=[]))
        paid = claim.payments.filter(status='paid').first()
        declared, approved = declared_amount(form), approved_amount(form)
        if claim.status == 'running':
            group['running'] += declared
        if claim.status == 'approved':
            group['approved'] += approved
            if paid:
                group['offset'] += approved - paid.paid_amount
                group['paid'] += paid.paid_amount
        group['rows'].append(dict(id=claim.pk, number=claim.number, title=claim.title,
            status=claim.get_status_display(), pay=claim.pay_status, declared=declared,
            approved=approved if claim.status == 'approved' else None, paid=paid.paid_amount if paid else None))
    return list(groups.values())


def can_view_voucher(user, book):
    permission = grant(user, book)
    return bool(permission and permission.allows('finance_vouchers:detail'))


def save_request(instance, data):
    if not isinstance(data, dict):
        raise ValidationError('财务单据内容无效。')
    mode = instance.template.finance_kind
    book = get_object_or_404(AccountBook, pk=data.get('book'))
    partner = None
    if mode == 'payment' and data.get('partner'):
        partner = get_object_or_404(AuxItem, pk=data['partner'], category__book=book,
                                    category__code='supplier', enabled=True)
    from . import equipment_payment
    order = None
    if data.get('equipment_order'):
        order = get_object_or_404(equipment_payment.orders_for(instance.initiator),
                                  pk=data['equipment_order'], book=book, supplier=partner)
    header_amount = uses_header_amount(mode, partner)
    declared = amount(data['amount']) if header_amount and data.get('amount') not in (None, '') else None
    form, _ = OaFinanceRequest.objects.update_or_create(instance=instance, defaults={
        'equipment_order':order,
        'prepayment':bool(order and serializers.BooleanField().run_validation(data.get('prepayment',False))),
        'travel_instance': trip_for(instance, data.get('travel_instance')),
        'book': book, 'partner': partner, 'amount': declared, 'due_date': date_value(data.get('due_date')),
        'payee': short_text(data.get('payee', '')) if mode == 'payment' and not partner else '',
        'reference': short_text(data.get('reference', '')),
    })
    equipment_payment.save_plan(form, data)
    active = instance.status == 'returned'
    form.lines.all().delete()
    form.offsets.all().delete()
    try:
        with transaction.atomic():
            if not header_amount:
                for index, row in enumerate(input_rows(data, 'lines'), 1):
                    expense = get_object_or_404(OaExpenseType, pk=row.get('expense_type'), book=book, enabled=True)
                    declared = amount(row.get('amount'))
                    OaExpenseLine.objects.create(
                        request=form, line_no=index, expense_type=expense, dept_id=line_department(row.get('dept')),
                        occur_date=date_value(row.get('occur_date')), amount=declared, approved_amount=declared,
                        invoice_no=short_text(row.get('invoice_no', ''), 80).upper(), invoice_active=active,
                        summary=short_text(row.get('summary', ''), 160),
                    )
            if mode == 'expense':
                for offset in input_rows(data, 'offsets'):
                    loan = get_object_or_404(OaInstance, pk=offset.get('loan'), initiator=instance.initiator,
                                             template__finance_kind='loan', pay_status='paid', finance__book=book)
                    OaLoanOffset.objects.create(claim=form, loan=loan, amount=amount(offset.get('amount')))
    except IntegrityError as exc:
        raise ValidationError('发票号码或冲借款明细重复。') from exc
    instance.amount = form.amount if header_amount else declared_amount(form)
    instance.save(update_fields=['amount', 'update_datetime'])


def declared_amount(form):
    return form.lines.aggregate(total=Sum('amount'))['total'] or ZERO


def approved_amount(form):
    return form.amount if form.amount is not None else form.lines.aggregate(total=Sum('approved_amount'))['total'] or ZERO


def check_offsets(form):
    rows = list(form.offsets.select_related('loan').order_by('loan_id'))
    total = sum((offset.amount for offset in rows), ZERO)
    if total > approved_amount(form):
        raise ValidationError('冲借款合计超过核定金额。')
    for offset in rows:
        if offset.amount > balance(offset.loan):
            raise ValidationError('所选借款余额不足，请调整本次冲借款金额。')
    return total


def submit(instance):
    form = get_object_or_404(OaFinanceRequest, instance=instance)
    trip_for(instance, form.travel_instance_id)
    if form.equipment_order_id:
        from .equipment_payment import validate
        validate(form)
    if not approved_amount(form) or (instance.template.finance_kind == 'payment' and not form.partner and not form.payee):
        raise ValidationError('请填写收款信息和正数金额。')
    check_offsets(form)
    try:
        with transaction.atomic():
            form.lines.update(invoice_active=True)
    except IntegrityError as exc:
        raise ValidationError('报销发票号码已被占用。') from exc
    instance.amount = declared_amount(form) if form.amount is None else form.amount


def edit_lines(instance, actor, task, rows):
    form = instance.finance
    current = {line.pk: line for line in form.lines.all()}
    entries = input_rows({'lines': rows}, 'lines')
    id_field = serializers.IntegerField(min_value=1)
    ids = [id_field.run_validation(row.get('id')) for row in entries]
    if set(ids) != set(current) or len(ids) != len(current):
        raise ValidationError('财务审核仅能调整现有费用明细。')
    before = line_rows(form)
    for line_id, entry in zip(ids, entries):
        line = current[line_id]
        expense_type = serializers.IntegerField(min_value=1).run_validation(entry.get('expense_type'))
        if expense_type != line.expense_type_id:
            line.expense_type = get_object_or_404(OaExpenseType, book=form.book, pk=expense_type, enabled=True)
        line.dept_id = line_department(entry.get('dept'), current=line.dept_id)
        line.approved_amount = amount(entry.get('approved_amount'), allow_zero=True)
        line.tax_amount = amount(entry.get('tax_amount', '0'), allow_zero=True)
        if line.tax_amount > line.approved_amount:
            raise ValidationError('进项税额不能超过核定金额。')
        line.tax_account = None
        if line.tax_amount:
            line.tax_account = Account.objects.filter(
                book=form.book, code__in=('22210101','222105'), enabled=True, children__isnull=True,
            ).filter(pk=entry['tax_account']).first() if entry.get('tax_account') else Account.objects.filter(
                book=form.book, code='22210101', enabled=True, children__isnull=True,
            ).first()
            if not line.tax_account:
                raise ValidationError('请选择本账套启用的进项税科目。')
        line.save(update_fields=['expense_type','dept','approved_amount','tax_amount','tax_account','update_datetime'])
    check_offsets(form)
    after = line_rows(form)
    if after != before:
        engine.log(instance, 'fields_edited', actor, task, before=before, after=after)


def line_rows(form):
    return [
        {'id': line.pk, 'expense_type': line.expense_type_id, 'dept': line.dept_id,
         'occur_date': line.occur_date.isoformat() if line.occur_date else None,
         'amount': str(line.amount), 'approved_amount': str(line.approved_amount),
         'tax_amount': str(line.tax_amount), 'tax_account': line.tax_account_id,
         'invoice_no': line.invoice_no, 'summary': line.summary,
         'expense_type_name': line.expense_type.name, 'dept_name': line.dept.name if line.dept else '',
         'tax_account_code': line.tax_account.code if line.tax_account else '',
         'tax_account_name': line.tax_account.name if line.tax_account else ''}
        for line in form.lines.select_related('expense_type', 'dept', 'tax_account')
    ]


def payment_amounts(form, offset_total):
    approved = approved_amount(form)
    return {'approved_amount': approved, 'offset_total': offset_total, 'payable_amount': approved - offset_total}


def available(source):
    from plugins.erp_finance.generation import open_amount
    return open_amount(source) if source.is_active else ZERO


def details(instance):
    form = OaFinanceRequest.objects.filter(instance=instance).select_related('book', 'partner').first()
    if form is None:
        return None
    payment = instance.payments.filter(status='paid').select_related('voucher__voucher_word').first()
    offsets = [{'loan_id': row.loan_id, 'loan_number': row.loan.number, 'amount': row.amount}
               for row in form.offsets.select_related('loan').order_by('loan_id')]
    offset_total = sum((row['amount'] for row in offsets), ZERO)
    return {'book': form.book_id, 'book_name': form.book.name, 'partner': form.partner_id,
            'partner_name': f'{form.partner.code} {form.partner.name}' if form.partner else '',
            'amount': form.amount, 'declared_amount': instance.amount,
            'due_date': form.due_date, 'payee': form.payee, 'reference': form.reference,
            'equipment_order':form.equipment_order_id, 'prepayment':form.prepayment,
            'order_number':form.equipment_order.instance.number if form.equipment_order_id else None,
            'allocations':[dict(match=a.source_id, amount=a.amount, number=a.source.business_reference,
                                source=a.source.matched.business_reference, available=available(a.source))
                           for a in form.allocations.select_related('source__matched','source__rule')],
            'travel_instance': form.travel_instance_id,
            'travel': trip_summary(form.travel_instance) if form.travel_instance_id else None,
            'finance_kind': instance.template.finance_kind, 'lines': line_rows(form), 'offsets': offsets,
            **payment_amounts(form, offset_total), 'paid_amount': payment.paid_amount if payment else None,
            'voucher': voucher_summary(payment.voucher) if payment else None}


def voucher_summary(voucher):
    return {'id': voucher.pk, 'number': (f'{voucher.voucher_word.name}-{voucher.voucher_no}'
                                       if voucher.voucher_no else f'草稿 #{voucher.pk}'),
            'status': voucher.get_status_display(), 'book': voucher.book_id,
            'reversed': voucher.status == Voucher.Status.POSTED and voucher.corrections.filter(
                correction=Voucher.Correction.RED, status=Voucher.Status.POSTED, voided_at__isnull=True).exists()}


def finish(instance, state, actor):
    if state in ('withdrawn','terminated'):
        instance.finance.lines.update(invoice_active=False)
    elif state == 'approved':
        form = instance.finance
        if approved_amount(form) <= ZERO:
            raise ValidationError('核定合计须大于零。')
        check_offsets(form)
        instance.pay_status = 'unpaid'
        recipients = users_for_roles(Role.objects.filter(key='oa_cashier'))
        notify.send(instance, [user.pk for user in recipients if grant(user, form.book)], '待出纳办理', actor)


def balance(loan):
    posted_reversal = Voucher.objects.filter(reversed_from_id=OuterRef('voucher_id'), correction=Voucher.Correction.RED,
                                             status=Voucher.Status.POSTED, voided_at__isnull=True)
    payment = OaPayment.objects.filter(status='paid', voucher__voided_at__isnull=True).filter(~Exists(posted_reversal))
    paid = payment.filter(instance=loan).first()
    if not paid:
        return ZERO
    used = loan.loan_offsets.filter(claim__instance_id__in=payment.values('instance_id')).aggregate(total=Sum('amount'))['total']
    repaid = VoucherGenerationLog.objects.filter(source_model=SOURCE, source_pk=loan.pk, is_active=True,
        source_values__oa_repayment=True, voucher__voided_at__isnull=True,
    ).filter(~Exists(posted_reversal)).aggregate(total=Sum('allocated_amount'))['total']
    return paid.paid_amount - (used or ZERO) - (repaid or ZERO)
