from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TestCase
from rest_framework.exceptions import PermissionDenied

from plugins.erp_base.models import BusinessAction, ProcessSwipeReceipt
from plugins.erp_base.process_swipe import work_summary
from plugins.erp_base.source_context import SourceDocumentContext
from plugins.erp_base.source_models import SourceDyePMachine
from plugins.erp_production.source_models import (
    SourceDyeJobProcess, SourceDyeJobSheet, SourceDyeProcessSchedule, SourceDyeWProcess,
)

from .access import source_fields
from .queries import dashboard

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


class WorkshopTests(TestCase):
    day = datetime(2026, 11, 28, tzinfo=ZoneInfo('Asia/Shanghai'))
    user = SimpleNamespace(is_superuser=True)

    @classmethod
    def setUpTestData(cls):
        for machine in ['K01', 'K02']:
            SourceDyePMachine.objects.create(old_machine_id=machine, old_station_id='06', old_dept_id='08')

    def panel(self, days=0, daily=False, machine=None, **params):
        start = self.day + timedelta(days=days)
        return dashboard(self.user, start, start + timedelta(days=1), daily, machine, params)

    def event(self, card, state, minutes, machine='K01', kg=None, **kwargs):
        at = self.day + timedelta(minutes=minutes)
        return SourceDyeWProcess.objects.create(
            old_job_sheet_no=card, old_process_no=1, old_station_id='06', old_process_id='GX07',
            old_start_time=at, old_create_date=at, old_machine_id=machine, old_curr_kg=kg,
            old_dye_state=state, old_wprocess_no=uuid4().hex[:16], **kwargs)

    def receipt(self, action, *rows, **extra):
        works = [work_summary(row) for row in rows]
        ProcessSwipeReceipt.objects.create(request_id=uuid4(), operator_id=1, fingerprint='test',
            result={'action': action, 'work': works[0], 'vat': works, **extra})

    def test_cross_day_members_and_zero_boundary(self):
        first = self.event('A', '3', 1, kg=60, old_end_time=self.day + timedelta(minutes=10))
        second = self.event('B', '3', 1, kg=30, old_end_time=self.day + timedelta(days=1))
        self.receipt('start', first, second)
        today = self.panel(daily=True, view='exits')
        self.assertEqual(today['rows'][0]['reason'], '同缸尚有成员在制')
        self.assertEqual(today['rows'][0]['vat'], {})
        for actual, expected in [(today['summary'], (1, 0, 1, 60)), (self.panel(1)['summary'], (0, 1, 0, 30))]:
            self.assertEqual(tuple(actual[k] for k in ('entered', 'completed', 'wip', 'weight')), expected)

    def test_handover_finish_recount_and_incomplete_evidence(self):
        self.receipt('start', self.event('A', '1', 1), self.event('B', '1', 1))
        self.event('A', '2', 2)
        a = self.event('A', '3', 3, kg=60, old_class_id='01', old_shift_id='X', old_curr_rolls=5)
        b = self.event('B', '3', 3, kg=30, old_class_id='02')
        self.receipt('finish', a, b, total_weight='100', remaining='10')
        result = self.panel(daily=True, view='exits', page_size=1)
        self.assertEqual((result['total'], len(result['rows']), result['subtotal']['weight']), (2, 1, 90))
        self.assertEqual(sum(g['weight'] for g in result['groups']), 90)
        self.assertEqual(result['groups'][1]['shift'], '未登记')
        self.assertEqual(result['rows'][0]['vat']['remaining'], 10)
        SourceDyeWProcess.objects.filter(pk=a.pk).update(old_curr_kg=55)
        row = self.panel(daily=True, view='exits', shift='X', class_id='01')['rows'][0]
        self.assertEqual((row['rolls'], row['minutes'], row['weight'], row['vat']['remaining']), (5, 2, 55, 15))
        self.assertIn('待核对', row['reason'])
        SourceDocumentContext.objects.create(entity=b._meta.label, object_id=b.pk,
            effects={'chain_cancelled': {'active': True}})
        result = self.panel(daily=True, view='exits')
        self.assertEqual(result['summary']['weight'], 55)
        self.assertEqual(result['summary']['completed'], 0)
        self.assertFalse(result['rows'][0].get('vat'))

    def test_lookback_orphans_zero_missing_and_void(self):
        end = self.day + timedelta(minutes=10)
        slow = self.event('A', '3', -100000, kg=24, old_end_time=end)
        self.receipt('start', slow)
        quick = self.event('B', '3', 10, kg=0, old_end_time=end)
        self.receipt('start', quick)
        self.event('C', '1', 1)
        self.event('C', '3', 4)
        self.event('D', '3', 2, kg=100)
        self.event('E', '1', 3, old_sheet_status=9)
        self.event('F', '1', -100000)
        self.event('F', '2', -99999)
        self.plan('F')
        result = self.panel(daily=True, view='exits')
        self.assertEqual(tuple(result['summary'][key] for key in
            ('entered', 'completed', 'wip', 'weight', 'missing_weight', 'review_count')), (2, 3, 0, 24, 1, 1))
        self.assertIsNone(self.panel(daily=True, view='exits', card='C')['subtotal']['weight'])
        self.assertEqual(self.panel(daily=True, view='exits', card='B')['subtotal']['weight'], 0)

    def test_approval_is_independent_of_occupancy_and_exits(self):
        self.receipt('start', self.event('A', '1', 1), self.event('B', '1', 1))
        pause = self.event('A', '5', 2)
        detail = self.panel(machine='K01')['detail']
        self.assertTrue(detail['approval_pending'])
        self.assertEqual((detail['wip'], detail['state']), (1, 'running'))
        SourceDyeWProcess.objects.filter(pk=pause.pk).update(old_right_status=1)
        self.assertFalse(self.panel(machine='K01')['detail']['approval_pending'])
        self.event('A', '6', 4)
        self.event('A', '7', 5, '', kg=99)
        self.event('B', '3', 6, kg=12)
        result = self.panel(daily=True, view='exits')
        self.assertEqual(tuple(result['summary'][k] for k in
            ('abnormal', 'pause', 'completed', 'weight', 'wip')), (1, 1, 0, 12, 0))
        self.assertEqual(result['rows'][1]['machine'], 'K01')
        self.assertIn('待核对', result['rows'][0]['reason'])

    def test_unrelated_starts_are_a_conflict(self):
        self.event('A', '1', 1)
        self.event('B', '1', 1)
        detail = self.panel(machine='K01')['detail']
        self.assertEqual(detail['state'], 'review')
        self.assertEqual({r['card'] for r in detail['review']}, {'A', 'B'})

    def plan(self, card, days=0, slot='H', **kwargs):
        job = SourceDyeJobSheet.objects.create(old_sheet_no=card, old_sheet_series=card,
            old_sheet_status=0, old_assign_unit=1, old_pre_vat_qty=25)
        step = SourceDyeJobProcess.objects.create(old_sheet_series=card, old_process_no=1,
            old_process_id='GX07', old_station_id='06', old_status='0', source_parent_1=job)
        plan = SourceDyeProcessSchedule.objects.create(old_job_sheet_no=card, old_job_sheet_series=card,
            old_process_no=1, old_process_id='GX07', old_stereotypes_name=slot,
            old_plan_date=self.day + timedelta(days=days), **kwargs)
        return job, step, plan

    def test_waiting_slots_priority_units_and_task_identity(self):
        self.plan('A', -1)
        job, _, _ = self.plan('B', slot='J-2', old_is_not=True, old_plan_weight_qty=0)
        SourceDyeJobSheet.objects.filter(pk=job.pk).update(old_is_pause=True)
        job, _, _ = self.plan('C', slot=None, old_machine_id='K01')
        SourceDyeJobSheet.objects.filter(pk=job.pk).update(old_assign_unit=0)
        self.plan('VOID', old_sheet_status=9)
        job, _, _ = self.plan('CLOSED')
        SourceDyeJobSheet.objects.filter(pk=job.pk).update(old_is_over=True)
        rows = self.panel(view='waiting')
        self.assertEqual([r['card'] for r in rows['rows']], ['B', 'A', 'C'])
        self.assertTrue(rows['rows'][0]['paused'])
        self.assertEqual([r['weight'] for r in rows['rows']], [0, 25, None])
        self.assertTrue(rows['rows'][1]['from_card'])
        self.assertEqual(self.panel(view='waiting', slot='J-2')['total'], 1)
        for expected in [(3, 1, 2), (2, 0, 1)]:
            summary = self.panel()['summary']
            self.assertEqual(tuple(summary[k] for k in ('waiting', 'past', 'unassigned')), expected)
            if summary['past']:
                self.event('A', '1', 3)

    def test_replanning_only_requeues_a_verified_reopen(self):
        _, step, plan = self.plan('A')
        self.event('A', '1', 1)
        self.event('A', '4', 3)
        plan.pk = None
        plan.old_machine_id = 'K02'
        plan.save()
        self.assertEqual(self.panel()['summary']['waiting'], 0)
        BusinessAction.objects.create(entity=step._meta.label, object_id=step.pk, action='update',
            before={'old_status': '1'}, after={'old_status': '0'})
        BusinessAction.objects.filter(entity=step._meta.label, object_id=step.pk).update(
            create_datetime=self.day + timedelta(minutes=4))
        self.assertEqual(self.panel()['summary']['waiting'], 1)
        self.event('A', '1', 5, 'K02')
        self.assertEqual(self.panel()['summary']['waiting'], 0)

    def test_optional_fields_do_not_allow_inference(self):
        self.plan('C')
        self.receipt('start', self.event('A', '3', 1, kg=20, old_end_time=self.day + timedelta(minutes=2)))
        def limited(*args, **kwargs):
            return tuple(field for field in source_fields(*args, **kwargs) if field not in {
                'old_shift_id', 'old_end_time', 'old_plan_weight_qty', 'old_right_status'})
        with patch('plugins.erp_kanban.queries.source_fields', limited):
            exits = self.panel(daily=True, view='exits')
            self.assertTrue(exits['summary']['restricted'])
            self.assertIsNone(exits['summary']['weight'])
            self.assertIsNone(exits['summary']['completed'])
            self.assertNotIn('shift', exits['rows'][0])
            with self.assertRaises(PermissionDenied):
                self.panel(daily=True, view='exits', shift='X')
            self.assertNotIn('weight', self.panel(view='waiting')['rows'][0])
            self.assertNotIn('approval_pending', self.panel(machine='K01')['detail'])

    def test_workshop_grant_and_optional_source_fields(self):
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient
        from system.models import FieldPermission, Menu, MenuButton, MenuField, Role, RoleMenuButtonPermission
        from .queries import CARD_FIELDS, MACHINE_FIELDS, PLAN_FIELDS, WORK_FIELDS

        role = Role.objects.create(key='kanban-report-test', name='日报测试')
        user = get_user_model().objects.create_user(username='kanban-report-test', password=None)
        user.role.add(role)
        client = APIClient()
        client.force_authenticate(user)
        menu = Menu.objects.create(name='日报测试')
        url = '/api/plugins/kanban/daily/'

        def grant(path):
            button = MenuButton.objects.create(menu=menu, name='查询', value=uuid4().hex, api=path)
            return RoleMenuButtonPermission.objects.create(role=role, menu_button=button, data_range=3)

        self.assertEqual(client.get(url).status_code, 403)
        permission = grant(url)
        for model, fields in [(SourceDyeJobSheet, CARD_FIELDS), (SourceDyeWProcess, WORK_FIELDS),
                              (SourceDyePMachine, MACHINE_FIELDS), (SourceDyeProcessSchedule, PLAN_FIELDS)]:
            grant('/api/system/' + model._meta.label_lower.replace('.', '_') + '/')
            for name in fields:
                field = MenuField.objects.create(menu=menu, model=model._meta.label, field_name=name, title=name)
                FieldPermission.objects.create(field=field, role=role, is_query=True)
        report = client.get(url)
        self.assertEqual(report.status_code, 200, report.data)
        params = {'view': 'exits', 'as_of': report.json()['data']['read_at']}
        result = client.get(url, params)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertNotIn('shift', result.data['data']['columns'])
        self.assertEqual(client.get(url, {**params, 'shift': 'X'}).status_code, 403)
        self.assertEqual(client.get(url, {'view': 'waiting'}).status_code, 400)
        permission.data_range = 0
        permission.save()
        self.assertEqual(client.get(url, params).status_code, 403)

    def test_same_time_and_misordered_orphan_exits(self):
        at = self.day + timedelta(minutes=1)
        self.receipt('start', self.event('A', '3', 3, kg=30, old_end_time=at))
        self.event('B', '1', 1)
        self.event('B', '3', 2, 'K02', kg=30)
        self.event('C', '1', 1, '')
        self.event('C', '7', 2, 'K02')
        self.event('D', '1', 1, '')
        self.event('D', '3', 2, '', kg=25)
        result = self.panel(daily=True, view='exits', result='review')
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['summary']['abnormal'], 1)
        self.assertEqual(result['summary']['wip'], 1)
        self.assertEqual(result['summary']['weight'], 25)
        self.assertEqual(self.panel(daily=True, machine='unregistered')['detail']['weight'], 25)
