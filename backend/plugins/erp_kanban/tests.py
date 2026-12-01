from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from .rounds import Work, build_rounds


class DyeRoundTests(SimpleTestCase):
    def setUp(self):
        self.start = datetime(2026, 11, 28, 8, tzinfo=ZoneInfo('Asia/Shanghai'))

    def work(self, number, state, machine='A01', weight=None):
        return Work(number, str(number), 'CARD', 2, machine, state,
                    self.start + timedelta(hours=number), weight)

    def test_reentry_releases_then_moves_the_same_round(self):
        entry = self.work(1, '1')
        release = self.work(2, '5')
        reentry = self.work(3, '6', 'A02')
        exit_event = self.work(4, '3', 'A02', Decimal('61.125'))
        paused, _ = build_rounds([entry, release])
        self.assertIsNone(paused[0].occupied)
        moved, _ = build_rounds([entry, release, reentry])
        self.assertEqual(moved[0].occupied, 'A02')
        closed, pending = build_rounds([entry, release, reentry, exit_event, exit_event])
        self.assertFalse(pending)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0].entered, entry)
        self.assertEqual(closed[0].completed, exit_event)

    def test_blank_state_cannot_override_a_normal_round(self):
        first = self.work(1, '')
        entry = self.work(2, '1')
        rounds, pending = build_rounds([first, entry])
        self.assertFalse(pending)
        self.assertEqual(rounds[0].occupied, 'A01')

    def test_unconfirmed_exit_keeps_round_for_review(self):
        entry = self.work(1, '1')
        unknown = self.work(2, '7')
        rounds, pending = build_rounds([entry, unknown])
        self.assertIsNone(rounds[0].completed)
        self.assertEqual(pending['A01'], [unknown])
