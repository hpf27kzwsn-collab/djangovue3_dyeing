"""在隔离 Django 测试库对比旧状态请求、按需检查和现行材料月末试算。"""
from statistics import median
from time import perf_counter
import tracemalloc

from django.db import connection

from .test_generation import FinanceChainCase
from .test_valuation import ValuationFixtures


class PeriodProfile(ValuationFixtures, FinanceChainCase):
    def test_month_end_requests(self):
        self.configure('monthly')
        self.receive()
        for i in range(30):
            self.issue(1, f'D-{i}')
        self.freeze()

        def status(**params):
            return self.call('period-end/status/', {'period': self.period.pk, **params}, method='get')

        for name, operation in (
            ('full-open', lambda: (status(options=1), status())),
            ('light-open', lambda: (status(options=1, light=1), status(light=1))),
            ('manual-check', lambda: status(check=1)),
            ('monthly-trial', lambda: self.cost('trial')),
        ):
            times, counts = [], []

            def count(execute, sql, params, many, context):
                if not sql.startswith(('SAVEPOINT ', 'RELEASE ', 'ROLLBACK ')):
                    counts[-1] += 1
                return execute(sql, params, many, context)

            for _ in range(5):
                counts.append(0)
                with connection.execute_wrapper(count):
                    start = perf_counter()
                    operation()
                    times.append((perf_counter() - start) * 1000)
            tracemalloc.start()
            try:
                operation()
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            print('PROFILE', name, median(counts), round(median(times), 1), round(max(times), 1),
                  round(peak / 1024), flush=True)
