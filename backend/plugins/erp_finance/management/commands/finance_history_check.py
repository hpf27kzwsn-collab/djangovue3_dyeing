"""Read-only, set-based comparisons for the original pre-cutover dyeing dataset."""
import json
from collections import Counter
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from ... import generation
from ...automatic_facts import cost_weight
from ...book_scope import active_code
from ...models import AccountBook, Voucher
from ...source_adapters import pending_rows, source_rows


class Command(BaseCommand):
    help = '在隔离的历史账套副本上回归领料、暂估和交付，输出汇总，不生成凭证。'

    def add_arguments(self, parser):
        parser.add_argument('--database-name', required=True)
        parser.add_argument('--book', required=True)
        parser.add_argument('--replay', action='store_true', help='逐条复验已过账领料快照')

    @transaction.atomic
    def handle(self, *args, **options):
        name = connection.settings_dict['NAME']
        if connection.vendor != 'postgresql' or name != options['database_name'] or not name.startswith('test_'):
            raise CommandError('请指定隔离 PostgreSQL 测试库。')
        if options['book'] != active_code():
            raise CommandError('业务账套与 ERP_FINANCE_BOOK 不一致。')
        with connection.cursor() as cur:
            cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            book = AccountBook.objects.get(code=options['book'])
            results = {}
            for code in ('fabric-in', 'fabric-cost', 'stuff-in', 'stuff-cost', 'delivery'):
                results[code] = dict(eligible=source_rows(code, None).count(),
                                     pending=pending_rows(book, code, None).count())

            def report(key, sql):
                cur.execute(sql, [book.pk])
                results[key] = dict(zip([column.name for column in cur.description], cur.fetchone()))

            cur.execute("""
                SELECT h.old_sheet_kind kind,count(distinct h.id) heads,count(*) details,
                       count(distinct s.id) movements,sum(d.old_qty) qty,sum(d.old_amount) amount,
                       count(*) filter (where nullif(trim(h.old_supplier_id),'') is null) missing_supplier,
                       count(*) filter (where nullif(trim(d.old_pur_detail_no),'') is not null) purchase_reference,
                       count(*) filter (where d.old_qty<=0 or d.old_amount<=0) nonpositive,
                       count(*) filter (where s.id is null or s.old_in_qty is distinct from d.old_qty
                          or s.old_in_money is distinct from d.old_amount
                          or s.old_supplier_id is distinct from h.old_supplier_id
                          or s.old_ware_house_id is distinct from h.old_ware_house_id) mismatches
                  FROM src_dye_stuffin h JOIN src_dye_stuffindetail d ON d.source_parent_1_id=h.id
                  LEFT JOIN src_dye_stuffstockbook s ON s.old_sheet_series=h.old_sheet_series
                    AND s.old_detail_no=d.old_detail_no AND s.old_stuff_id=d.old_stuff_id
                    AND s.old_book_kind=h.old_sheet_kind
                 WHERE h.old_sheet_kind IN (11,13) GROUP BY 1 ORDER BY 1
            """)
            results['receipts'] = [dict(zip([col.name for col in cur.description], row))
                                   for row in cur.fetchall()]
            report('issues', """
                WITH posted AS (
                  SELECT g.source_line_pk detail_id, (g.source_values->'issue_stock'->>'stock_id')::bigint stock_id,
                         g.allocated_quantity qty, g.allocated_amount cost
                  FROM erp_finance_vouchergenerationlog g JOIN erp_finance_voucher v ON g.voucher_id=v.id
                  JOIN erp_finance_voucherrule r ON r.id=g.rule_id
                  WHERE v.book_id=%s AND g.is_active AND v.status='posted' AND v.voided_at IS NULL
                    AND r.code='stuff-cost'
                )
                SELECT count(*) joined, count(distinct s.id) movements, count(distinct d.id) details,
                  count(*) filter (where s.id is null or d.id is null or s.old_out_qty is distinct from d.old_qty
                    or s.old_out_money is distinct from d.old_amount) source_changes,
                  count(p.stock_id) posted, sum(p.qty) quantity, sum(p.cost) amount,
                  count(*) filter (where p.stock_id is null) pending,
                  count(*) filter (where p.stock_id is null and d.old_price=0) zero_price,
                  count(*) filter (where p.stock_id is null and d.old_price<>0 and d.old_amount=0) priced_zero,
                  count(*) filter (where p.stock_id is null and d.old_price<>0 and d.old_amount=0
                                   and round(d.old_price*d.old_qty,2)=0) rounded_zero,
                  count(*) filter (where p.stock_id is null and d.old_stuff_id='A220') a220,
                  sum(d.old_qty) filter (where p.stock_id is null and d.old_stuff_id='A220') a220_qty,
                  sum(d.old_amount) filter (where p.stock_id is null and d.old_stuff_id='A220') a220_cost
                FROM (SELECT * FROM src_dye_stuffstockbook WHERE old_book_kind=21) s
                FULL JOIN (SELECT d.* FROM src_dye_stuffoutdetail d JOIN src_dye_stuffout h
                  ON d.source_parent_1_id=h.id WHERE h.old_sheet_kind=21) d
                  USING (old_sheet_series,old_detail_no,old_stuff_id)
                LEFT JOIN posted p ON p.stock_id=s.id AND p.detail_id=d.id
            """)
            report('ledger', """
                WITH v AS (SELECT id FROM erp_finance_voucher
                           WHERE book_id=%s AND status='posted' AND voided_at IS NULL),
                logs AS (
                  SELECT voucher_id,coalesce(material_id,0) material_key,sum(allocated_quantity) qty,sum(allocated_amount) amt
                  FROM erp_finance_vouchergenerationlog g JOIN v ON v.id=g.voucher_id
                  JOIN erp_finance_voucherrule r ON r.id=g.rule_id
                  WHERE r.code='stuff-cost' AND g.is_active GROUP BY 1,2
                ), lines AS (
                  SELECT voucher_id,coalesce(x.item_id,0) material_key,sum(l.quantity) actual_qty,sum(l.credit) actual_amt
                  FROM erp_finance_voucherline l JOIN v ON v.id=l.voucher_id
                  JOIN erp_finance_account a ON a.id=l.account_id
                  LEFT JOIN erp_finance_voucherlineaux x ON x.line_id=l.id AND x.category_id IN
                    (SELECT id FROM erp_finance_auxcategory WHERE code='material')
                  WHERE a.code='140302' GROUP BY 1,2
                )
                SELECT count(*) groups, count(*) filter (where qty is distinct from actual_qty
                  or amt is distinct from actual_amt) mismatches FROM logs FULL JOIN lines USING(voucher_id,material_key)
            """)
            report('estimates', """
                WITH v AS (SELECT id FROM erp_finance_voucher
                           WHERE book_id=%s AND status='posted' AND voided_at IS NULL),
                logs AS (
                  SELECT g.voucher_id,g.partner_item_id,g.partner,h.old_supplier_id,g.allocated_amount
                  FROM erp_finance_vouchergenerationlog g JOIN v ON v.id=g.voucher_id
                  JOIN erp_finance_voucherrule r ON r.id=g.rule_id
                  LEFT JOIN src_dye_grayin h ON h.id=g.source_pk
                  WHERE r.code='fabric-in' AND g.is_active
                ), lines AS (
                  SELECT l.voucher_id,x.item_id,x.code,c.code category,l.credit
                  FROM erp_finance_voucherline l JOIN v ON v.id=l.voucher_id
                  JOIN erp_finance_account a ON a.id=l.account_id
                  LEFT JOIN erp_finance_voucherlineaux x ON x.line_id=l.id
                  LEFT JOIN erp_finance_auxcategory c ON c.id=x.category_id WHERE a.code='220202'
                )
                SELECT count(*) entries,count(distinct code) suppliers,sum(credit) credit,
                  count(*) filter (where category is distinct from 'supplier' or item_id is null or
                    item_id is distinct from partner_item_id or code is distinct from partner
                    or code is distinct from old_supplier_id or allocated_amount is distinct from credit) mismatches
                FROM logs FULL JOIN lines USING(voucher_id)
            """)
            errors = Counter()
            for voucher in Voucher.objects.filter(book=book, status='posted',
                    generation_rows__is_active=True, generation_rows__rule__code='fabric-in').distinct():
                try:
                    generation.validate_generated(voucher)
                except ValidationError as exc:
                    errors.update(exc.messages)
            results['estimate_errors'] = errors
            results['weights'] = self.weights()
            if options['replay']:
                logs = generation.VoucherGenerationLog.objects.filter(generation.legacy_issue_filter(),
                    voucher__book=book, voucher__status='posted', is_active=True)
                mismatches = Counter()
                count = 0
                for count, (row, error) in enumerate(generation.replay_issues(logs), 1):
                    if error:
                        mismatches[error] += 1
                results['replay'] = dict(rows=count, errors=mismatches)
        self.stdout.write(json.dumps(results, default=str, indent=2, ensure_ascii=False))
        issues = results['issues']
        if (errors or results['estimates']['mismatches'] or results['ledger']['mismatches']
                or any(x['mismatches'] or x['details'] != x['movements'] for x in results['receipts'])
                or issues['source_changes'] or issues['joined'] != issues['movements']
                or issues['joined'] != issues['details'] or issues['pending'] != results['stuff-cost']['pending']
                or issues['joined'] != results['stuff-cost']['eligible']
                or results['weights']['details'] != results['delivery']['eligible']
                or results['weights']['errors'] or (options['replay'] and (mismatches or count != issues['posted']))):
            raise CommandError('存在历史来源或账簿差异，请核对输出。')

    def weights(self):
        summary = Counter(errors=0)
        total = Decimal(0)
        with connection.chunked_cursor() as cur:
            cur.execute("""
                SELECT d.old_yarn_category,d.old_net_kg,d.old_weight_qty,d.old_length_qty,d.old_rolls,
                       s.old_out_weight_qty,s.old_out_net_kg,s.id,count(s.id) over (partition by d.id)
                FROM src_dye_prodoutdetail d JOIN src_dye_prodout h ON h.id=d.source_parent_1_id
                LEFT JOIN src_dye_prodstockbook s ON s.old_sheet_series=d.old_sheet_series AND
                  s.old_detail_no=d.old_detail_no AND s.old_prod_id=d.old_prod_id AND s.old_book_kind=22
                WHERE h.old_sheet_kind=22
            """)
            while rows := cur.fetchmany(4096):
                for owner, net, gross, length, rolls, stock_gross, stock_net, pk, matches in rows:
                    summary['details'] += 1
                    summary[owner or 'unknown'] += 1
                    if not pk or matches != 1:
                        summary['errors'] += 1
                        summary['missing_or_duplicate'] += 1
                        continue
                    if not any(x and x > 0 for x in (gross, length, rolls)):
                        summary['net_only'] += 1
                    if not stock_gross or stock_gross <= 0:
                        summary['missing_gross'] += 1
                    try:
                        total += cost_weight(net, stock_gross, stock_net)
                    except ValidationError:
                        summary['errors'] += 1
                        if net is not None and net == stock_net and stock_gross and 0 < stock_gross < net:
                            summary['net_above_gross'] += 1
                            summary[f'{owner}_net_above_gross'] += 1
        return dict(summary, weight=total)
