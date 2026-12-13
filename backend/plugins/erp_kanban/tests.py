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

    def test_completion_uses_confirmed_machine_in_the_same_round(self):
        entry = self.work(1, '1')
        exit_event = self.work(2, '3', '', Decimal('60'))
        rounds, pending = build_rounds([entry, exit_event])
        self.assertFalse(pending)
        self.assertEqual(rounds[0].completed.machine, 'A01')
        self.assertEqual(rounds[0].completed.weight, Decimal('60'))
        self.assertEqual(exit_event.machine, '')

        entry = self.work(1, '1', '')
        exit_event = self.work(2, '3', 'A02')
        rounds, pending = build_rounds([entry, exit_event])
        self.assertFalse(pending)
        self.assertEqual(rounds[0].entered.machine, 'A02')
        self.assertEqual(rounds[0].entered.at, entry.at)

    def test_exit_with_different_machine_keeps_round_for_review(self):
        entry = self.work(1, '1')
        exit_event = self.work(2, '3', 'A02')
        rounds, pending = build_rounds([entry, exit_event])
        self.assertIsNone(rounds[0].completed)
        self.assertEqual(rounds[0].occupied, 'A01')
        self.assertEqual(pending['A02'], [exit_event])

    def test_quick_receipt_is_one_round_and_exit_releases_machine(self):
        from .rounds import work_events
        row=dict(id=5, old_start_time=self.start,old_end_time=self.start+timedelta(hours=4),
                 old_wprocess_no='5',old_job_sheet_no='CARD',old_process_no=2,old_machine_id='A01',
                 old_dye_state='3',old_curr_kg=Decimal(25))
        self.assertFalse(build_rounds(work_events([row]))[0])
        rounds,_=build_rounds(work_events([row],{5}))
        self.assertEqual(rounds[0].completed.at,row['old_end_time'])
        rounds,_=build_rounds([self.work(1,'1'),self.work(2,'4')])
        self.assertIsNone(rounds[0].occupied)
        self.assertIsNone(rounds[0].completed)
