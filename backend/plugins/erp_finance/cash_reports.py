from datetime import date

from django.db.models import F, Q, Sum

from . import cashbook
from .posting import ZERO


CASH_REPORTS = {
    'cash-journal': '现金日记账', 'bank-journal': '银行存款日记账', 'cash-reconcile': '日记账与总账对账',
}

CASH_LABELS = {
    'cash_name': '资金账户', 'entry_date': '记账日期', 'row_type': '行类型',
    'daily_no': '当日序号', 'voucher_number': '凭证字号', 'voucher_status': '过账状态',
    'document_no': '单据编号', 'origin': '数据来源',
    'missing_journal': '总账未引入笔数', 'missing_ledger': '日记账未过账笔数',
}

JOURNAL_FIELDS = (
    'cash_name entry_date row_type daily_no voucher_number voucher_status counterpart debit credit balance '
    'creator origin document_no summary auxiliary'
).split()
RECONCILE_FIELDS = (
    'cash_name row_type opening debit credit closing missing_journal missing_ledger'
).split()


def journal_query(book_id, params, period, report):
    start, end = params.get('start', period.starts), params.get('end', period.ends)
    filters = ['ca.book_id = %s', 'a.is_bank = TRUE' if report == 'bank-journal' else 'a.is_cash = TRUE']
    head_values, aux_values = [book_id], []
    if cash_id := params.get('cash_account'):
        filters.append('ca.id = %s')
        head_values.append(cash_id)
    if (cash_scope := params.get('cash_scope')) is not None:
        filters.append('ca.id = ANY(%s)')
        head_values.append(list(cash_scope))
    restrictions = ''
    if aux_item := params.get('aux_item'):
        restrictions = """
            AND (s.bank_item_id = %s OR EXISTS (
                SELECT 1 FROM erp_finance_voucherlineaux x WHERE x.line_id = j.voucher_line_id AND x.item_id = %s
            ))
        """
        aux_values = [aux_item, aux_item]
    year_start = date(period.year, 1, 1)
    return f"""
        WITH selected AS (
            SELECT ca.id, ca.name, ca.bank_item_id
            FROM erp_finance_cashbankaccount ca JOIN erp_finance_account a ON a.id = ca.account_id
            WHERE {' AND '.join(filters)}
        ), records AS (
            SELECT s.id AS cash_id, s.name AS cash_name, j.id, j.entry_date,
                j.debit, j.credit, j.document_no, j.summary, CASE WHEN j.origin='ledger' THEN '总账引入' ELSE '手工登账' END AS origin,
                l.id AS line_id, v.id AS voucher_id, CASE v.status WHEN 'posted' THEN '已过账' WHEN 'audited' THEN '已审核' ELSE '未过账' END AS voucher_status,
                CASE WHEN v.voucher_no IS NOT NULL THEN w.name || ' ' || v.voucher_no ELSE '' END AS voucher_number,
                COALESCE(actor.name, '') AS creator,
                ROW_NUMBER() OVER (PARTITION BY s.id, j.entry_date ORDER BY j.id) AS daily_no,
                SUM(j.debit - j.credit) OVER (
                    PARTITION BY s.id ORDER BY j.entry_date, j.id ROWS UNBOUNDED PRECEDING
                ) AS balance
            FROM selected s JOIN erp_finance_cashbankjournal j ON j.cash_account_id = s.id
            LEFT JOIN erp_finance_voucherline l ON l.id = j.voucher_line_id
            LEFT JOIN erp_finance_voucher v ON v.id = l.voucher_id
            LEFT JOIN erp_finance_voucherword w ON w.id = v.voucher_word_id
            LEFT JOIN system_users actor ON actor.id = j.creator_id
            WHERE j.entry_date <= %s {restrictions}
        ), totals AS (
            SELECT s.id AS cash_id, s.name AS cash_name,
                COALESCE(SUM(CASE WHEN r.entry_date < %s THEN r.debit - r.credit ELSE 0 END), 0) AS opening,
                COALESCE(SUM(CASE WHEN r.entry_date >= %s THEN r.debit ELSE 0 END), 0) AS period_debit,
                COALESCE(SUM(CASE WHEN r.entry_date >= %s THEN r.credit ELSE 0 END), 0) AS period_credit,
                COALESCE(SUM(CASE WHEN r.entry_date >= %s THEN r.debit ELSE 0 END), 0) AS year_debit,
                COALESCE(SUM(CASE WHEN r.entry_date >= %s THEN r.credit ELSE 0 END), 0) AS year_credit,
                COALESCE(SUM(r.debit - r.credit), 0) AS closing
            FROM selected s LEFT JOIN records r ON r.cash_id = s.id
            GROUP BY s.id, s.name
        ), shown AS (
            SELECT cash_id, cash_name, entry_date, 1 AS ordering, id, '流水' AS row_type,
                daily_no, debit, credit, balance, origin, document_no, summary, creator, line_id,
                voucher_id, voucher_status, voucher_number
            FROM records WHERE entry_date >= %s
            UNION ALL
            SELECT cash_id,cash_name,entry_date,2,0,'当日合计',NULL,SUM(debit),SUM(credit),
                NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL
            FROM records WHERE entry_date >= %s GROUP BY cash_id,cash_name,entry_date
            UNION ALL
            SELECT cash_id,cash_name,date(%s),0,0,'期初余额',NULL,NULL,NULL,opening,
                NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL FROM totals
            UNION ALL
            SELECT cash_id,cash_name,date(%s),3,0,'本期合计',NULL,period_debit,period_credit,closing,
                NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL FROM totals
            UNION ALL
            SELECT cash_id,cash_name,date(%s),4,0,'本年累计',NULL,year_debit,year_credit,closing,
                NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL FROM totals
        )
        SELECT * FROM shown ORDER BY cash_id, entry_date, ordering, id
    """, [
        *head_values,
        end, *aux_values,
        start, start, start, year_start, year_start,
        start, start, start, end, end,
    ]


def amounts(query, field, start, end):
    previous = Q(**{field + '__lt': start})
    current = Q(**{field + '__gte': start, field + '__lte': end})
    result = query.aggregate(
        opening=Sum(F('debit') - F('credit'), filter=previous),
        debit=Sum('debit', filter=current), credit=Sum('credit', filter=current),
    )
    opening, debit, credit = (result[field] or ZERO for field in ('opening', 'debit', 'credit'))
    return {'opening': opening, 'debit': debit, 'credit': credit, 'closing': opening + debit - credit}


def reconcile(book, params, period):
    rows = []
    selected = cashbook.accounts(book)
    if (cash_scope := params.get('cash_scope')) is not None:
        selected = selected.filter(pk__in=cash_scope)
    if cash_id := params.get('cash_account'):
        selected = selected.filter(pk=cash_id)
    start, end = params.get('start', period.starts), params.get('end', period.ends)
    for cash in selected:
        journals = cashbook.cash_journals(cash, params.get('aux_item'))
        ledger = cashbook.assigned_ledger(cash, params.get('aux_item'))
        journal_amt = amounts(journals, 'entry_date', start, end)
        ledger_amt = amounts(ledger, 'voucher__voucher_date', start, end)
        rows.extend([
            {'cash_name': cash.name, 'row_type': '日记账', **journal_amt},
            {'cash_name': cash.name, 'row_type': '总账', **ledger_amt},
            {'cash_name': cash.name, 'row_type': '差额',
             **{key: journal_amt[key] - ledger_amt[key] for key in journal_amt},
             'missing_journal': ledger.filter(voucher__voucher_date__lte=end, cash_journal__isnull=True).count(),
             'missing_ledger': journals.filter(entry_date__lte=end).exclude(voucher_line__voucher__status='posted').count()},
        ])
    return rows
