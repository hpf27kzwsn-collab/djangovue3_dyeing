"""历史按实际生成的凭证隔离，撤销后允许同一流水再次制证。"""
from collections import defaultdict

from django.db.models import Exists, OuterRef, Q

from .generation import open_amounts
from .models import CashBankAccount, CashBankJournal, Voucher, VoucherGenerationLog, VoucherLine
from .selection import invoice_numbers, valid_sources
from .voucher_rules import PAYABLES, RECEIPTS

PAYMENTS = {'bank-payment','cash-payment'}
CASH_RULES = RECEIPTS | PAYMENTS | {'receipt-refund','payment-refund'}


def prepayment_sources(entries):
    journals = {e.pk:e for e in entries if e.purpose=='purchase_payment' and e.voucher_line_id}
    if not journals:
        return {}
    voucher_ids = [e.voucher_line.voucher_id for e in journals.values()]
    rows = valid_sources(VoucherGenerationLog.objects.select_related('rule').filter(
        voucher_id__in=voucher_ids, voucher__status='posted', rule__code__in=PAYMENTS,
        matched__isnull=True))
    by_voucher = defaultdict(list)
    for row in rows:
        by_voucher[row.voucher_id].append(row)
    eligible = {}
    for key, entry in journals.items():
        matches = by_voucher[entry.voucher_line.voucher_id]
        if len(matches) != 1:
            continue
        row = matches[0]
        if (row.source_values.get('cash_journal') == key and row.partner_item_id
                and row.idempotency_key == f'{entry.voucher_line.voucher.book_id}:cash-journal:{key}'
                and row.partner_item_id == entry.partner_id and row.advance_amount > 0
                and row.allocated_amount == entry.credit and entry.voucher_line.credit == entry.credit
                and row.source_values.get('advance_account')):
            eligible[key] = row
    return eligible


def prepayments(entries):
    eligible = prepayment_sources(entries)
    amounts = open_amounts(list(eligible.values()))
    return {key:format(amounts[row.pk],'.2f') for key,row in eligible.items() if amounts[row.pk]>0}


def status(row):
    if row.corrected:
        return '已红冲'
    if row.voucher.voided_at:
        return '已撤销'
    return row.voucher.get_status_display() if row.is_active else '已失效'


def original_accounts(book, voucher_ids):
    accounts = list(CashBankAccount.objects.filter(book=book).values_list('id','account_id','bank_item_id'))
    lines = VoucherLine.objects.filter(voucher_id__in=voucher_ids, line_no=1).prefetch_related('aux_links')
    for line in lines:
        aux = {link.item_id for link in line.aux_links.all()}
        ids = [pk for pk,account,item in accounts if account==line.account_id and item in aux]
        if not ids and not aux:
            ids = [pk for pk,account,item in accounts if account==line.account_id and not item]
        if len(ids)==1:
            yield line.voucher_id, (line,ids[0])


def verified_cash(main, original, cash_ids, expected=None):
    if not original:
        return False
    line, account_id = original
    incoming = main.rule.code in RECEIPTS | {'payment-refund'}
    return ((expected is None or expected == account_id) and (cash_ids is None or account_id in cash_ids)
            and (line.debit if incoming else line.credit) == main.allocated_amount
            and not (line.credit if incoming else line.debit))


def history(book, *, entry=None, payment=None, cash_ids=None):
    corrections = Voucher.objects.filter(reversed_from_id=OuterRef('voucher_id'), correction='red',
                                          status='posted',voided_at__isnull=True)
    logs = VoucherGenerationLog.objects.filter(voucher__book=book).select_related(
        'rule','voucher','partner_item','inventory_line').annotate(corrected=Exists(corrections))
    mains = logs.filter(matched__isnull=True,rule__code__in=CASH_RULES)
    unknown = {'groups':[], 'notice':'未确认归属'}
    if payment:
        from .oa_adapter import pay_key, oa
        proof = logs.filter(voucher_id=payment.voucher_id, matched__isnull=True, rule__code='oa-payment',
                            source_model=oa.SOURCE,source_pk=payment.instance_id,idempotency_key=pay_key(payment.instance))
        if payment.instance.finance.partner_id:
            mains = list(mains.filter(voucher_id=payment.voucher_id, rule__code__in=PAYMENTS,
                                      partner_item_id=payment.instance.finance.partner_id))
            original = dict(original_accounts(book,[payment.voucher_id])).get(payment.voucher_id)
            if (len(mains)!=1 or not proof.exists() or not payment.cash_account_id
                    or not verified_cash(mains[0],original,cash_ids,payment.cash_account_id)
                    or mains[0].allocated_amount!=payment.paid_amount):
                return unknown
            journal = mains[0].source_values.get('cash_journal')
            if (not journal or (payment.cash_journal_id and journal!=payment.cash_journal_id)
                    or mains[0].idempotency_key!=f'{book.pk}:cash-journal:{journal}'):
                return unknown
        else:
            mains = list(proof)
            if len(mains)!=1:
                return unknown
    elif entry.origin == CashBankJournal.Origin.LEDGER:
        if not entry.voucher_line_id:
            return unknown
        line = entry.voucher_line
        mains = list(mains.filter(voucher_id=line.voucher_id))
        if (len(mains)!=1 or line.account_id != entry.cash_account.account_id
                or line.debit!=entry.debit or line.credit!=entry.credit
                or mains[0].allocated_amount!=entry.debit+entry.credit
                or (mains[0].rule.code in RECEIPTS | {'payment-refund'}) != (entry.debit>0)
                or VoucherLine.objects.filter(voucher_id=line.voucher_id,
                    account_id__in=CashBankAccount.objects.filter(book=book).values('account_id')).exclude(pk=line.pk).exists()):
            return unknown
    else:
        key = f'{book.pk}:cash-journal:{entry.pk}'
        mains = list(mains.filter(idempotency_key=key).order_by('-pk'))
        # 手工撤销后可换账户。按原凭证第一条资金分录及银行辅助项核对旧账户。
        first = dict(original_accounts(book,[m.voucher_id for m in mains]))
        allowed = []
        for main in mains:
            original = first.get(main.voucher_id)
            if main.source_values.get('cash_journal') != entry.pk or not verified_cash(main,original,cash_ids):
                continue
            if main.is_active and (original[0].pk!=entry.voucher_line_id or original[1]!=entry.cash_account_id):
                continue
            allowed.append(main)
        mains = allowed
    if not mains:
        return {'groups':[]}
    main_ids = [r.pk for r in mains]
    related = logs.filter(Q(voucher_id__in=[m.voucher_id for m in mains],matched__isnull=False) |
                          Q(advance_id__in=main_ids) |
                          Q(matched_id__in=main_ids,rule__code__in=['receipt-refund','payment-refund']))
    direct, subsequent = defaultdict(list), defaultdict(list)
    targets = {}
    for row in related.select_related('matched__rule','matched__inventory_line','matched__voucher'):
        if row.matched_id:
            targets[row.matched_id] = row.matched
        if row.advance_id in main_ids or row.matched_id in main_ids:
            subsequent[row.advance_id or row.matched_id].append(row)
        else:
            direct[row.voucher_id].append(row)
    refunds = {row.voucher_id for group in subsequent.values() for row in group if not row.advance_id}
    refund_accounts = dict(original_accounts(book,refunds)) if refunds and cash_ids is not None else {}
    numbers = invoice_numbers(book, targets.values())
    balances = open_amounts([r for r in mains if r.advance_amount])
    groups = []
    for main in mains:
        items = []
        for row in direct[main.voucher_id]+subsequent[main.pk]:
            same = row.voucher_id==main.voucher_id
            target = row.matched
            if not target or target.voucher.book_id!=book.pk:
                continue
            if same:
                action = ('offset' if main.rule.code=='oa-payment' else
                          'refund' if main.rule.code in ('payment-refund','receipt-refund') else 'apply')
                if row.rule_id!=main.rule_id or not row.idempotency_key.startswith(f'{main.idempotency_key}:{action}:'):
                    continue
            elif row.advance_id:
                customer = main.rule.code in RECEIPTS
                if (row.rule.code!=('advance-apply' if customer else 'prepay-apply')
                        or target.rule.code not in ({'delivery'} if customer else PAYABLES)
                        or main.partner_item_id!=target.partner_item_id):
                    continue
            elif (row.rule.code!=('receipt-refund' if main.rule.code in RECEIPTS else 'payment-refund')
                    or row.partner_item_id!=main.partner_item_id):
                continue
            elif cash_ids is not None:
                original=refund_accounts.get(row.voucher_id)
                if not original or original[1] not in cash_ids:
                    continue
            invoices = sorted(numbers.get(row.matched_id,()))
            label = ' · '.join(filter(None, [target.rule.name, *invoices, target.source_number,
                                              target.business_reference])) if target else ''
            items.append({'action':'冲借款' if same and main.rule.code=='oa-payment' else '当次核销' if same else '后续转抵' if row.advance_id else '退款',
                          'date':row.voucher.voucher_date,'status':status(row),'source':label,
                          'reference':row.business_reference,'amount':str(row.allocated_amount)})
        groups.append({'date':main.voucher.voucher_date,'status':status(main),'amount':str(main.allocated_amount),
                       'partner':main.partner_item.name if main.partner_item_id else main.partner,
                       'reference':main.business_reference,'advance':str(main.advance_amount),
                       'remaining':str(balances[main.pk]) if main.pk in balances and main.is_active and not main.corrected else None,
                       'items':items})
    return {'groups':groups}
