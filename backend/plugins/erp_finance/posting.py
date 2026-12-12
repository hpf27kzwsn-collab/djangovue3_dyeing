from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from plugins.erp_base.models import BusinessAction

from .models import (
    Account, AccountBook, AccountingPeriod, AccountPeriodBalance, AuxItem,
    Voucher, VoucherLine, VoucherLineAux, VoucherWord,
)


ZERO = Decimal('0.00')
CENT = Decimal('0.01')


def voucher_word(book, selected):
    words = dict(VoucherWord.objects.filter(book=book).values_list('name', 'pk'))
    if not words:
        raise ValidationError(f'请先为账套“{book.name}”配置凭证字。')
    if selected is not None:
        if selected not in words.values():
            raise ValidationError(f'请选择账套“{book.name}”的有效凭证字。')
        return selected
    if '记' in words:
        return words['记']
    if len(words) == 1:
        return next(iter(words.values()))
    raise ValidationError(f'请指定账套“{book.name}”的凭证字。')


def lock_book(book_id):
    return AccountBook.objects.select_for_update().get(pk=book_id)


def lock_period(book, period_id):
    period = AccountingPeriod.objects.select_for_update().get(book=book, pk=period_id)
    if period.is_closed or (book.opening_date and period.starts < book.opening_date):
        raise ValidationError('会计期间已结账。')
    return period


def locked_voucher(book, voucher_id):
    voucher = Voucher.objects.select_for_update().get(book=book, pk=voucher_id)
    if voucher.is_history_reference:
        raise ValidationError('该凭证仅供历史核对。')
    return voucher, lock_period(book, voucher.period_id)


def log(voucher, action, actor, before, reason='', *, removed_ledger_journals=None):
    after = audit_state(voucher)
    if removed_ledger_journals is not None:
        after['removed_ledger_journals'] = removed_ledger_journals
    BusinessAction.objects.create(
        entity=voucher._meta.label, object_id=voucher.pk, action=action, reason=reason,
        before=before, after=after, creator=actor, modifier=actor,
        dept_belong_id=actor.dept_id,
    )


def audit_state(voucher):
    return {
        'status': voucher.status, 'number': voucher.voucher_no,
        'voided': voucher.voided_at is not None, 'auditor': voucher.auditor_id,
        'poster': voucher.poster_id,
    }


def require_draft(voucher):
    if voucher.status != Voucher.Status.DRAFT or voucher.voided_at:
        raise ValidationError('只有有效草稿可编辑或作废。')


def check_date(period, voucher_date):
    if not period.starts <= voucher_date <= period.ends:
        raise ValidationError('凭证日期不在指定会计期间。')


def earlier_reopening(book, period):
    earlier = Q(year__lt=period.year) | Q(year=period.year, month__lt=period.month)
    open_periods = AccountingPeriod.objects.filter(earlier, book=book, is_closed=False)
    return BusinessAction.objects.filter(
        entity=period._meta.label, action='period_reopen', object_id__in=open_periods.values('pk'),
    ).exists()


def check_later_periods(book, period):
    later = Q(year__gt=period.year) | Q(year=period.year, month__gt=period.month)
    periods = AccountingPeriod.objects.filter(later, book=book)
    if periods.filter(is_closed=True).exists() or Voucher.objects.filter(
        period__in=periods, status=Voucher.Status.POSTED,
    ).exists():
        raise ValidationError('后续期间已有过账或已结账。')


def validated_lines(voucher, source_lines):
    from .configuration import dimensions, effective

    settings = effective(voucher.book, voucher.period.starts)
    category_codes = dict(voucher.book.auxcategory_set.values_list('code', 'pk'))
    account_ids = {line['account'] for line in source_lines}
    accounts = Account.objects.filter(book=voucher.book, children__isnull=True).in_bulk(account_ids)
    item_ids = {pk for row in source_lines for pk in row.get('aux_items', [])}
    items = AuxItem.objects.filter(category__book=voucher.book).in_bulk(item_ids)
    lines, line_items = [], []
    for number, row in enumerate(source_lines, 1):
        account = accounts.get(row['account'])
        original_binding = row.get('original_binding', False)
        if account is None or not account.enabled and not original_binding:
            raise ValidationError(f'第 {number} 行须选择本账套已启用的明细科目。')
        debit, credit = row.get('debit', ZERO), row.get('credit', ZERO)
        if (debit == ZERO) == (credit == ZERO):
            raise ValidationError(f'第 {number} 行借贷只能有一侧非零。')
        requested = row.get('aux_items', [])
        if any(pk not in items or not items[pk].enabled and not original_binding for pk in requested):
            raise ValidationError(f'第 {number} 行核算项目无效。')
        selected = [items[pk] for pk in requested]
        categories = {item.category_id for item in selected}
        required = set(account.aux_category_ids)
        applicable = dimensions(settings, account)
        if applicable is not None:
            required = {category_codes[key] for key, mode in applicable.items() if mode == 'required'}
            if categories - {category_codes[key] for key in applicable} and not original_binding:
                raise ValidationError(f'第 {number} 行包含该科目不适用的核算类别。')
        if len(categories) != len(selected) or (required - categories and not original_binding):
            raise ValidationError(f'第 {number} 行核算类别重复或未填写必填项目。')
        selected.sort(key=lambda item: item.category_id)
        aux_key = '|'.join(str(item.pk) for item in selected)
        if len(aux_key) > VoucherLine._meta.get_field('aux_key').max_length:
            raise ValidationError(f'第 {number} 行核算项目过多。')
        currency = row.get('currency') or voucher.book.currency
        rate = row.get('exchange_rate', Decimal('1'))
        amount = debit or credit
        original = row.get('original_amount', amount)
        if rate <= 0 or (currency == voucher.book.currency and rate != 1):
            raise ValidationError(f'第 {number} 行汇率无效。')
        if (original * rate).quantize(CENT, rounding=ROUND_HALF_UP) != amount:
            raise ValidationError(f'第 {number} 行原币换算与入账金额不一致。')
        quantity = row.get('quantity', ZERO)
        unit_price = row.get('unit_price')
        if (quantity or unit_price is not None) and not (account.is_quantity and account.unit):
            raise ValidationError(f'第 {number} 行科目未配置数量核算单位。')
        lines.append(VoucherLine(
            voucher=voucher, line_no=number, account=account, summary=row.get('summary') or voucher.summary,
            debit=debit, credit=credit, currency=currency, exchange_rate=rate, original_amount=original,
            quantity=quantity, unit=account.unit if account.is_quantity else '', unit_price=unit_price,
            aux_key=aux_key,
        ))
        line_items.append(selected)
    return lines, line_items


def save_lines(voucher, source_lines):
    lines, line_items = validated_lines(voucher, source_lines)
    voucher.lines.all().delete()
    VoucherLine.objects.bulk_create(lines)
    VoucherLineAux.objects.bulk_create([
        VoucherLineAux(line=line, category_id=item.category_id, item=item, code=item.code, name=item.name)
        for line, selected in zip(lines, line_items) for item in selected
    ])


@transaction.atomic
def save_draft(book_id, actor, data, voucher_id=None, *, history_reference=False):
    book = lock_book(book_id)
    header = {key: data[key] for key in ('period', 'voucher_word', 'voucher_date', 'summary', 'attachment_count')}
    header['period'] = (
        AccountingPeriod.objects.get(book=book, pk=header['period'])
        if history_reference else lock_period(book, header['period'])
    )
    header['voucher_word'] = VoucherWord.objects.get(book=book, pk=header['voucher_word'])
    check_date(header['period'], header['voucher_date'])
    if voucher_id is None:
        voucher = Voucher(book=book, creator=actor, dept_belong_id=actor.dept_id,
                          is_history_reference=history_reference)
    else:
        voucher, _ = locked_voucher(book, voucher_id)
        require_draft(voucher)
        if voucher.is_readonly_source or voucher.correction == Voucher.Correction.RED:
            raise ValidationError('此凭证的分录只能由生成动作维护。')
        if voucher.voucher_no and (
            voucher.period_id != header['period'].pk or voucher.voucher_word_id != header['voucher_word'].pk
        ):
            raise ValidationError('已分配正式号码的凭证不能更改期间或凭证字。')
    for key, value in header.items():
        setattr(voucher, key, value)
    voucher.modifier = actor
    voucher.save()
    save_lines(voucher, data['lines'])
    return voucher


def balanced(voucher):
    lines = list(voucher.lines.select_related('account'))
    if len(lines) < 2 or sum(line.debit - line.credit for line in lines) != ZERO:
        raise ValidationError('审核和过账要求至少两条有效分录且借贷相等。')
    if any(line.account.book_id != voucher.book_id or not line.account.enabled for line in lines):
        raise ValidationError('分录科目不属于本账套或已停用。')
    return lines


def apply_balance(voucher, lines, multiplier):
    totals = defaultdict(lambda: [ZERO, ZERO, ZERO, ZERO])
    for line in lines:
        values = totals[line.account_id, line.currency, line.aux_key]
        values[0] += line.debit
        values[1] += line.credit
        values[2 if line.debit else 3] += line.quantity
    for (account_id, currency, aux_key), values in sorted(totals.items()):
        balance, _ = AccountPeriodBalance.objects.select_for_update().get_or_create(
            book_id=voucher.book_id, period_id=voucher.period_id,
            account_id=account_id, currency=currency, aux_key=aux_key,
        )
        for field, amount in zip(('debit', 'credit', 'debit_quantity', 'credit_quantity'), values):
            setattr(balance, field, getattr(balance, field) + multiplier * amount)
        balance.save(update_fields=['debit', 'credit', 'debit_quantity', 'credit_quantity', 'update_datetime'])


@transaction.atomic
def transition(book_id, voucher_id, action, actor, reason=''):
    book = lock_book(book_id)
    voucher, period = locked_voucher(book, voucher_id)
    if voucher.voided_at:
        raise ValidationError('凭证已作废。')
    status = Voucher.Status
    before = audit_state(voucher)
    removed_ledger_journals = None
    now = timezone.now()
    if action == 'audit' and voucher.status == status.DRAFT:
        if voucher.creator_id == actor.pk:
            raise ValidationError('制单人不能审核自己的凭证。')
        if voucher.is_readonly_source and voucher.generation_rows.filter(source_values__has_key='issue_stock').exists():
            from .generation import validate_generated
            validate_generated(voucher)
        balanced(voucher)
        voucher.status, voucher.auditor, voucher.audited_at = status.AUDITED, actor, now
    elif action == 'unaudit' and voucher.status == status.AUDITED:
        voucher.status, voucher.auditor, voucher.audited_at = status.DRAFT, None, None
    elif action == 'post' and voucher.status == status.AUDITED:
        if earlier_reopening(book, period):
            raise ValidationError('前期已反月结，请重新月结后再过账。')
        if voucher.is_readonly_source:
            from .generation import validate_generated
            validate_generated(voucher)
        if voucher.correction == Voucher.Correction.RED and voucher.reversed_from.is_readonly_source:
            from .generation import check_dependents
            check_dependents(voucher.reversed_from)
        check_date(period, voucher.voucher_date)
        lines = balanced(voucher)
        if voucher.voucher_no is None:
            last = Voucher.objects.filter(
                book=book, period=period, voucher_word=voucher.voucher_word,
            ).aggregate(last=Max('voucher_no'))['last']
            voucher.voucher_no = (last or 0) + 1
        apply_balance(voucher, lines, 1)
        voucher.status, voucher.poster, voucher.posted_at = status.POSTED, actor, now
    elif action == 'unpost' and voucher.status == status.POSTED:
        if not reason.strip():
            raise ValidationError('反过账必须填写原因。')
        check_later_periods(book, period)
        if voucher.corrections.filter(voided_at__isnull=True).exists():
            raise ValidationError('本凭证存在有效更正凭证，请先处理关联。')
        if voucher.is_readonly_source:
            from .generation import check_dependents
            check_dependents(voucher)
        if voucher.correction == Voucher.Correction.RED and voucher.reversed_from.is_readonly_source and not (
            voucher.reversed_from.generation_rows.filter(is_active=True).exists()
        ):
            raise ValidationError('此冲销已释放原业务来源，不能反过账。')
        from .models import CashBankJournal
        _, deleted = CashBankJournal.objects.filter(
            voucher_line__voucher=voucher, origin=CashBankJournal.Origin.LEDGER,
        ).delete()
        removed_ledger_journals = deleted.get(CashBankJournal._meta.label, 0)
        apply_balance(voucher, voucher.lines.all(), -1)
        voucher.status, voucher.poster, voucher.posted_at = status.AUDITED, None, None
    elif action == 'void' and voucher.status == status.DRAFT:
        if voucher.is_readonly_source and not voucher.is_closing_pnl:
            raise ValidationError('业务生成凭证须在生成入口撤销。')
        voucher.voided_at = now
    else:
        raise ValidationError('当前状态不允许此操作。')
    voucher.modifier = actor
    voucher.save()
    log(voucher, action, actor, before, reason.strip(), removed_ledger_journals=removed_ledger_journals)
    return voucher


@transaction.atomic
def create_correction(book_id, voucher_id, actor, data):
    book = lock_book(book_id)
    original = Voucher.objects.select_for_update().get(book=book, pk=voucher_id)
    if original.status != Voucher.Status.POSTED:
        raise ValidationError('只能对已过账凭证创建更正。')
    kind = data['correction']
    if original.is_readonly_source and kind == Voucher.Correction.RED:
        from .generation import check_dependents
        check_dependents(original)
    period = lock_period(book, data['period'])
    check_date(period, data['voucher_date'])
    word = VoucherWord.objects.get(book=book, pk=data['voucher_word'])
    if kind == Voucher.Correction.RED and original.corrections.filter(
        correction=kind, voided_at__isnull=True,
    ).exists():
        raise ValidationError('已存在有效红字冲销凭证。')
    voucher = Voucher.objects.create(
        book=book, period=period, voucher_word=word, voucher_date=data['voucher_date'],
        summary=data['summary'], attachment_count=data['attachment_count'],
        reversed_from=original, correction=kind, creator=actor, modifier=actor, dept_belong_id=actor.dept_id,
    )
    if kind == Voucher.Correction.RED:
        for source in original.lines.prefetch_related('aux_links'):
            line = VoucherLine.objects.create(
                voucher=voucher, account_id=source.account_id, line_no=source.line_no,
                summary=voucher.summary, debit=-source.debit, credit=-source.credit,
                currency=source.currency, original_amount=-source.original_amount, exchange_rate=source.exchange_rate,
                quantity=-source.quantity, unit=source.unit, unit_price=source.unit_price, aux_key=source.aux_key,
            )
            VoucherLineAux.objects.bulk_create([
                VoucherLineAux(line=line, category_id=link.category_id, item_id=link.item_id,
                               code=link.code, name=link.name)
                for link in source.aux_links.all()
            ])
    else:
        save_lines(voucher, data['lines'])
    log(voucher, kind, actor, {'reversed_from': original.pk})
    return voucher
