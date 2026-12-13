from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .integration_models import VoucherGenerationLog
from .models import Account, AccountingPeriod, AuxItem, CashBankAccount, CashBankJournal, Voucher, VoucherLine, VoucherLineAux
from .posting import ZERO, audit_state, lock_book, lock_period, log, save_draft


def accounts(book):
    return CashBankAccount.objects.filter(book=book).select_related('account', 'bank_item').order_by('code')


def select_account(book, pk):
    return accounts(book).get(pk=pk)


def assigned_ledger(cash, aux_item=None):
    lines = VoucherLine.objects.filter(
        voucher__book_id=cash.book_id, voucher__status=Voucher.Status.POSTED,
        voucher__voided_at__isnull=True, account_id=cash.account_id,
    )
    if cash.bank_item_id:
        eligible = Q(aux_links__item_id=cash.bank_item_id)
    else:
        specific = CashBankAccount.objects.filter(
            book_id=cash.book_id, account_id=cash.account_id, bank_item__isnull=False,
        ).values('bank_item_id')
        custom = VoucherLineAux.objects.filter(line_id=OuterRef('pk'), item_id__in=specific)
        eligible = Q(~Exists(custom))
    lines = lines.filter(Q(cash_journal__cash_account=cash) | (Q(cash_journal__isnull=True) & eligible))
    if aux_item:
        lines = lines.filter(Exists(VoucherLineAux.objects.filter(line_id=OuterRef('pk'), item_id=aux_item)))
    return lines.distinct()


def cash_journals(cash, aux_item=None):
    entries = cash.entries.all()
    if aux_item and aux_item != cash.bank_item_id:
        entries = entries.filter(voucher_line__aux_links__item_id=aux_item)
    return entries


def open_on(book, day):
    period = AccountingPeriod.objects.filter(book=book, year=day.year, month=day.month).first()
    if period is None:
        raise ValidationError('请先建立该会计期间。')
    return lock_period(book, period.pk)


def bank_details(cash, data):
    number = ''.join(data.get('bank_account_number', '').split()) or None
    bank = data.get('bank_name', '')
    holder = data.get('bank_account_holder', '')
    if cash.account.is_bank:
        if not all((number, bank, holder)):
            raise ValidationError('请填写实际银行账号、开户行和户名。')
        if accounts(cash.book).filter(bank_account_number=number).exclude(pk=cash.pk).exists():
            raise ValidationError('本账套已存在该实际银行账号。')
    elif any((number, bank, holder)):
        raise ValidationError('请选择银行存款科目后填写银行账号资料。')
    cash.bank_account_number = number
    cash.bank_name = bank
    cash.bank_account_holder = holder


@transaction.atomic
def create_account(book_id, data, actor):
    book = lock_book(book_id)
    account = Account.objects.filter(book=book, enabled=True, children__isnull=True).filter(
        Q(is_cash=True) | Q(is_bank=True),
    ).filter(pk=data['account']).first()
    if account is None:
        raise ValidationError('请选择本账套已启用的现金或银行明细科目。')
    item = None
    if data.get('bank_item'):
        item = AuxItem.objects.filter(pk=data['bank_item'], category__book=book, category__code='bank', enabled=True).first()
        if item is None or not account.is_bank:
            raise ValidationError('银行分户须使用本账套已启用的银行核算项目。')
    if accounts(book).filter(Q(code=data['code']) | Q(account=account, bank_item=item)).exists():
        raise ValidationError('资金账户编码或科目及分户组合已存在。')
    cash = CashBankAccount(book=book, account=account, bank_item=item, code=data['code'],
                           name=data['name'], creator=actor, modifier=actor)
    bank_details(cash, data)
    cash.save()
    return cash


@transaction.atomic
def edit_account(book_id, pk, data, actor):
    book = lock_book(book_id)
    cash = select_account(book, pk)
    bank_details(cash, data)
    cash.name = data['name']
    cash.modifier = actor
    cash.save(update_fields=['name', 'bank_account_number', 'bank_name', 'bank_account_holder', 'modifier', 'update_datetime'])
    return cash


@transaction.atomic
def save_entry(book_id, data, actor, pk=None, *, check_cash=None):
    book = lock_book(book_id)
    cash = select_account(book, data['cash_account'])
    if check_cash:
        check_cash(cash.pk)
    open_on(book, data['entry_date'])
    if (data['debit'] == ZERO) == (data['credit'] == ZERO):
        raise ValidationError('日记账的借方或贷方须恰有一侧非零。')
    if pk is None:
        entry = CashBankJournal(cash_account=cash, creator=actor)
    else:
        entry = CashBankJournal.objects.select_for_update().get(pk=pk, cash_account__book=book)
        if check_cash:
            check_cash(entry.cash_account_id)
        open_on(book, entry.entry_date)
        if entry.origin != CashBankJournal.Origin.MANUAL or entry.voucher_line_id:
            raise ValidationError('已关联凭证或由总账引入的记录不可在日记账修改。')
    entry.cash_account = cash
    for key in ('entry_date', 'document_no', 'summary', 'debit', 'credit'):
        setattr(entry, key, data[key])
    entry.modifier = actor
    entry.save()
    return entry


@transaction.atomic
def remove_entry(book_id, pk, *, check_cash=None):
    book = lock_book(book_id)
    entry = CashBankJournal.objects.select_for_update().get(cash_account__book=book, pk=pk)
    if check_cash:
        check_cash(entry.cash_account_id)
    open_on(book, entry.entry_date)
    if entry.origin != CashBankJournal.Origin.MANUAL or entry.voucher_line_id:
        raise ValidationError('只能删除未关联凭证的手工日记账。')
    entry.delete()


@transaction.atomic
def import_ledger(book_id, cash_id, period_id, actor):
    book = lock_book(book_id)
    period = lock_period(book, period_id)
    cash = select_account(book, cash_id)
    lines = assigned_ledger(cash).filter(voucher__period=period, cash_journal__isnull=True)
    added = 0
    additions = []
    for line in lines.order_by('id').select_related('voucher').iterator(chunk_size=200):
        additions.append(CashBankJournal(
            cash_account=cash, voucher_line=line, entry_date=line.voucher.voucher_date,
            summary=line.summary, debit=line.debit, credit=line.credit,
            origin=CashBankJournal.Origin.LEDGER, creator=actor, modifier=actor,
        ))
        if len(additions) == 200:
            CashBankJournal.objects.bulk_create(additions)
            added += len(additions)
            additions.clear()
    CashBankJournal.objects.bulk_create(additions)
    return added + len(additions)


@transaction.atomic
def make_voucher(book_id, entry_id, data, actor, *, check_cash=None):
    book = lock_book(book_id)
    entry = CashBankJournal.objects.select_for_update().get(cash_account__book=book, pk=entry_id)
    if check_cash:
        check_cash(entry.cash_account_id)
    if entry.origin != CashBankJournal.Origin.MANUAL or entry.voucher_line_id:
        raise ValidationError('仅未关联凭证的手工日记账可生成凭证。')
    if data.get('purpose'):
        return trade_voucher(book, entry, data, actor)
    if entry.purpose == 'pending' or not data.get('account'):
        raise ValidationError('请确认收付用途或选择对方科目。')
    period = open_on(book, entry.entry_date)
    cash = entry.cash_account
    contra = Account.objects.filter(book=book, pk=data['account'], is_cash=False, is_bank=False).first()
    if contra is None:
        raise ValidationError('请选择本账套的非资金对方科目。')
    bank_items = [cash.bank_item_id] if cash.bank_item_id else []
    voucher = save_draft(book.pk, actor, {
        'period': period.pk, 'voucher_word': data['voucher_word'], 'voucher_date': entry.entry_date,
        'summary': entry.summary, 'attachment_count': 0,
        'lines': [
            {'account': cash.account_id, 'debit': entry.debit, 'credit': entry.credit, 'aux_items': bank_items},
            {'account': contra.pk, 'debit': entry.credit, 'credit': entry.debit, 'aux_items': data['aux_items']},
        ],
    })
    voucher.is_readonly_source = True
    voucher.save(update_fields=['is_readonly_source', 'update_datetime'])
    entry.voucher_line = voucher.lines.get(line_no=1)
    entry.save(update_fields=['voucher_line', 'update_datetime'])
    log(voucher, 'cash_generate', actor, {})
    return voucher


def trade_voucher(book, entry, data, actor):
    from . import configuration, generation, phase4
    from .voucher_rules import PAYABLES, RECEIPTS

    purpose = data['purpose']
    incoming = purpose in ('sales_receipt', 'supplier_refund')
    customer = purpose in ('sales_receipt', 'customer_refund')
    refund = purpose in ('customer_refund', 'supplier_refund')
    side, opposite = ('debit', 'credit') if incoming else ('credit', 'debit')
    total = getattr(entry, side)
    if total <= 0:
        raise ValidationError('实际收付款金额方向与用途不符。')
    partner = phase4.item_for(book, data.get('partner'), 'customer' if customer else 'supplier')
    if partner is None:
        raise ValidationError('请选择本次实收或实付的往来单位。')
    cash = entry.cash_account
    if purpose == 'sales_receipt' and entry.document_no and VoucherGenerationLog.objects.filter(
            idempotency_key=f'{book.pk}:receipt:{entry.document_no.strip().casefold()}', is_active=True).exists():
        raise ValidationError('该收款已从业务凭证生成办理，请核对原凭证并从总账引入。')
    code = (
        'receipt-refund' if purpose == 'customer_refund' else 'payment-refund' if refund else
        f'{"bank" if cash.account.is_bank else "cash"}-{"receipt" if incoming else "payment"}'
    )
    allocations = data['allocations']
    ids = {row['match'] for row in allocations}
    applied = sum(row['amount'] for row in allocations)
    if len(ids) != len(allocations) or applied > total:
        raise ValidationError('核销应按不同业务明细分配，合计不得超过实际收付金额。')
    remainder = total - applied
    if remainder and (refund or not data.get('advance')):
        raise ValidationError('请分配本次金额，或确认剩余款为预收、预付。')
    period = open_on(book, entry.entry_date)
    asset = {'account': cash.account_id, side: total, 'aux_items': [cash.bank_item_id] if cash.bank_item_id else []}
    lines, logs = [asset], []
    key = f'{book.pk}:cash-journal:{entry.pk}'
    if not refund:
        kinds = {'delivery'} if customer else PAYABLES
        for row in allocations:
            target = generation.match_log(book, row['match'], kinds, draft=True, linked=not customer)
            if target.partner_item_id != partner.pk or row['amount'] > generation.open_amount(target):
                raise ValidationError('核销对象与往来单位不一致或超过可分配余额。')
            original_side = 'debit' if customer else 'credit'
            original = configuration.original_line(target, original_side, row['amount'])
            original[opposite] = original.pop(original_side)
            lines.append(original)
            logs.append({'matched': target, 'idempotency_key': f'{key}:apply:{target.pk}',
                         'business_reference': entry.document_no or str(entry.pk), 'partner': partner.code, 'partner_item': partner,
                         'allocated_amount': row['amount'],
                         'source_values': {'finance_accounts': {original_side: original['account']}}})
    else:
        kinds = RECEIPTS if customer else {'bank-payment', 'cash-payment'}
        for row in allocations:
            target = generation.match_log(book, row['match'], kinds)
            if target.partner_item_id != partner.pk or row['amount'] > generation.open_amount(target):
                raise ValidationError('退款须对应原收付款，并使用尚未抵扣的余额。')
            advance = target.source_values.get('advance_account')
            if not advance:
                raise ValidationError('原收付款没有对应的预收预付科目。')
            lines.append({'account': advance, opposite: row['amount'], 'aux_items': [partner.pk]})
            logs.append({'matched': target, 'idempotency_key': f'{key}:refund:{target.pk}',
                         'business_reference': entry.document_no or str(entry.pk), 'partner': partner.code, 'partner_item': partner,
                         'allocated_amount': row['amount']})
            if customer:
                from . import prepayments
                prepayments.apply(target, lines, lines[-1], logs[-1])
    account = None
    if remainder:
        account = Account.objects.get(book=book, code='2204' if customer else '1123')
        lines.append({'account': account.pk, opposite: remainder, 'aux_items': [partner.pk]})
    logs.insert(0, {'idempotency_key': key, 'business_reference': entry.document_no or str(entry.pk),
                    'partner': partner.code, 'allocated_amount': total, 'advance_amount': remainder, 'partner_item': partner,
                    'source_values': {'cash_journal': entry.pk, 'advance_account': account.pk if account else None}})
    if remainder and customer:
        from . import prepayments
        prepayments.receive(book, configuration.effective(book, entry.entry_date), lines, lines[-1], logs[0])
    voucher = phase4.mechanism(book, period, data['voucher_word'], actor, code, entry.summary, lines, logs,
                               entry.entry_date)
    entry.partner, entry.purpose = partner, purpose
    entry.voucher_line = voucher.lines.get(line_no=1)
    entry.save(update_fields=['partner', 'purpose', 'voucher_line', 'update_datetime'])
    return voucher


@transaction.atomic
def apply_prepayment(book_id, entry_id, data, actor, *, check_cash):
    from . import configuration, generation, phase4
    from .voucher_rules import PAYABLES

    book = lock_book(book_id)
    entry = CashBankJournal.objects.select_related('partner', 'voucher_line__voucher').get(
        pk=entry_id, cash_account__book=book, purpose='purchase_payment', voucher_line__isnull=False,
    )
    check_cash(entry.cash_account_id)
    voucher = entry.voucher_line.voucher
    kinds = {'bank-payment', 'cash-payment'}
    candidate = voucher.generation_rows.get(matched__isnull=True, rule__code__in=kinds, is_active=True)
    advance = generation.match_log(book, candidate.pk, kinds)
    available = generation.open_amount(advance)
    if sum(row['amount'] for row in data['allocations']) > available:
        raise ValidationError('本次分配超过可抵扣预付余额。')
    if len({row['match'] for row in data['allocations']}) != len(data['allocations']):
        raise ValidationError('同一笔应付请合并为一项。')
    account = advance.source_values['advance_account']
    period = open_on(book, data['date'])
    lines, logs = [], []
    for row in data['allocations']:
        target = generation.match_log(book, row['match'], PAYABLES, linked=True)
        amount = row['amount']
        key = f'{book.pk}:prepay-apply:{entry.pk}:{target.pk}:{data["reference"].casefold()}'
        if target.allocations.filter(idempotency_key=key, is_active=True).exists():
            raise ValidationError('本次预付转抵单号已用于对应应付。')
        if not advance.partner_item_id or target.partner_item_id != advance.partner_item_id or amount > generation.open_amount(target):
            raise ValidationError('请选择同一往来单位尚未核销的应付余额。')
        payable = configuration.original_line(target, 'credit', amount)
        lines.extend([
            {**payable, 'debit': payable['credit'], 'credit': ZERO},
            {'account': account, 'credit': amount, 'aux_items': [entry.partner_id]},
        ])
        logs.append({'matched': target, 'advance': advance, 'partner': advance.partner, 'allocated_amount': amount, 'partner_item': advance.partner_item,
                     'business_reference': data['reference'], 'idempotency_key': key,
                     'source_values': {'finance_accounts': {'credit': payable['account']}}})
    return phase4.mechanism(book, period, data['voucher_word'], actor, 'prepay-apply',
                            '预付转抵 ' + entry.summary, lines, logs, data['date'])


@transaction.atomic
def withdraw_voucher(book_id, entry_id, actor, reason, *, check_cash=None, oa_source=False):
    if not reason.strip():
        raise ValidationError('请填写撤销生成原因。')
    book = lock_book(book_id)
    entry = CashBankJournal.objects.select_for_update().get(cash_account__book=book, pk=entry_id)
    if check_cash:
        check_cash(entry.cash_account_id)
    if entry.origin != CashBankJournal.Origin.MANUAL or not entry.voucher_line_id:
        raise ValidationError('此日记账未生成凭证。')
    voucher = Voucher.objects.select_for_update().get(pk=entry.voucher_line.voucher_id)
    if not oa_source and getattr(voucher, 'oa_payment', None):
        raise ValidationError('请在 OA 出纳付款页撤销本次付款。')
    lock_period(book, voucher.period_id)
    if voucher.status != Voucher.Status.DRAFT or voucher.voided_at:
        raise ValidationError('先将凭证退回有效草稿。')
    before = audit_state(voucher)
    from .generation import check_dependents

    check_dependents(voucher)
    voucher.generation_rows.filter(is_active=True).update(is_active=False)
    entry.voucher_line = None
    entry.save(update_fields=['voucher_line', 'update_datetime'])
    voucher.voided_at = timezone.now()
    voucher.modifier = actor
    voucher.save(update_fields=['voided_at', 'modifier', 'update_datetime'])
    log(voucher, 'cash_withdraw_generation', actor, before, reason.strip())
