from datetime import date
from hashlib import sha256
from zipfile import BadZipFile

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from rest_framework import serializers
from rest_framework.exceptions import APIException

from .cash_reports import amounts
from .cashbook import open_on
from .finance_output import record
from .models import MONEY, BankStatement, BankStatementLine, CashBankAccount, CashBankJournal
from .posting import ZERO, lock_book


META = ('账户编码', '币别', '会计期间', '银行期初余额', '银行期末余额')
COLUMNS = ('交易日期', '银行流水号', '业务单据号', '摘要', '对方', '收入金额', '支出金额')
SIDES = ('企收银未收', '企付银未付', '银收企未收', '银付企未付')


class StatementConflict(APIException):
    status_code = 409
    default_detail = '所选账户期间已有另一份对账单。'


class Header(serializers.Serializer):
    account = serializers.CharField(max_length=24)
    currency = serializers.CharField(max_length=3)
    period = serializers.RegexField(r'^\d{4}-\d{2}$')
    opening = serializers.DecimalField(**MONEY)
    closing = serializers.DecimalField(**MONEY)


class Row(serializers.Serializer):
    entry_date = serializers.DateField()
    number = serializers.CharField(max_length=80, allow_blank=True)
    document_no = serializers.CharField(max_length=80, allow_blank=True)
    summary = serializers.CharField(max_length=255, allow_blank=True)
    counterparty = serializers.CharField(max_length=160, allow_blank=True)
    debit = serializers.DecimalField(**MONEY, min_value=ZERO)
    credit = serializers.DecimalField(**MONEY, min_value=ZERO)

    def validate(self, attrs):
        if bool(attrs['debit']) == bool(attrs['credit']):
            raise serializers.ValidationError('收入与支出须恰有一侧大于零。')
        return attrs


def read_statement(upload, cash, period):
    digest = sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    try:
        workbook = load_workbook(upload, read_only=True)
    except (BadZipFile, InvalidFileException, KeyError, ValueError) as exc:
        raise ValidationError('无法读取对账单，请使用 XLSX 导入模板。') from exc
    try:
        sheet = workbook.worksheets[0]
        rows = sheet.iter_rows(max_col=len(COLUMNS))

        def values(cells, number):
            if any(cell.data_type == 'f' for cell in cells):
                raise ValidationError(f'第 {number} 行包含公式，请粘贴为数值。')
            return [cell.value for cell in cells]

        if tuple(values(next(rows, ()), 1)[:len(META)]) != META:
            raise ValidationError('对账单信息表头与导入模板不一致。')
        header = Header(data=dict(zip(Header().fields, values(next(rows, ()), 2))))
        header.is_valid(raise_exception=True)
        data = header.validated_data
        if (data['account'], data['currency'], data['period']) != (
            cash.code, cash.book.currency, period.starts.isoformat()[:7],
        ):
            raise ValidationError('文件的账户编码、币别或期间与所选查询条件不一致。')
        if tuple(values(next(rows, ()), 3)[:len(COLUMNS)]) != COLUMNS:
            raise ValidationError('对账单流水表头与导入模板不一致。')
        lines = []
        change = ZERO
        for number, cells in enumerate(rows, 4):
            raw = values(cells, number)[:len(COLUMNS)]
            if all(v in (None, '') for v in raw):
                continue
            day, serial, document, summary, partner, debit, credit = raw
            if isinstance(day, date):
                day = day.isoformat()[:10]
            text = ('' if cell is None else cell for cell in (serial, document, summary, partner))
            form = Row(data=dict(zip(('number', 'document_no', 'summary', 'counterparty'), text),
                                 entry_date=day, debit=ZERO if debit in (None, '') else debit,
                                 credit=ZERO if credit in (None, '') else credit))
            if not form.is_valid():
                raise ValidationError(f'第 {number} 行校验失败：{form.errors}')
            line = form.validated_data
            if not period.starts <= line['entry_date'] <= period.ends:
                raise ValidationError(f'第 {number} 行交易日期不在对账单期间内。')
            lines.append(BankStatementLine(row_number=number, **line))
            change += line['debit'] - line['credit']
        if data['opening'] + change != data['closing']:
            raise ValidationError('银行期初余额加收入减支出不等于银行期末余额。')
        return data, lines, digest.hexdigest()
    finally:
        workbook.close()


def bank_account(book, pk, check_cash):
    check_cash(pk)
    return get_object_or_404(CashBankAccount.objects.select_related('book'), pk=pk, book=book, account__is_bank=True)


def journals(cash):
    return cash.entries.filter(Q(voucher_line__isnull=True) | Q(voucher_line__currency=cash.book.currency))


def movements(cash):
    return journals(cash).exclude(voucher_line__voucher__is_opening=True)


def valid_pairs():
    return BankStatementLine.objects.filter(
        journal_id__isnull=False, journal__cash_account_id=F('statement__cash_account_id'),
        journal__entry_date=F('matched_date'),
    ).filter(
        Q(journal__voucher_line__isnull=True) | Q(journal__voucher_line__currency=F('statement__currency')),
        journal__debit=F('journal__credit') + F('debit') - F('credit'),
    )


@transaction.atomic
def save_statement(cash, period, parsed, actor, replace):
    lock_book(cash.book_id)
    data, lines, fingerprint = parsed
    existing = BankStatement.objects.filter(cash_account=cash, period=period, currency=data['currency']).first()
    if existing and existing.fingerprint == fingerprint:
        return existing, 'reused'
    if existing and valid_pairs().filter(statement=existing).exists():
        raise ValidationError('对账单仍有有效勾对，请先取消勾对。')
    if existing and not replace:
        raise StatementConflict()
    before = {'fingerprint': existing.fingerprint} if existing else {}
    values = {'opening': data['opening'], 'closing': data['closing'], 'fingerprint': fingerprint, 'modifier': actor}
    if existing:
        statement = existing
        for key, value in values.items():
            setattr(statement, key, value)
        statement.save(update_fields=[*values, 'update_datetime'])
        statement.lines.all().delete()
    else:
        statement = BankStatement.objects.create(cash_account=cash, period=period, currency=data['currency'],
                                                creator=actor, dept_belong_id=actor.dept_id, **values)
    for line in lines:
        line.statement_id = statement.pk
    BankStatementLine.objects.bulk_create(lines, batch_size=500)
    action = 'replaced' if existing else 'imported'
    record(statement, 'bank_statement_' + action, actor, before, {'fingerprint': fingerprint, 'rows': len(lines)})
    return statement, action


def bank_line(book, pk, check_cash):
    line = get_object_or_404(BankStatementLine.objects.select_related('statement__cash_account__book', 'journal'),
                             pk=pk, statement__cash_account__book=book)
    check_cash(line.statement.cash_account_id)
    return line


@transaction.atomic
def register_journal(book, pk, actor, check_cash):
    lock_book(book.pk)
    line = bank_line(book, pk, check_cash)
    cash = line.statement.cash_account
    if line.journal_id:
        return line.journal
    source = 'bank:' + line.number if line.number else f'{line.statement.fingerprint}:{line.row_number}'
    existing = CashBankJournal.objects.filter(cash_account=cash, bank_source=source).first()
    if existing:
        if (existing.entry_date, existing.debit, existing.credit) != (line.entry_date, line.debit, line.credit):
            raise ValidationError('相同银行流水号已登记，日期或金额不一致。')
        return existing
    if candidates(line).filter(entry_date=line.entry_date).exists():
        raise ValidationError('已有同日同额日记账，请先核实并使用现有勾对。')
    open_on(book, line.entry_date)
    return CashBankJournal.objects.create(
        cash_account=cash, entry_date=line.entry_date, debit=line.debit, credit=line.credit,
        document_no=line.document_no or line.number, summary=line.summary or line.counterparty,
        bank_source=source, creator=actor,
    )


def matching_journals(line):
    return movements(line.statement.cash_account).filter(
        debit=F('credit') + line.debit - line.credit,
    )


def candidates(line):
    return matching_journals(line).filter(
        Q(bank_match__isnull=True) | Q(bank_match=line),
    ).order_by('-entry_date', '-pk')


def recommend(line):
    refs = {line.number, line.document_no} - {''}
    peers = BankStatementLine.objects.filter(statement__cash_account_id=line.statement.cash_account_id,
                                             statement__currency=line.statement.currency).exclude(pk=line.pk)
    journals = matching_journals(line)
    if refs:
        if peers.filter(Q(number__in=refs) | Q(document_no__in=refs)).exists():
            return None, None
        exact = list(journals.filter(document_no__in=refs).values_list('pk', 'bank_match__pk')[:2])
        if exact:
            journal_id, owner = exact[0]
            return (journal_id, 'reference') if len(exact) == 1 and owner in (None, line.pk) else (None, None)
        if movements(line.statement.cash_account).filter(document_no__in=refs).exists():
            return None, None

    if line.journal_id or peers.filter(entry_date=line.entry_date, debit=line.debit, credit=line.credit).exists():
        return None, None
    same_day = list(journals.filter(entry_date=line.entry_date, bank_match__isnull=True).values_list('pk', 'document_no')[:2])
    if len(same_day) != 1:
        return None, None
    journal_id, document_no = same_day[0]
    return (None, None) if refs and document_no else (journal_id, 'date_amount')


@transaction.atomic
def change_match(book, pk, actor, check_cash, journal_id=None):
    lock_book(book.pk)
    line = bank_line(book, pk, check_cash)
    before = {'journal': line.journal_id, 'entry_date': line.matched_date.isoformat() if line.matched_date else None}
    if journal_id is not None:
        check_cash(get_object_or_404(
            CashBankJournal,
            pk=journal_id, cash_account__book=book,
        ).cash_account_id)
        if valid_pairs().filter(pk=line.pk).exists() and line.journal_id != journal_id:
            raise ValidationError('请先取消本行已有勾对。')
        journal = candidates(line).filter(pk=journal_id).first()
        if journal is None:
            raise ValidationError('日记账已被勾对，或账号、币别、收付方向及金额不一致。')
        if line.journal_id == journal.pk and line.matched_date == journal.entry_date:
            return line
        line.journal, line.matched_date, line.matched_at, line.matched_by = journal, journal.entry_date, timezone.now(), actor
    else:
        if not line.matched_at:
            return line
        line.journal = line.matched_date = line.matched_at = line.matched_by = None
    line.modifier = actor
    line.save(update_fields=['journal', 'matched_date', 'matched_at', 'matched_by', 'modifier', 'update_datetime'])
    record(line, 'bank_match' if journal_id else 'bank_unmatch', actor, before,
           {'journal': line.journal_id, 'entry_date': line.matched_date.isoformat() if line.matched_date else None})
    return line


def outstanding(cash, cutoff):
    matched = valid_pairs().filter(statement__cash_account=cash, entry_date__lte=cutoff, journal__entry_date__lte=cutoff)
    bank = BankStatementLine.objects.filter(statement__cash_account=cash, statement__currency=cash.book.currency,
                                             entry_date__lte=cutoff).exclude(Exists(matched.filter(pk=OuterRef('pk'))))
    enterprise = movements(cash).filter(entry_date__lte=cutoff).exclude(Exists(matched.filter(journal_id=OuterRef('pk'))))
    return bank.annotate(net=F('debit') - F('credit')), enterprise.annotate(net=F('debit') - F('credit'))


def unsigned_totals(rows):
    result = rows.aggregate(receipt=Sum('net', filter=Q(net__gt=0)), payment=Sum('net', filter=Q(net__lt=0)))
    return result['receipt'] or ZERO, -(result['payment'] or ZERO)


def adjustment(cash, cutoff, bank, enterprise):
    months = BankStatement.objects.filter(
        Q(period__year__lt=cutoff.year) | Q(period__year=cutoff.year, period__month__lte=cutoff.month),
        cash_account=cash, currency=cash.book.currency,
    ).select_related('period').order_by('period__year', 'period__month')
    statements = list(months)
    current = statements[-1] if statements else None
    covered = {(row.period.year, row.period.month): row for row in statements}
    warnings = []
    period_start = cutoff.replace(day=1)
    first_entry = movements(cash).filter(entry_date__lte=cutoff).order_by('entry_date').values_list('entry_date', flat=True).first()
    starts = [period_start, *(row.period.starts for row in statements[:1]), *([first_entry.replace(day=1)] if first_entry else [])]
    month = min(starts)
    previous = None
    while month <= period_start:
        statement = covered.get((month.year, month.month))
        if not statement:
            warnings.append(f'{month:%Y-%m} 缺少银行对账单。')
        elif previous and previous.closing != statement.opening:
            warnings.append(f'{month:%Y-%m} 银行期初与上月期末余额不一致。')
        previous = statement
        if month == period_start:
            break
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    bank_balance = None
    if current and current.period.starts == period_start:
        net = current.lines.filter(entry_date__lte=cutoff).aggregate(net=Sum(F('debit') - F('credit')))['net']
        bank_balance = current.opening + (net or ZERO)
    book_balance = amounts(journals(cash), 'entry_date', period_start, cutoff)['closing']
    bank_received, bank_paid = unsigned_totals(bank)
    book_received, book_paid = unsigned_totals(enterprise)
    left = bank_balance + book_received - book_paid if bank_balance is not None else None
    right = book_balance + bank_received - bank_paid
    difference = left - right if left is not None else None
    return {
        'rows': [
            ('原余额', bank_balance, book_balance),
            ('加：对方未入账的收入', book_received, bank_received),
            ('减：对方未入账的支出', book_paid, bank_paid),
            ('调节后余额', left, right),
        ],
        'difference': difference,
        'warnings': warnings,
        'balanced': not warnings and difference == ZERO,
    }
