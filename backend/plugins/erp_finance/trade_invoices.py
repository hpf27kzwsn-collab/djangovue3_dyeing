from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, F, Sum, When

from . import configuration, generation, phase4, posting
from .models import Account, AccountingPeriod, FinanceInvoice, FinanceInvoiceAllocation, VoucherWord
from .source_adapters import decimal_source
from .voucher_rules import PURCHASE_ESTIMATES


def account(book, code):
    return Account.objects.get(book=book, code=code).pk


@transaction.atomic
def register(book_id, actor, data):
    book = posting.lock_book(book_id)
    family = 'supplier' if data['direction'] == 'purchase' else 'customer'
    partner = phase4.item_for(book, data['partner'], family)
    number = data['number'].strip().upper()
    invoice_code = data['invoice_code'].strip().upper()
    if FinanceInvoice.objects.filter(book=book, direction=data['direction'], invoice_code=invoice_code, number=number).exclude(
        status='voided',
    ).exists():
        raise ValidationError('该方向已登记同号有效发票。')
    if family == 'supplier' and generation.VoucherGenerationLog.objects.filter(
            voucher__book=book, rule__code='invoice', business_reference__iexact=number, partner_item=partner,
            is_active=True, invoice_source_allocations__isnull=True, inventory_line__isnull=True).exists():
        raise ValidationError('此票号已有旧暂估直录凭证，请先核实原凭证。')
    original = None
    if data.get('original'):
        original = FinanceInvoice.objects.filter(pk=data['original'], book=book, direction=data['direction'],
                                                  partner=partner, status='confirmed', original__isnull=True).first()
        if original is None or data['invoice_date'] < original.invoice_date:
            raise ValidationError('请选择同往来有效蓝票，红票日期须在原票之后。')
    if (not original and (data['net'] <= 0 or data['tax'] < 0)
            or original and (data['net'] >= 0 or data['tax'] > 0)):
        raise ValidationError('蓝票与红票票面金额方向不正确。')
    return FinanceInvoice.objects.create(
        book=book, partner=partner, number=number, invoice_code=invoice_code, currency=book.currency,
        original=original, creator=actor, **{key: data[key] for key in ('direction', 'invoice_date', 'kind', 'medium', 'net', 'tax')},
    )


def measures(rows):
    return rows.aggregate(quantity=Sum('quantity', default=posting.ZERO),
                          net=Sum('net', default=posting.ZERO), tax=Sum('tax', default=posting.ZERO))


def open_quantities(sources, *, purchase):
    ids = [row.pk for row in sources]
    if purchase:
        # 新发票和旧入口各生成一条有效制证关联，蓝票、退货和红票从同一账务口径取数。
        used = generation.purchase_allocations(ids).filter(is_active=True).order_by().annotate(
            source_id=Case(When(rule__code='purchase-invoice-red', then=F('matched__matched_id')),
                           default=F('matched_id')),
        ).values('source_id').annotate(total=Sum('allocated_quantity'))
        totals = {row['source_id']: row['total'] for row in used}
    else:
        issued = FinanceInvoiceAllocation.objects.filter(source_id__in=ids, invoice__status='confirmed').order_by()
        totals = dict(issued.values_list('source_id').annotate(total=Sum('quantity')))
        returns = generation.VoucherGenerationLog.objects.filter(
            matched_id__in=ids, rule__code='delivery-return', is_active=True, voucher__voided_at__isnull=True,
        ).order_by()
        for pk, quantity in returns.values_list('matched_id').annotate(total=Sum('allocated_quantity')):
            totals[pk] = totals.get(pk, posting.ZERO) + quantity
    return {row.pk: row.allocated_quantity - totals.get(row.pk, posting.ZERO) for row in sources}


def proposal(invoice, data):
    book = invoice.book
    purchase = invoice.direction == FinanceInvoice.Direction.PURCHASE
    source = generation.match_log(book, data['source'], PURCHASE_ESTIMATES if purchase else {'delivery'}, draft=True)
    if source.partner_item_id != invoice.partner_id:
        raise ValidationError('核销来源的往来单位与发票不一致。')
    unit = source.source_values.get('invoice_unit') or (
        '件' if source.rule.code == 'article-in' else 'kg')
    if unit != data['unit'] or source.allocated_quantity <= 0:
        raise ValidationError('发票计量单位须与来源已确认的计费数量一致。')
    prior = FinanceInvoiceAllocation.objects.filter(source=source, invoice__status='confirmed')
    totals = measures(prior)
    original = None
    if invoice.original_id:
        original = invoice.original.allocations.filter(source=source).first()
        if original is None:
            raise ValidationError('原蓝票没有相同业务来源的分配。')
        refunds = measures(prior.filter(original=original))
        if any(not -getattr(original, key) <= refunds[key] + data[key] <= 0
               for key in ('quantity', 'net', 'tax')):
            raise ValidationError('红票超过原蓝票分配的可冲回数额。')
        if data['quantity'] >= 0 or data['net'] >= 0 or data['tax'] > 0:
            raise ValidationError('请按红票金额和负数数量登记分配。')
    elif (data['quantity'] <= 0 or data['net'] <= 0 or data['tax'] < 0
          or data['quantity'] > open_quantities([source], purchase=purchase)[source.pk]):
        raise ValidationError('本次匹配须为正数，开票量不得超过扣除已开票及退货后的剩余量。')
    return FinanceInvoiceAllocation(
        invoice=invoice, source=source, original=original, variance_account_id=data.get('variance_account'),
        **{key: data[key] for key in ('quantity', 'unit', 'net', 'tax')},
    ), totals['quantity']


def purchase_lines(invoice, rows, period, word, actor, tax_treatment):
    if invoice.tax and not tax_treatment:
        raise ValidationError('请确认采购发票税额的抵扣或成本归属。')
    vouchers = generation.generate(invoice.book_id, actor, {
        'rule': 'invoice', 'period': period.pk, 'voucher_word': word, 'voucher_date': invoice.invoice_date,
        'group_by': 'per_doc', 'items': [{
            'match': row.source_id, 'reference': invoice.number, 'partner_item': invoice.partner_id,
            'net': row.net, 'tax': row.tax, 'quantity': row.quantity, 'tax_treatment': tax_treatment,
            'variance_account': row.variance_account_id,
        } for row, _ in rows],
    }, None, draft_sources=True)
    return {entry.matched_id: entry for voucher in vouchers for entry in voucher.generation_rows.all()}


def tax_and_net(source):
    price = source.source_values.get('finance_price')
    if price:
        return decimal_source(price['net']), decimal_source(price['tax'])
    raise ValidationError('该历史应收缺少可确认的原价税分项，请按原凭证核实。')


def sale_lines(book, row, old_quantity):
    source = row.source
    net, tax = tax_and_net(source)
    allocated = lambda total: (
        generation.cents(total * (old_quantity + row.quantity) / source.allocated_quantity)
        - generation.cents(total * old_quantity / source.allocated_quantity)
    )
    original_net, original_tax = allocated(net), allocated(tax)
    gross_delta = row.net + row.tax - original_net - original_tax
    accounts = source.source_values['finance_accounts']
    auxiliary = source.source_values['finance_aux']
    deferred = account(book, '222106')
    prior_tax = accounts.get('tax')
    lines = [
        {'account': accounts['debit'], 'debit': gross_delta, 'aux_items': auxiliary['debit'], 'original_binding': True},
        {'account': accounts['income'], 'credit': row.net - original_net, 'aux_items': auxiliary['income'], 'original_binding': True},
        {'account': account(book, '22210107'), 'credit': row.tax - (0 if prior_tax == deferred else original_tax)},
    ]
    if prior_tax == deferred:
        lines.append({'account': deferred, 'debit': original_tax})
    return gross_delta, lines


def difference_vouchers(invoice, rows, period, word, actor):
    book = invoice.book
    code = 'sales-invoice' if invoice.direction == 'sale' else 'purchase-invoice-red'
    lines, logs = [], []
    for row, quantity in rows:
        if row.original_id:
            delta, changes, restored = reverse_invoice(book, row)
        else:
            delta, changes = sale_lines(book, row, quantity)
            restored = posting.ZERO
        changes = [line for line in changes if line.get('debit') or line.get('credit')]
        if not changes:
            continue
        lines.extend(changes)
        binding = row.source.source_values.get('finance_accounts') if code == 'sales-invoice' else row.original.generated.source_values.get('finance_accounts')
        logs.append({'matched': row.source if code == 'sales-invoice' else row.original.generated,
                     'idempotency_key': f'{book.pk}:{code}:{invoice.pk}:{row.source_id}',
                     'business_reference': invoice.number, 'partner': invoice.partner.code, 'partner_item': invoice.partner,
                     'allocated_quantity': row.quantity, 'allocated_amount': delta, 'estimate_cleared': -restored,
                     'source_values': {'finance_accounts': binding or {}, **getattr(row, '_cost_adjustments', {})}})
    if not lines:
        return {}
    voucher = phase4.mechanism(book, period, word, actor, code, f'发票核销 {invoice.number}', lines, logs,
                               invoice.invoice_date)
    from .variance import record
    record(voucher.generation_rows.all())
    return {entry.matched_id: entry for entry in voucher.generation_rows.all()}


def reverse_invoice(book, row):
    if row.invoice.direction == 'sale':
        # 红票退回已开票的价税；此前已按实退冲减的部分由财务核销引用原更正。
        accounts = row.source.source_values['finance_accounts']
        auxiliary = row.source.source_values['finance_aux']
        gross = row.net + row.tax
        return gross, [
            {'account': accounts['debit'], 'debit': gross, 'aux_items': auxiliary['debit'], 'original_binding': True},
            {'account': accounts['income'], 'credit': row.net, 'aux_items': auxiliary['income'], 'original_binding': True},
            {'account': account(book, '22210107'), 'credit': row.tax},
        ], posting.ZERO
    origin = row.original.generated
    if origin is None:
        raise ValidationError('原采购发票未形成可引用的应付。')
    payable = configuration.original_line(origin, 'credit', row.net + row.tax)
    previous = measures(row.original.red_allocations.filter(invoice__status='confirmed'))['quantity']
    restore = generation.cents(origin.estimate_cleared * -(previous + row.quantity) / row.original.quantity)
    restore -= generation.cents(origin.estimate_cleared * -previous / row.original.quantity)
    temporary = configuration.original_line(origin.advance or row.source, 'credit', restore)
    account_tax = origin.source_values.get('tax_account')
    variance = origin.source_values.get('variance') or {}
    net_difference = row.net + restore + (row.tax if origin.source_values.get('tax_treatment') == 'cost' else posting.ZERO)
    lines = [
        payable,
        temporary,
    ]
    if row.tax and account_tax:
        lines.append({'account': account_tax, 'debit': row.tax, 'original_binding': True})
    if net_difference:
        if origin.source_values.get('split'):
            from .variance import split
            settings = configuration.effective(book, row.invoice.invoice_date)
            changes, snapshot = split(book, settings, row.source, row.invoice.partner, row.variance_account_id,
                                      net_difference, row.invoice.invoice_date, blue=origin,
                                      fraction=(-previous / row.original.quantity,
                                                -(previous + row.quantity) / row.original.quantity))
            row._cost_adjustments = {'split': snapshot}
            return -(row.net + row.tax), lines + changes, restore
        if row.variance_account_id and row.variance_account_id != variance.get('account'):
            settings = configuration.effective(book, row.invoice.invoice_date)
            variance = generation.variance_line(book, settings, row.source, row.invoice.partner,
                                                row.variance_account_id, net_difference)
        if not variance:
            raise ValidationError('请确认采购红票对应的成本调整科目。')
        if 'debit' not in variance:
            variance = {**variance, 'debit': net_difference, 'original_binding': True}
        lines.append(variance)
    return -(row.net + row.tax), lines, restore


@transaction.atomic
def confirm(book_id, invoice_id, actor, data):
    book = posting.lock_book(book_id)
    invoice = FinanceInvoice.objects.select_for_update().get(book=book, pk=invoice_id)
    if invoice.status != FinanceInvoice.Status.PENDING:
        return invoice
    paths = {'stock_source' in row for row in data['allocations']}
    if len(paths) != 1:
        raise ValidationError('同一张发票不能混用月末收货和原暂估凭证。')
    stock = paths.pop()
    if invoice.original_id and stock != invoice.original.allocations.filter(stock_source__isnull=False).exists():
        raise ValidationError('红票须沿用原蓝票的匹配方式。')
    if stock:
        from .inventory_matching import purchase_allocations
        return purchase_allocations(invoice, data, actor)
    rows = [proposal(invoice, item) for item in data['allocations']]
    if len({row.source_id for row, _ in rows}) != len(rows):
        raise ValidationError('同一张票的同一来源请合并为一行。')
    if (sum(row.net for row, _ in rows), sum(row.tax for row, _ in rows)) != (invoice.net, invoice.tax):
        raise ValidationError('分配净额和税额须分别等于票面金额。')
    period, _ = AccountingPeriod.objects.get_or_create(
        book=book, year=invoice.invoice_date.year, month=invoice.invoice_date.month,
    )
    word = VoucherWord.objects.get(book=book, name='记')
    purchase = invoice.direction == 'purchase' and not invoice.original_id
    logs = (purchase_lines(invoice, rows, period, word.pk, actor, data.get('tax_treatment')) if purchase
            else difference_vouchers(invoice, rows, period, word.pk, actor))
    entries = []
    for row, _ in rows:
        matched_id = row.original.generated_id if invoice.direction == 'purchase' and invoice.original_id else row.source_id
        row.generated = logs.get(matched_id)
        row.creator = actor
        entries.append(row)
    FinanceInvoiceAllocation.objects.bulk_create(entries)
    invoice.status = FinanceInvoice.Status.CONFIRMED
    invoice.save(update_fields=['status', 'update_datetime'])
    return invoice
