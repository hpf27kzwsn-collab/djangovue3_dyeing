from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404

from .models import Account, AuxCategory, VoucherLine, VoucherLineAux


BASE_COLUMNS = [
    ('voucher_date', '日期'), ('voucher_number', '凭证字号'), ('summary', '摘要'),
    ('debit', '借方金额'), ('credit', '贷方金额'), ('balance', '余额'),
]


def subgroup_ids(book, pk):
    parents = list(Account.objects.filter(book=book).values_list('pk', 'parent_id'))
    ids = {pk}
    while new := {account for account, parent in parents if parent in ids and account not in ids}:
        ids.update(new)
    return sorted(ids)


def query(book, period, params):
    start, end = params.get('start', period.starts), params.get('end', period.ends)
    source = VoucherLine.objects.filter(voucher__book=book, voucher__status='posted', voucher__voided_at__isnull=True,
                                       voucher__voucher_date__range=(start, end)).order_by()
    clauses = ['v.book_id = %s', "v.status = 'posted'", 'v.voided_at IS NULL', 'v.voucher_date <= %s']
    values = [book.pk, end]
    if root := params.get('account'):
        get_object_or_404(Account, book=book, pk=root)
        selected = subgroup_ids(book, root)
        source = source.filter(account_id__in=selected)
        clauses.append('l.account_id IN (' + ','.join(['%s'] * len(selected)) + ')')
        values.extend(selected)
    if currency := params.get('currency'):
        source = source.filter(currency=currency)
        clauses.append('l.currency = %s')
        values.append(currency)
    if item := params.get('aux_item'):
        source = source.filter(Exists(VoucherLineAux.objects.filter(line_id=OuterRef('pk'), item_id=item)))
        clauses.append('EXISTS (SELECT 1 FROM erp_finance_voucherlineaux f WHERE f.line_id=l.id AND f.item_id=%s)')
        values.append(item)

    join, prefix, include_empty = '', [], False
    if params.get('axis') == 'aux':
        category_id = params.get('axis_category')
        if not category_id:
            raise ValidationError('请选择多栏账的核算类别。')
        category = get_object_or_404(AuxCategory, book=book, pk=category_id)
        links = VoucherLineAux.objects.filter(category=category, line__in=source)
        options = list(links.order_by('item__code', 'item_id').values_list(
            'item_id', 'item__code', 'item__name',
        ).distinct())
        include_empty = source.exclude(Exists(links.filter(line_id=OuterRef('pk')))).exists()
        axis = 'x.item_id'
        join = 'LEFT JOIN erp_finance_voucherlineaux x ON x.line_id = l.id AND x.category_id = %s'
        prefix = [category.pk]
    else:
        axis = 'l.account_id'
        options = list(source.order_by('account__code', 'account_id').values_list(
            'account_id', 'account__code', 'account__name',
        ).distinct())

    columns = list(BASE_COLUMNS)
    sums = []
    for pk, code, name in options:
        key = f'axis_{pk}'
        columns.append((key, f'{code} {name}'))
        sums.append(f'SUM(CASE WHEN axis_id = %s THEN debit - credit ELSE 0 END) AS {key}')
    if include_empty:
        columns.append(('axis_unassigned', '未指定核算项目'))
        sums.append('SUM(CASE WHEN axis_id IS NULL THEN debit - credit ELSE 0 END) AS axis_unassigned')
    columns_sql = ', ' + ', '.join(sums) if sums else ''
    return f"""
        WITH lines AS (
            SELECT v.id AS voucher_id, v.voucher_date, w.name || ' ' || v.voucher_no AS voucher_number,
                v.summary, l.debit, l.credit, {axis} AS axis_id
            FROM erp_finance_voucherline l
            JOIN erp_finance_voucher v ON v.id = l.voucher_id
            JOIN erp_finance_voucherword w ON w.id = v.voucher_word_id
            {join}
            WHERE {' AND '.join(clauses)}
        ), amounts AS (
            SELECT voucher_id, voucher_date, voucher_number, summary,
                SUM(debit) AS debit, SUM(credit) AS credit {columns_sql}
            FROM lines GROUP BY voucher_id, voucher_date, voucher_number, summary
        ), ledger AS (
            SELECT amounts.*, SUM(debit - credit) OVER (
               ORDER BY voucher_date, voucher_id ROWS UNBOUNDED PRECEDING
            ) AS balance FROM amounts
        )
        SELECT * FROM ledger WHERE voucher_date >= %s ORDER BY voucher_date, voucher_id
    """, [*prefix, *values, *(pk for pk, _, _ in options), start], columns
