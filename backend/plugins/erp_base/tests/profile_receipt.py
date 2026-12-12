"""Opt-in benchmark. Run with Django's test runner in an isolated test database."""
import os
from collections import Counter
from math import ceil
from statistics import median
from time import perf_counter
from unittest import skipUnless

from django.db import connection, transaction
from django.test import TestCase

from plugins.erp_base import source_services as services
from plugins.erp_base.document_services import save_document
from plugins.erp_base.source_phase3_operations import model
from system.models import Users


@skipUnless(os.getenv("ERP_PROFILE_RECEIPT") == "1", "仅在隔离性能演练启用")
class ReceiptProfile(TestCase):
    def test_document_queries(self):
        actor = Users.objects.create_superuser(username='receipt-profile', password=None)
        head, line = model('StuffIn'), model('StuffInDetail')
        samples = int(os.getenv('ERP_PROFILE_REPEATS', '5'))
        for n in map(int, os.getenv('ERP_PROFILE_SIZES', '1,30,300').split(',')):
            results = {}
            for _ in range(samples):
                with transaction.atomic():
                    def measure(label, operation):
                        queries = Counter()

                        def count(execute, sql, params, many, context):
                            if not sql.startswith(('SAVEPOINT ', 'RELEASE ', 'ROLLBACK ')):
                                queries[sql] += 1
                            return execute(sql, params, many, context)

                        start = perf_counter()
                        with connection.execute_wrapper(count):
                            operation()
                        elapsed = (perf_counter() - start) * 1000
                        lookups = sum(c for sql, c in queries.items() if
                                      ('UPPER(RTRIM("src_dye_stuffindetail"."old_stuff_id"))' in sql
                                       or ('UPPER(RTRIM("src_dye_stuffin"."old_sheet_series"))' in sql
                                           and '"old_sheet_kind" =' in sql)))
                        results.setdefault(label, []).append(
                            (sum(queries.values()), lookups, sum(queries.values()) - len(queries), elapsed))

                    model('p_Stuff').objects.bulk_create([
                        model('p_Stuff')(old_stuff_id=f'S{i}', old_price=1) for i in range(n)])
                    doc = services.write(head, {'_entry': 'StuffIn', 'old_sheet_kind': 13,
                                                'old_ware_house_id': '13'}, actor=actor)
                    initial = [{'instance': None, 'data': {'old_detail_no': f'IN-{i}', 'old_stuff_id': f'S{i}',
                                'old_qty': 2, 'old_amount': 6, 'old_price': 3}} for i in range(n)]

                    def save(rows, removed=()):
                        save_document(doc, actor, {}, {line: {'upsert': rows, 'delete': removed}})

                    measure('save', lambda: save(initial))
                    lines = list(line.objects.filter(source_parent_1=doc))
                    self.assertEqual(len(lines), n)
                    measure('edit', lambda: save([{'instance': row, 'data': {'old_price': 4, 'old_amount': 8}}
                                                 for row in lines]))
                    outbound = services.write(model('StuffOut'), {'_entry': 'StuffOut', 'old_sheet_kind': 22,
                                                                  'old_ware_house_id': '13'}, actor=actor)
                    measure('out', lambda: save_document(outbound, actor, {}, {
                        model('StuffOutDetail'): {'upsert': [
                            {'instance': None, 'data': {**row['data'], 'old_detail_no': f'OUT-{i}'}}
                            for i, row in enumerate(initial)], 'delete': []}}))
                    measure('delete', lambda: save([], [row.pk for row in lines]))
                    transaction.set_rollback(True)
                print('completed', n, _ + 1, flush=True)
            for name, values in results.items():
                times = sorted(row[-1] for row in values)
                print('PROFILE', n, name, *[median(col) for col in list(zip(*values))[:3]],
                      round(median(times), 1), round(times[ceil(.95 * len(times)) - 1], 1), flush=True)
