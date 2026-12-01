from collections import defaultdict
from decimal import Decimal

from django.db import connection

from .cash_reports import CASH_LABELS, CASH_REPORTS, JOURNAL_FIELDS, RECONCILE_FIELDS, journal_query
from .models import Account, AuxItem, VoucherLine, VoucherLineAux
from .statements import STATEMENT_MONEY, STATEMENTS


REPORTS = {
    'chronology': '凭证序时账', 'entries': '会计分录', 'voucher-summary': '凭证汇总表',
    'general-ledger': '总账', 'account-balances': '科目余额表', 'account-details': '科目明细账',
    'aux-balances': '核算项目余额表', 'aux-details': '核算项目明细账',
    **CASH_REPORTS, 'quantity-details': '数量金额明细账', 'quantity-ledger': '数量金额总账',
    'multi-column': '多栏账', 'trial-balance': '试算平衡表', **STATEMENTS,
}

LABELS = {
    'voucher_date': '凭证日期', 'voucher_word': '凭证字', 'voucher_no': '凭证号',
    'status': '状态', 'line_no': '行号', 'summary': '摘要', 'account_code': '科目编码',
    'account_name': '科目名称', 'currency': '币别', 'exchange_rate': '汇率', 'original_amount': '原币金额',
    'creator': '制单人', 'auditor': '审核人', 'poster': '过账人', 'attachment_count': '附件数',
    'auxiliary': '核算项目', 'aux_code': '核算项目编码', 'aux_name': '核算项目名称',
    'counterpart': '对方科目', 'debit': '借方', 'credit': '贷方', 'quantity': '数量', 'unit': '单位',
    'balance': '余额', 'direction': '方向', 'voucher_count': '凭证张数', 'line_count': '分录数',
    'opening': '期初余额', 'year_opening': '年初余额', 'ytd_debit': '本年累计借方',
    'ytd_credit': '本年累计贷方', 'closing': '期末余额', 'closing_quantity': '期末数量',
    'accounting_period': '会计期间', 'opening_qty': '期初结存数量', 'opening_price': '期初结存单价',
    'in_qty': '收入数量', 'out_qty': '发出数量', 'in_price': '收入单价', 'out_price': '发出单价',
    'running_qty': '结存数量', 'running_price': '结存单价', 'closing_price': '期末结存单价',
    'ytd_in_qty': '本年累计收入数量', 'ytd_out_qty': '本年累计发出数量',
    'ytd_in_price': '本年累计收入单价', 'ytd_out_price': '本年累计发出单价',
    **CASH_LABELS,
}

MONEY_FIELDS = {
    'debit', 'credit', 'original_amount', 'balance', 'opening', 'year_opening', 'ytd_debit', 'ytd_credit', 'closing',
    'opening_debit', 'opening_credit', 'closing_debit', 'closing_credit', *STATEMENT_MONEY,
}
TRIAL_COLUMNS = {
    'account_code': '科目编码', 'account_name': '科目名称', 'opening_debit': '期初借方', 'opening_credit': '期初贷方',
    'debit': '本期借方', 'credit': '本期贷方', 'closing_debit': '期末借方', 'closing_credit': '期末贷方',
}
BALANCE_REPORTS = {'general-ledger', 'account-balances', 'aux-balances', 'quantity-ledger'}
AUX_REPORTS = {'account-balances', 'aux-balances', 'aux-details'}

ORDER = 'voucher_date, word_id, COALESCE(voucher_no, 0), voucher_id, line_no, line_id'
LINE_COLUMNS = (
    'voucher_date voucher_word voucher_no status creator auditor poster attachment_count line_no summary '
    'account_code account_name currency exchange_rate original_amount debit credit quantity unit auxiliary'
).split()


def columns_for(report, params=None):
    params = params or {}
    labels = LABELS
    split = params.get('split_aux')
    if report == 'trial-balance':
        return [{'key': key, 'title': title} for key, title in TRIAL_COLUMNS.items()]
    if report in ('cash-journal', 'bank-journal'):
        names = JOURNAL_FIELDS
    elif report == 'cash-reconcile':
        names = RECONCILE_FIELDS
    elif report == 'quantity-details':
        names = ('voucher_date voucher_word voucher_no account_code account_name summary unit '
                 'in_qty in_price debit out_qty out_price credit running_qty running_price balance auxiliary').split()
        labels = {**LABELS, 'debit': '收入金额', 'credit': '发出金额', 'balance': '结存金额'}
    elif report == 'quantity-ledger':
        names = ('accounting_period account_code account_name unit currency opening_qty opening_price opening '
                 'in_qty in_price debit out_qty out_price credit ytd_in_qty ytd_in_price ytd_debit '
                 'ytd_out_qty ytd_out_price ytd_credit closing_quantity closing_price closing auxiliary').split()
        labels = {**LABELS, 'opening': '期初结存金额', 'debit': '本期收入金额', 'credit': '本期发出金额',
                  'ytd_debit': '本年累计收入金额', 'ytd_credit': '本年累计发出金额', 'closing': '期末结存金额'}
    elif report in ('chronology', 'entries'):
        names = LINE_COLUMNS
    elif report == 'voucher-summary':
        names = 'account_code account_name currency debit credit voucher_count attachment_count line_count'.split()
    elif report.endswith('details'):
        names = LINE_COLUMNS + ['counterpart', 'balance', 'direction']
        if report == 'aux-details' and not split:
            names += ['aux_code', 'aux_name']
    else:
        names = 'account_code account_name currency year_opening opening debit credit ytd_debit ytd_credit closing closing_quantity'.split()
        if report == 'aux-balances' and not split:
            names += ['aux_code', 'aux_name']
    if params.get('expand_aux') and report in ('general-ledger', 'account-balances'):
        names += ['auxiliary']
    return [{'key': key, 'title': labels[key]} for key in names] + [
        {'key': f'aux_{pk}', 'title': title} for pk, title in params.get('aux_columns', ())
    ]


def parents_at_level(book, level):
    parents = dict(Account.objects.filter(book=book).values_list('pk', 'parent_id'))
    result = {}
    for account in parents:
        ancestors = [account]
        while (parent := parents[ancestors[-1]]) is not None:
            ancestors.append(parent)
        result[account] = ancestors[max(0, len(ancestors) - level)]
    return result


def descendant_ids(book, account):
    children = defaultdict(list)
    for pk, parent in Account.objects.filter(book=book).values_list('pk', 'parent_id'):
        children[parent].append(pk)
    descendants = [account]
    for pk in descendants:
        descendants.extend(children[pk])
    return descendants


def line_rows(book_id, params, period, report):
    filters = ['v.book_id = %s', 'v.voided_at IS NULL', 'v.voucher_date <= %s']
    values = [book_id, params.get('end', period.ends)]
    details = report.endswith('details')
    quantity = report == 'quantity-details'
    if quantity:
        filters.append('a.is_quantity = TRUE')
    if report not in ('chronology', 'entries'):
        filters.append("v.status = 'posted'")
    elif params.get('status'):
        filters.append('v.status = %s')
        values.append(params['status'])
    if not details:
        filters.append('v.voucher_date >= %s')
        values.append(params.get('start', period.starts))
    for key, expression in (('account', 'l.account_id'), ('currency', 'l.currency'), ('aux_key', 'l.aux_key')):
        if key in params:
            filters.append(expression + ' = %s')
            values.append(params[key])
    if 'account_ids' in params:
        filters.append('l.account_id = ANY(%s)')
        values.append(params['account_ids'])
    aux_details = report == 'aux-details' and not params.get('split_aux')
    aux_select, aux_join = '', ''
    if aux_details:
        aux_select = ', x.item_id AS aux_id, x.code AS aux_code, x.name AS aux_name'
        aux_join = 'JOIN erp_finance_voucherlineaux x ON x.line_id = l.id'
    if 'aux_item' in params:
        filters.append('x.item_id = %s' if aux_details else
                       'EXISTS (SELECT 1 FROM erp_finance_voucherlineaux x WHERE x.line_id = l.id AND x.item_id = %s)')
        values.append(params['aux_item'])
    if 'aux_category' in params:
        filters.append('x.category_id = %s' if aux_details else
                       'EXISTS (SELECT 1 FROM erp_finance_voucherlineaux x WHERE x.line_id = l.id AND x.category_id = %s)')
        values.append(params['aux_category'])

    base = f"""
        SELECT v.id AS voucher_id, v.voucher_date, v.voucher_no, v.voucher_word_id AS word_id,
               v.status, b.name AS voucher_word, v.attachment_count,
               COALESCE(preparer.name, '') AS creator, COALESCE(reviewer.name, '') AS auditor,
               COALESCE(poster.name, '') AS poster, l.id AS line_id, l.line_no, l.summary,
               l.account_id, a.code AS account_code, a.name AS account_name, l.currency,
               l.exchange_rate, l.original_amount, l.debit, l.credit, l.quantity, l.unit, l.aux_key, l.unit_price
               {aux_select}
        FROM erp_finance_voucherline l
        JOIN erp_finance_voucher v ON v.id = l.voucher_id
        JOIN erp_finance_voucherword b ON b.id = v.voucher_word_id
        JOIN erp_finance_account a ON a.id = l.account_id
        LEFT JOIN system_users preparer ON preparer.id = v.creator_id
        LEFT JOIN system_users reviewer ON reviewer.id = v.auditor_id
        LEFT JOIN system_users poster ON poster.id = v.poster_id
        {aux_join}
        WHERE {' AND '.join(filters)}
    """
    if details:
        group = 'account_id, currency, unit' + (', aux_id' if aux_details else '')
        if params.get('split_aux') or quantity and params.get('expand_aux'):
            group += ', aux_key'
        quantity_window = f"""
            , CASE WHEN debit <> 0 THEN quantity ELSE 0 END AS in_qty
            , CASE WHEN credit <> 0 THEN quantity ELSE 0 END AS out_qty
            , SUM(CASE WHEN debit <> 0 THEN quantity ELSE -quantity END) OVER (
                PARTITION BY {group} ORDER BY {ORDER} ROWS UNBOUNDED PRECEDING
              ) AS running_qty
        """ if quantity else ''
        return f"""
            SELECT * FROM (
                SELECT ledger.*, SUM(debit - credit) OVER (
                    PARTITION BY {group} ORDER BY {ORDER} ROWS UNBOUNDED PRECEDING
                ) AS balance {quantity_window}
                FROM ({base}) ledger
            ) rolling WHERE voucher_date >= %s
            ORDER BY {ORDER}{', aux_id' if aux_details else ''}
        """, [*values, params.get('start', period.starts)]
    if report == 'voucher-summary':
        return f"""
            WITH detail AS ({base}), per_voucher AS (
                SELECT account_code, account_name, currency, voucher_id, MAX(attachment_count) AS attachments,
                       SUM(debit) AS debit, SUM(credit) AS credit, COUNT(*) AS lines
                FROM detail GROUP BY account_code, account_name, currency, voucher_id
            )
            SELECT account_code, account_name, currency, SUM(debit) AS debit, SUM(credit) AS credit,
                   COUNT(*) AS voucher_count, SUM(attachments) AS attachment_count, SUM(lines) AS line_count
            FROM per_voucher GROUP BY account_code, account_name, currency ORDER BY account_code, currency
        """, values
    return f'SELECT * FROM ({base}) ledger ORDER BY {ORDER}', values


def balance_rows(book_id, params, period, report):
    per_item = report == 'aux-balances' and not params.get('split_aux')
    quantity = report == 'quantity-ledger'
    expand = params.get('split_aux') or params.get('expand_aux') and report != 'aux-balances'
    filters = ['b.book_id = %s', 'p.year * 100 + p.month <= %s']
    number = period.year * 100 + period.month
    values = [book_id, number]
    for key, expression in (('account', 'b.account_id'), ('currency', 'b.currency'), ('aux_key', 'b.aux_key')):
        if key in params:
            filters.append(expression + ' = %s')
            values.append(params[key])
    if 'account_ids' in params:
        filters.append('b.account_id = ANY(%s)')
        values.append(params['account_ids'])
    tree_join, tree_values, grouped_id = '', [], 'b.account_id'
    if 'account_groups' in params:
        groups = params['account_groups']
        tree_join = 'JOIN unnest(%s::bigint[], %s::bigint[]) AS tree(detail_id, group_id) ON tree.detail_id = b.account_id'
        tree_values = [list(groups), list(groups.values())]
        grouped_id = 'tree.group_id'
    aux_select, aux_group, aux_join = '', '', ''
    item_filters = ["i.id = ANY(string_to_array(b.aux_key, '|')::bigint[])"]
    for key, expression in (('aux_item', 'i.id'), ('aux_category', 'i.category_id')):
        if key in params:
            item_filters.append(expression + ' = %s')
            values.append(params[key])
    if per_item:
        aux_join = "JOIN erp_finance_auxitem i ON " + item_filters[0]
        filters.extend(item_filters[1:])
        aux_select = ', i.id AS aux_id, i.code AS aux_code, i.name AS aux_name'
        aux_group = ', i.id'
    elif len(item_filters) > 1:
        filters.append('EXISTS (SELECT 1 FROM erp_finance_auxitem i WHERE ' + ' AND '.join(item_filters) + ')')
    quantity_select = ''
    quantity_params = []
    if quantity:
        filters.append('a.is_quantity = TRUE')
        quantity_select = """
            , a.unit, %s AS accounting_period, SUM(CASE WHEN p.year * 100 + p.month < %s THEN b.debit_quantity - b.credit_quantity ELSE 0 END) AS opening_qty
            , SUM(CASE WHEN p.id = %s THEN b.debit_quantity ELSE 0 END) AS in_qty
            , SUM(CASE WHEN p.id = %s THEN b.credit_quantity ELSE 0 END) AS out_qty
            , SUM(CASE WHEN p.year = %s THEN b.debit_quantity ELSE 0 END) AS ytd_in_qty
            , SUM(CASE WHEN p.year = %s THEN b.credit_quantity ELSE 0 END) AS ytd_out_qty
        """
        quantity_params = [f'{period.year}-{period.month:02d}', number, period.pk, period.pk, period.year, period.year]
    if expand:
        aux_select, aux_group = ', b.aux_key', ', b.aux_key'
    if quantity:
        aux_group += ', a.unit'
    return f"""
        SELECT a.id AS account_id, a.code AS account_code, a.name AS account_name, b.currency,
            EXISTS (SELECT 1 FROM erp_finance_account child WHERE child.parent_id = a.id) AS has_children,
            SUM(CASE WHEN p.year < %s THEN b.debit - b.credit ELSE 0 END) AS year_opening,
            SUM(CASE WHEN p.year * 100 + p.month < %s THEN b.debit - b.credit ELSE 0 END) AS opening,
            SUM(CASE WHEN p.id = %s THEN b.debit ELSE 0 END) AS debit,
            SUM(CASE WHEN p.id = %s THEN b.credit ELSE 0 END) AS credit,
            SUM(CASE WHEN p.year = %s THEN b.debit ELSE 0 END) AS ytd_debit,
            SUM(CASE WHEN p.year = %s THEN b.credit ELSE 0 END) AS ytd_credit,
            SUM(b.debit - b.credit) AS closing, SUM(b.debit_quantity - b.credit_quantity) AS closing_quantity
            {aux_select} {quantity_select}
        FROM erp_finance_accountperiodbalance b
        {tree_join}
        JOIN erp_finance_account a ON a.id = {grouped_id}
        JOIN erp_finance_accountingperiod p ON p.id = b.period_id
        {aux_join}
        WHERE {' AND '.join(filters)}
        GROUP BY a.id, b.currency{aux_group}
        ORDER BY a.code, b.currency{aux_group}
    """, [period.year, number, period.pk, period.pk, period.year, period.year, *quantity_params, *tree_values, *values]


def trial_rows(book_id, period):
    balance_sql, values = balance_rows(book_id, {}, period, 'account-balances')
    return f"""
        WITH accounts AS (
            SELECT account_code, account_name, SUM(opening) AS opening,
                   SUM(debit) AS debit, SUM(credit) AS credit, SUM(closing) AS closing
            FROM ({balance_sql}) balance
            GROUP BY account_code, account_name
        )
        SELECT account_code, COALESCE(account_name, '合计') AS account_name,
               COALESCE(SUM(GREATEST(opening, 0)), 0) AS opening_debit,
               COALESCE(SUM(GREATEST(-opening, 0)), 0) AS opening_credit,
               COALESCE(SUM(debit), 0) AS debit, COALESCE(SUM(credit), 0) AS credit,
               COALESCE(SUM(GREATEST(closing, 0)), 0) AS closing_debit,
               COALESCE(SUM(GREATEST(-closing, 0)), 0) AS closing_credit
        FROM accounts GROUP BY GROUPING SETS ((account_code, account_name), ())
        ORDER BY account_code NULLS LAST
    """, values


def enrich(rows, details):
    line_ids = {row['line_id'] for row in rows if row.get('line_id')}
    if not line_ids:
        return
    labels = defaultdict(list)
    for link in VoucherLineAux.objects.filter(line_id__in=line_ids).order_by('category_id').iterator():
        labels[link.line_id].append(f'{link.code} {link.name}')
    opposing = defaultdict(set)
    if details:
        voucher_ids = {row['voucher_id'] for row in rows if row.get('voucher_id')}
        for voucher_id, debit, credit, code, name in VoucherLine.objects.filter(voucher_id__in=voucher_ids).values_list(
            'voucher_id', 'debit', 'credit', 'account__code', 'account__name',
        ).iterator():
            opposing[voucher_id, debit - credit > 0].add(f'{code} {name}')
    for row in rows:
        if not row.get('line_id'):
            continue
        row['auxiliary'] = ' / '.join(labels[row['line_id']])
        if details:
            row['counterpart'] = ' / '.join(sorted(opposing[row['voucher_id'], not (row['debit'] - row['credit'] > 0)]))
            balance = Decimal(str(row['balance'])).quantize(Decimal('0.01'))
            row['direction'] = '借' if balance > 0 else '贷' if balance < 0 else '平'


def query(book_id, params, period, report):
    if report in ('cash-journal', 'bank-journal'):
        return journal_query(book_id, params, period, report)
    if report == 'trial-balance':
        return trial_rows(book_id, period)
    if report in BALANCE_REPORTS:
        return balance_rows(book_id, params, period, report)
    return line_rows(book_id, params, period, report)


CASH_VOUCHER_FIELDS = {'line_id', 'voucher_id', 'voucher_number', 'voucher_status', 'counterpart', 'auxiliary'}


def fetch(sql, values, report, limit, offset, *, show_voucher=True, split_aux=False):
    with connection.cursor() as cursor:
        cursor.execute(f'{sql} LIMIT %s OFFSET %s', [*values, limit, offset])
        names = [field[0] for field in cursor.description]
        rows = [dict(zip(names, row)) for row in cursor.fetchmany(limit)]
    if show_voucher:
        enrich(rows, report.endswith('details') or report in ('cash-journal', 'bank-journal'))
    else:
        for row in rows:
            for key in CASH_VOUCHER_FIELDS:
                row.pop(key, None)
    if show_voucher and (report in BALANCE_REPORTS or split_aux):
        add_auxiliary(rows)
    if report in ('quantity-details', 'quantity-ledger'):
        add_quantity_prices(rows, report)
    return rows


def add_auxiliary(rows):
    ids = {int(part) for row in rows for part in (row.get('aux_key') or '').split('|') if part}
    if not ids:
        return
    items = AuxItem.objects.in_bulk(ids)
    for row in rows:
        parts = [items[int(part)] for part in (row.get('aux_key') or '').split('|') if part and int(part) in items]
        if 'auxiliary' not in row:
            row['auxiliary'] = ' / '.join(f'{item.code} {item.name}' for item in parts)
        for item in parts:
            row[f'aux_{item.category_id}'] = f'{item.code} {item.name}'


def add_quantity_prices(rows, report):
    pairs = [('in_price', 'debit', 'in_qty'), ('out_price', 'credit', 'out_qty')]
    if report == 'quantity-details':
        pairs.append(('running_price', 'balance', 'running_qty'))
    else:
        pairs += [('opening_price', 'opening', 'opening_qty'), ('closing_price', 'closing', 'closing_quantity'),
                  ('ytd_in_price', 'ytd_debit', 'ytd_in_qty'), ('ytd_out_price', 'ytd_credit', 'ytd_out_qty')]
    for row in rows:
        for price, amount, qty in pairs:
            quantity = Decimal(str(row[qty]))
            if report == 'quantity-details' and price in ('in_price', 'out_price') and quantity and row['unit_price'] is not None:
                row[price] = row['unit_price']
            else:
                row[price] = (Decimal(str(row[amount])) / quantity).quantize(Decimal('0.000001')) if quantity else None


def is_money(key):
    return key in MONEY_FIELDS or key.startswith('axis_')


def format_row(row):
    return {
        key: format(Decimal(str(value)).quantize(Decimal('0.01')) or 0, '.2f')
        if value is not None and is_money(key) else value
        for key, value in row.items()
    }
