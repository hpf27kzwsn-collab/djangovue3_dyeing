"""Keep the customer's gross advance available while accounting separately for deferred VAT."""
from decimal import Decimal

from django.core.exceptions import ValidationError

from .models import Account
from .posting import ZERO


def receive(book, settings, lines, liability, log):
    from .generation import cents
    values = log.setdefault('source_values', {})
    values['advance_account'] = liability['account']
    sales = settings.get('sales', {})
    if not sales.get('split_advance'):
        return
    if sales.get('tax_rate') is None:
        raise ValidationError('预收拆税须先确认适用税率。')
    rate = Decimal(str(sales['tax_rate']))
    gross = liability['credit']
    tax = gross - cents(gross / (1 + rate))
    account = Account.objects.filter(book=book, code='222106', enabled=True, children__isnull=True).first()
    if not account or not Account.objects.filter(book=book, pk=liability['account'], code='2204').exists():
        raise ValidationError('请核实合同负债和待转销项税额科目。')
    values.update(advance_tax=str(tax), advance_rate=str(rate), advance_tax_account=account.pk)
    if tax:
        liability['credit'] -= tax
        lines.append({'account': account.pk, 'credit': tax, 'aux_items': []})


def apply(advance, lines, liability, log, reserved=None):
    from .generation import cents, open_amount
    values = advance.source_values
    if values.get('advance_account'):
        liability['account'] = values['advance_account']
    if 'advance_tax' not in values:
        return
    # Read the actual tax released. Earlier partial applications might have been reversed.
    total_tax = Decimal(values['advance_tax'])
    remaining = open_amount(advance)
    remaining_tax = total_tax
    for rows in (advance.advance_uses.all(), advance.allocations.filter(rule__code='receipt-refund')):
        for record in rows.filter(is_active=True, voucher__voided_at=None).values_list('source_values', flat=True):
            remaining_tax += Decimal(record['advance_tax'])
    gross = liability['debit']
    if reserved is not None:
        remaining -= reserved[advance.pk] - gross
        remaining_tax -= reserved[('tax', advance.pk)]
    if not ZERO < gross <= remaining or not ZERO <= remaining_tax <= remaining:
        raise ValidationError('请核对预收款可用余额和剩余待转税额。')
    tax = cents(remaining_tax * gross / remaining)
    if reserved is not None:
        reserved[('tax', advance.pk)] += tax
    log.setdefault('source_values', {})['advance_tax'] = str(-tax)
    if tax:
        liability['debit'] -= tax
        if not liability['debit']:
            lines.remove(liability)
        lines.append({'account': values['advance_tax_account'], 'debit': tax, 'aux_items': [],
                      'original_binding': True})
