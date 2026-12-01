from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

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
    return CashBankAccount.objects.create(book=book, account=account, bank_item=item,
                                          code=data['code'], name=data['name'], creator=actor, modifier=actor)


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


@transaction.atomic
def withdraw_voucher(book_id, entry_id, actor, reason, *, check_cash=None):
    if not reason.strip():
        raise ValidationError('请填写撤销生成原因。')
    book = lock_book(book_id)
    entry = CashBankJournal.objects.select_for_update().get(cash_account__book=book, pk=entry_id)
    if check_cash:
        check_cash(entry.cash_account_id)
    if entry.origin != CashBankJournal.Origin.MANUAL or not entry.voucher_line_id:
        raise ValidationError('此日记账未生成凭证。')
    voucher = Voucher.objects.select_for_update().get(pk=entry.voucher_line.voucher_id)
    lock_period(book, voucher.period_id)
    if voucher.status != Voucher.Status.DRAFT or voucher.voided_at:
        raise ValidationError('先将凭证退回有效草稿。')
    before = audit_state(voucher)
    entry.voucher_line = None
    entry.save(update_fields=['voucher_line', 'update_datetime'])
    voucher.voided_at = timezone.now()
    voucher.modifier = actor
    voucher.save(update_fields=['voided_at', 'modifier', 'update_datetime'])
    log(voucher, 'cash_withdraw_generation', actor, before, reason.strip())
