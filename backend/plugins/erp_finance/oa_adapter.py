from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from plugins.erp_oa import engine, finance_bridge as oa, notify
from plugins.erp_oa.finance_models import OaBookConfig, OaDeptFinanceMap, OaEmployeeFinanceMap, OaPayment
from plugins.erp_oa.models import OaInstance, OaTemplate

from . import cash_flow, cashbook, configuration, generation, posting
from .integration_models import VoucherGenerationLog, VoucherRule
from .models import Account, Voucher, VoucherWord
from .voucher_rules import PAYABLES

CASH_ADD = 'finance_cashbook:add-entry'
CASH_GENERATE = 'finance_cashbook:generate'
CASH_WITHDRAW = 'finance_cashbook:withdraw'
FIN_ZERO = ('finance_vouchers:create', 'finance_generation:generate')


def money(value):
    return oa.amount(value)


def open_request(instance_id, actor, lock=False):
    instance = get_object_or_404(OaInstance.objects.filter(template__kind=OaTemplate.Kind.FINANCE), pk=instance_id)
    book = instance.finance.book
    if not oa.cashier(actor) or oa.grant(actor, book) is None:
        raise PermissionDenied('没有此账套的出纳权限。')
    if lock:
        posting.lock_book(book.pk)
        instance = engine.locked_instance(instance.pk)
    return instance


def loan_line(book, borrower, side, value, account_id=None):
    config = OaBookConfig.objects.select_related('loan_account').filter(book=book).first()
    employee = OaEmployeeFinanceMap.objects.filter(book=book, user=borrower, aux_item__enabled=True).first()
    if not employee or (not config and account_id is None):
        raise ValidationError('请配置账套员工借款科目和申请人的职员核算。')
    account = get_object_or_404(Account, pk=account_id or config.loan_account_id, book=book,
                                enabled=True, children__isnull=True)
    return {'account': account.pk, side: value, 'aux_items': [employee.aux_item_id]}


def original_loan_line(loan, value):
    original = loan.payments.select_related('loan_line').get(status='paid').loan_line
    return {'account': original.account_id, 'credit': value,
            'aux_items': list(original.aux_links.values_list('item_id', flat=True))}


def cash_line(cash, side, total):
    return {'account': cash.account_id, side: total,
            'aux_items': [cash.bank_item_id] if cash.bank_item_id else []}


def expense_lines(form):
    rows = []
    for line in form.lines.select_related('expense_type__account'):
        account = line.expense_type.account
        net = line.approved_amount - line.tax_amount
        if net > oa.ZERO:
            department = OaDeptFinanceMap.objects.filter(book=form.book, dept_id=line.dept_id).first()
            if (line.expense_type.require_dept or line.dept_id is not None) and not department:
                raise ValidationError('请维护费用明细对应的财务部门映射。')
            rows.append({'account': account.pk, 'debit': net,
                         'aux_items': [department.aux_item_id] if department else [], 'summary': line.summary})
        if line.tax_amount:
            rows.append({'account': line.tax_account_id, 'debit': line.tax_amount, 'aux_items': [], 'summary': line.summary})
    return rows


def trade_lines(form, cash, allocations, advance):
    ids = [entry['match'] for entry in allocations]
    if len(set(ids)) != len(ids):
        raise ValidationError('请选择不同的应付明细。')
    gross = oa.approved_amount(form)
    rows = [cash_line(cash, 'credit', gross)]
    remainder = gross
    for entry in allocations:
        open_item = generation.match_log(form.book, entry['match'], PAYABLES, draft=True, linked=True)
        if open_item.partner != form.partner.code or entry['amount'] > generation.open_amount(open_item):
            raise ValidationError('核销对象不属于此供应商，或超过应付余额。')
        line = configuration.original_line(open_item, 'credit', entry['amount'])
        line['debit'] = line.pop('credit')
        rows.append(line)
        remainder -= entry['amount']
    if remainder < oa.ZERO or (remainder > oa.ZERO and not advance):
        raise ValidationError('分配合计须与付款相符，未核销部分可确认为预付。')
    if remainder:
        account = get_object_or_404(Account, book=form.book, code='1123')
        rows.append({'account': account.pk, 'debit': remainder, 'aux_items': [form.partner_id]})
    return rows


def pay_key(instance):
    return f'oa:{instance.pk}:pay'


class AllocationInput(serializers.Serializer):
    match = serializers.IntegerField(min_value=1)
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal('0.01'))


class PaymentInput(serializers.Serializer):
    date = serializers.DateField()
    voucher_word = serializers.IntegerField(min_value=1)
    cash_account = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    advance = serializers.BooleanField(default=False)
    allocations = AllocationInput(many=True, default=list)


def payment_plan(instance, actor, payload):
    if instance.status != 'approved' or instance.pay_status != 'unpaid':
        raise ValidationError('当前申请不在待付款状态。')
    form = instance.finance
    form_input = PaymentInput(data=payload)
    form_input.is_valid(raise_exception=True)
    data = form_input.validated_data
    day = data['date']
    word = get_object_or_404(VoucherWord, pk=data['voucher_word'], book=form.book)
    total = oa.approved_amount(form)
    offset = oa.check_offsets(form)
    actual = total - offset
    if actual:
        permission = oa.require_cashier(actor, form.book, purpose=(CASH_ADD,))
        if not permission.allows(CASH_GENERATE):
            raise PermissionDenied('缺少资金日记账制证权限。')
        if data.get('cash_account') is None:
            raise serializers.ValidationError({'cash_account': '请选择资金账户。'})
        cash = get_object_or_404(cashbook.accounts(form.book).filter(account__enabled=True), pk=data['cash_account'])
        permission.check_cash(cash.pk)
    else:
        permission = oa.require_cashier(actor, form.book, purpose=FIN_ZERO)
        cash = None
    period = cashbook.open_on(form.book, day)
    allocations = data['allocations']
    advance = data['advance']
    if form.equipment_order_id:
        from plugins.erp_oa.equipment_payment import validate
        validate(form)
        plan = {row.source_id:row.amount for row in form.allocations.all()}
        if advance != form.prepayment or {a['match']:a['amount'] for a in allocations} != plan:
            raise ValidationError('请按审批通过的设备付款明细办理。')
    if form.partner_id:
        lines = trade_lines(form, cash, allocations, advance)
    else:
        lines = [cash_line(cash, 'credit', actual)] if cash else []
        if instance.template.finance_kind == 'loan':
            lines.append(loan_line(form.book, instance.initiator, 'debit', total))
        else:
            lines.extend(expense_lines(form))
            for item in form.offsets.select_related('loan'):
                lines.append(original_loan_line(item.loan, item.amount))
    voucher = Voucher(book=form.book, period=period, voucher_word=word, voucher_date=day, summary=instance.title)
    posting.validated_lines(voucher, lines)
    return form, permission, day, word, period, cash, actual, lines, allocations, advance


@transaction.atomic
def preview(instance_id, actor, payload):
    instance = open_request(instance_id, actor, lock=True)
    form, _, _, _, _, _, actual, lines, _, _ = payment_plan(instance, actor, payload)
    accounts = Account.objects.in_bulk({row['account'] for row in lines})
    return {'actual': actual, 'total': oa.approved_amount(form),
            'lines': [dict(row, code=accounts[row['account']].code, name=accounts[row['account']].name) for row in lines]}


def source_rule(book):
    return VoucherRule.objects.get_or_create(book=book, code='oa-payment', defaults={'name':'OA 收付款'})[0]


def source_log(voucher, instance, actor, total, key, *, values=None, matched=None):
    return VoucherGenerationLog.objects.create(
        voucher=voucher, rule=source_rule(voucher.book), creator=actor, idempotency_key=key,
        source_model=oa.SOURCE, source_pk=instance.pk, source_number=instance.number,
        business_reference=instance.number, allocated_amount=total, matched=matched, source_values=values or {},
    )


def make_draft(instance, actor, period, word, day, lines, entry=None, *, summary=None, attachments=None):
    voucher = posting.save_draft(period.book_id, actor, {
        'period': period.pk, 'voucher_word': word.pk, 'voucher_date': day, 'summary': summary or instance.title,
        'attachment_count': instance.attachments.count() if attachments is None else attachments, 'lines': lines,
    })
    voucher.is_readonly_source = True
    voucher.save(update_fields=['is_readonly_source', 'update_datetime'])
    if entry:
        entry.voucher_line = voucher.lines.get(line_no=1)
        entry.save(update_fields=['voucher_line', 'update_datetime'])
    return voucher


def journal(instance, actor, cash, day, total, side, permission, *, receipt=None, summary=None):
    return cashbook.save_entry(cash.book_id, {
        'cash_account': cash.pk, 'entry_date': day, 'document_no': receipt or instance.number,
        'summary': summary or instance.title,
        'debit': total if side == 'debit' else oa.ZERO, 'credit': total if side == 'credit' else oa.ZERO,
    }, actor, check_cash=permission.check_cash)


@transaction.atomic
def pay(instance_id, actor, payload):
    instance = open_request(instance_id, actor, lock=True)
    form, permission, day, word, period, cash, actual, lines, allocations, advance = payment_plan(instance, actor, payload)
    entry = journal(instance, actor, cash, day, actual, 'credit', permission) if cash else None
    if form.partner_id:
        voucher = cashbook.make_voucher(form.book_id, entry.pk, {
            'purpose':'purchase_payment', 'partner':form.partner_id, 'voucher_word':word.pk,
            'equipment_order':form.equipment_order_id,
            'allocations':allocations, 'advance':advance,
        }, actor, check_cash=permission.check_cash)
        voucher.attachment_count = instance.attachments.count()
        voucher.save(update_fields=['attachment_count'])
    else:
        voucher = make_draft(instance, actor, period, word, day, lines, entry)
    return record_payment(instance, actor, voucher, entry, actual, day,
                          loan_line=voucher.lines.get(line_no=2) if instance.template.finance_kind == 'loan' else None)


def flow_amounts(form, actual):
    if form.instance.template.finance_kind == 'loan':
        return {'operating_out': str(-actual)}
    # Assign the tax to its expense and apportion the net cash after loan offsets.
    totals = defaultdict(Decimal)
    for line in form.lines.select_related('expense_type__account'):
        key = cash_flow.counterpart(line.expense_type.account.code, False, line.summary)
        if not key and line.approved_amount:
            return {}
        if line.approved_amount:
            totals[key] += line.approved_amount
    result = {}
    gross = sum(totals.values())
    used = allocated = oa.ZERO
    for key, amount in totals.items():
        used += amount
        end = generation.cents(actual * used / gross)
        result[key] = str(allocated - end)
        allocated = end
    return result


def record_payment(instance, actor, voucher, entry, actual, day, *, loan_line=None, batch_no=''):
    form = instance.finance
    values = {}
    if actual and instance.template.finance_kind in ('loan', 'expense'):
        values['cash_flow'] = flow_amounts(form, actual)
    link = source_log(voucher, instance, actor, oa.approved_amount(form), pay_key(instance), values=values)
    for item in form.offsets.all():
        loan_link = VoucherGenerationLog.objects.get(idempotency_key=pay_key(item.loan), is_active=True)
        source_log(voucher, instance, actor, item.amount, f'{link.idempotency_key}:offset:{item.loan_id}',
                   matched=loan_link)
    payment = OaPayment.objects.create(instance=instance, book=form.book, cash_account=entry.cash_account if entry else None,
                                       batch_no=batch_no, loan_line=loan_line, cash_journal=entry,
                                       voucher=voucher, paid_amount=actual, paid_date=day, payer=actor)
    instance.pay_status = 'paid' if actual else 'settled'
    instance.save(update_fields=['pay_status','update_datetime'])
    engine.log(instance, instance.pay_status, actor, voucher=voucher.pk, amount=str(actual))
    notify.send(instance, [instance.initiator_id], '付款已办理' if actual else '冲借款已制证', actor)
    return payment


@transaction.atomic
def return_plan(instance_id, actor):
    from plugins.erp_oa.equipment_payment import plan_error
    instance = open_request(instance_id, actor, lock=True)
    form = instance.finance
    oa.require_cashier(actor, form.book, purpose=(CASH_ADD,))
    if instance.status != 'approved' or instance.pay_status != 'unpaid' or not form.equipment_order_id:
        raise ValidationError('只能退回待付款的设备申请。')
    reason = plan_error(form)
    if not reason:
        raise ValidationError('付款计划仍有效。')
    instance.pay_status = 'none'
    engine.finish(instance, engine.Status.RETURNED, actor, reason)


def may_undo(payment, permission):
    posted = payment.voucher.status == Voucher.Status.POSTED
    if not permission or (posted and not permission.allows('finance_generation:release')):
        return False
    if not payment.cash_journal_id:
        return permission.allows('finance_generation:withdraw')
    return (permission.allows(CASH_WITHDRAW) and (posted or permission.allows('finance_cashbook:delete-entry'))
            and (permission.cash_ids is None or payment.cash_account_id in permission.cash_ids))


@transaction.atomic
def withdraw(payment_id, actor, reason):
    ref = get_object_or_404(OaPayment, pk=payment_id)
    instance = open_request(ref.instance_id, actor, lock=True)
    payment = get_object_or_404(instance.payments.select_related('voucher'), pk=payment_id, status='paid')
    permission = oa.grant(actor, payment.book)
    if not may_undo(payment, permission):
        raise PermissionDenied('缺少该笔付款的撤销或冲销后释放权限。')
    if payment.cash_journal_id and hasattr(payment.cash_journal, 'bank_match'):
        raise ValidationError('该笔日记账已对账，请先办理银行对账撤销。')
    posted = payment.voucher.status == Voucher.Status.POSTED
    if posted or not payment.cash_journal_id:
        generation.withdraw(payment.book_id, payment.voucher_id, actor, reason, oa_source=True, after_red=posted)
    else:
        cashbook.withdraw_voucher(payment.book_id, payment.cash_journal_id, actor, reason,
                                  check_cash=permission.check_cash, oa_source=True)
        cashbook.remove_entry(payment.book_id, payment.cash_journal_id, check_cash=permission.check_cash)
        payment.cash_journal_id = None
    for row in payment.voucher.oa_payments.filter(status='paid').select_related('instance'):
        row.status = 'withdrawn'
        row.save(update_fields=['status', 'update_datetime'])
        instance = row.instance
        instance.pay_status = 'unpaid'
        instance.save(update_fields=['pay_status', 'update_datetime'])
        engine.log(instance, 'payment_withdrawn', actor, comment=reason, voucher=payment.voucher_id)
        notify.send(instance, [instance.initiator_id], '付款已撤销', actor)
    payment.refresh_from_db()
    return payment


@transaction.atomic
def repay(instance_id, actor, payload):
    instance = open_request(instance_id, actor, lock=True)
    if instance.template.finance_kind != 'loan' or instance.pay_status != 'paid':
        raise ValidationError('请选择已付款的员工借款。')
    amount = money(payload.get('amount'))
    if amount > oa.balance(instance):
        raise ValidationError('还款超过借款余额。')
    reference = oa.short_text(payload.get('reference', ''))
    if not reference:
        raise ValidationError('请填写收款依据。')
    form = instance.finance
    permission = oa.require_cashier(actor, form.book, purpose=(CASH_ADD,))
    if not permission.allows(CASH_GENERATE):
        raise PermissionDenied('缺少资金日记账制证权限。')
    cash = get_object_or_404(cashbook.accounts(form.book).filter(account__enabled=True), pk=payload.get('cash_account'))
    permission.check_cash(cash.pk)
    day = serializers.DateField().run_validation(payload.get('date'))
    word = get_object_or_404(VoucherWord, pk=payload.get('voucher_word'), book=form.book)
    period = cashbook.open_on(form.book, day)
    loan_link = VoucherGenerationLog.objects.get(idempotency_key=pay_key(instance), is_active=True)
    key = f'oa:{instance.pk}:repay:{reference}'
    if VoucherGenerationLog.objects.filter(idempotency_key=key, is_active=True).exists():
        raise ValidationError('该还款依据已登记。')
    entry = journal(instance, actor, cash, day, amount, 'debit', permission)
    voucher = make_draft(instance, actor, period, word, day,
                         [cash_line(cash, 'debit', amount), original_loan_line(instance, amount)], entry)
    source_log(voucher, instance, actor, amount, key, values={'oa_repayment':True, 'reference':reference,
                                                             'cash_journal':entry.pk}, matched=loan_link)
    engine.log(instance, 'loan_repaid', actor, voucher=voucher.pk, amount=str(amount))
    return voucher
