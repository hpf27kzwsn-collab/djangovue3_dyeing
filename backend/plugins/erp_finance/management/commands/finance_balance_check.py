"""Independent PostgreSQL tie-out. No ORM saves, no repair of past entries."""
import hashlib
import json
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction


class Command(BaseCommand):
    help = '逐账套比较凭证、辅助核算和科目期间余额，输出可比指纹。'

    def add_arguments(self, parser):
        parser.add_argument('--database-name', required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        if connection.vendor != 'postgresql' or options['database_name'] != connection.settings_dict['NAME']:
            raise CommandError('请核对 PostgreSQL 数据库名称。')
        result = {}
        with connection.cursor() as c:
            c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            c.execute('SELECT id,code FROM erp_finance_accountbook ORDER BY id')
            for book, code in c.fetchall():
                def query(sql):
                    c.execute(sql, [book])
                    return c.fetchall()

                totals = query("""
                    SELECT status, count(*), sum(is_history_reference::int),sum(is_opening::int)
                    FROM erp_finance_voucher WHERE book_id=%s AND voided_at IS NULL GROUP BY status ORDER BY status
                """)
                periods = query("""
                    SELECT p.year,p.month,count(distinct v.id),count(*),sum(l.debit),sum(l.credit)
                    FROM erp_finance_voucher v JOIN erp_finance_voucherline l ON v.id=l.voucher_id
                    JOIN erp_finance_accountingperiod p ON p.id=v.period_id
                    WHERE v.book_id=%s AND v.status='posted' AND v.voided_at IS NULL AND NOT v.is_history_reference
                    GROUP BY p.year,p.month ORDER BY p.year,p.month
                """)
                group_sql = """
                    WITH expected AS (
                      SELECT v.book_id,v.period_id,l.account_id,l.currency,l.aux_key,
                          sum(l.debit) dr,sum(l.credit) cr,
                          sum(CASE WHEN l.debit <> 0 THEN l.quantity ELSE 0 END) dq,
                          sum(CASE WHEN l.debit = 0 THEN l.quantity ELSE 0 END) cq
                      FROM erp_finance_voucher v JOIN erp_finance_voucherline l ON l.voucher_id=v.id
                      WHERE v.status='posted' AND v.voided_at IS NULL AND NOT v.is_history_reference
                      GROUP BY 1,2,3,4,5)
                    SELECT period_id,account_id,currency,aux_key,
                           coalesce(dr,0),coalesce(cr,0),coalesce(dq,0),coalesce(cq,0),
                           coalesce(debit,0),coalesce(credit,0),coalesce(debit_quantity,0),coalesce(credit_quantity,0)
                    FROM expected FULL JOIN erp_finance_accountperiodbalance b
                    USING(book_id,period_id,account_id,currency,aux_key)
                    WHERE book_id=%s ORDER BY 1,2,3,4
                """
                # A book may have hundreds of thousands of material / job combinations.
                # Preserve the JSON array digest while holding only a single batch.
                balance_keys = mismatch_count = 0
                examples = []
                balance_hash = hashlib.sha256(b'[')
                with connection.chunked_cursor() as rows:
                    rows.execute(group_sql, [book])
                    while batch := rows.fetchmany(4096):
                        if balance_keys:
                            balance_hash.update(b', ')
                        balance_hash.update(json.dumps(batch, default=str)[1:-1].encode())
                        balance_keys += len(batch)
                        for row in batch:
                            if row[4:8] != row[8:]:
                                mismatch_count += 1
                                if len(examples) < 10:
                                    examples.append(row)
                balance_hash.update(b']')
                bad_aux = query("""
                    SELECT count(*) FROM erp_finance_voucherline l JOIN erp_finance_voucher v ON v.id=l.voucher_id
                    LEFT JOIN (SELECT line_id,string_agg(item_id::text,'|' ORDER BY category_id) AS ids
                               FROM erp_finance_voucherlineaux GROUP BY line_id) a ON a.line_id=l.id
                    WHERE v.book_id=%s AND l.aux_key IS DISTINCT FROM coalesce(ids,'')
                """)[0][0]
                fingerprints = {}
                for key, sql in {
                    'voucher': 'SELECT v.* FROM erp_finance_voucher v WHERE v.book_id=%s ORDER BY v.id',
                    'line': 'SELECT l.* FROM erp_finance_voucherline l JOIN erp_finance_voucher v ON v.id=l.voucher_id WHERE v.book_id=%s ORDER BY l.id',
                    'aux': 'SELECT a.* FROM erp_finance_voucherlineaux a JOIN erp_finance_voucherline l ON l.id=a.line_id JOIN erp_finance_voucher v ON v.id=l.voucher_id WHERE v.book_id=%s ORDER BY a.id',
                    'logs': 'SELECT g.id,g.voucher_id,g.rule_id,g.source_pk,g.source_line_pk,g.idempotency_key,g.is_active,g.allocated_amount,g.allocated_quantity,g.partner FROM erp_finance_vouchergenerationlog g JOIN erp_finance_voucher v ON v.id=g.voucher_id WHERE v.book_id=%s ORDER BY g.id',
                }.items():
                    # Exclude the new nullable FK when comparing with the pre-migration schema.
                    if key == 'voucher':
                        sql = sql.replace('v.*', "to_jsonb(v)-'valuation_run_id'")
                    digest = hashlib.sha256()
                    with connection.connection.cursor() as raw:
                        with raw.copy('COPY (' + sql + ') TO STDOUT', [book]) as source:
                            for chunk in source:
                                digest.update(chunk)
                    fingerprints[key] = digest.hexdigest()
                fingerprints['balances'] = balance_hash.hexdigest()
                result[code] = dict(vouchers=totals, periods=periods, balance_keys=balance_keys,
                                    mismatch_count=mismatch_count, examples=examples,
                                    aux_mismatches=bad_aux, fingerprints=fingerprints)
        self.stdout.write(json.dumps(result, ensure_ascii=False, default=str, indent=2))
        if any(v['mismatch_count'] or v['aux_mismatches'] or any(r[4] != r[5] for r in v['periods'])
               for v in result.values()):
            raise CommandError('存在未解释账务差异。')
