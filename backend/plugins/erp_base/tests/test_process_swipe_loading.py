from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from plugins.erp_base.models import ProcessSwipeReceipt

from .test_process_swipe import ROOT, seed_workstation, source


def loading_card(number):
    job = source('JobSheet', 'erp_production').create(old_sheet_series=number, old_sheet_no=number,
        old_bar_code='BAR-' + number, old_sheet_status=0, old_pre_rolls=15, old_pre_vat_qty=50)
    line = source('JobProcess', 'erp_production').create(source_parent_1=job, old_sheet_series=job.old_sheet_series,
        old_process_id='GX03', old_process_no=1, old_station_id='03', old_status='0')
    source('JobProcess', 'erp_production').create(source_parent_1=job, old_sheet_series=job.old_sheet_series,
        old_process_id='GX07', old_process_no=2, old_station_id='06', old_status='0')
    return job, line


def dye_schedule(job, day, machine_type='DT-A', **fields):
    return source('ProcessSchedule', 'erp_production').create(old_job_sheet_no=job.old_sheet_no,
        old_process_id='GX07', old_stereotypes_name=machine_type, old_plan_date=day, **fields)


def seed_loading_cards():
    source('PProcess').create(old_process_id='GX03', old_name='装缸', old_station_id='03',
        old_to_input_machine=False, old_to_input_qty=True, old_input_qty_check_way=0)
    return {name: loading_card('LOADING-' + name) for name in ('FIRST', 'NEXT', 'UNPLANNED')}


class LoadingSwipeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(username='swipe-loading', password=None)
        cls.employee, cases = seed_workstation()
        cls.shift = cases['03'][2]
        cls.cards = seed_loading_cards()

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.today = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def lookup(self, lookup, name, **fields):
        job, line = self.cards[name]
        return self.ok(self.client.post(ROOT + 'workstation/', {
            'lookup': lookup, 'station': '03', 'employee': self.employee.pk, 'shift': self.shift.pk,
            'job': job.pk, 'process': line.pk, **fields,
        }, format='json'))

    def payload(self, name, **changes):
        job, line = self.cards[name]
        return {'request_id': str(uuid4()), 'station': '03', 'employee': self.employee.pk, 'shift': self.shift.pk,
            'job': job.pk, 'process': line.pk, 'action': 'once', 'rolls': '4.250', 'weight': '12.345', **changes}

    def save(self, payload):
        return self.client.post(ROOT + 'submit/', payload, format='json')

    def assert_rejected_schedule(self, payload, message):
        refused = self.save(payload)
        self.assertEqual(refused.status_code, 400, refused.data)
        self.assertIn(message, refused.data['data']['schedule'][0])
        self.assertFalse(ProcessSwipeReceipt.objects.filter(pk=payload['request_id']).exists())

    def test_unplanned_card_does_not_write_work_roster_or_route(self):
        job, line = self.cards['UNPLANNED']
        payload = self.payload('UNPLANNED')
        self.assert_rejected_schedule(payload, '未进行染色排程')
        self.assertFalse(source('WProcess', 'erp_production').exists())
        self.assertFalse(source('JobShiftEmp', 'erp_production').exists())
        line.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual((line.old_status, line.old_wprocess_no, line.old_end_time), ('0', None, None))
        self.assertIsNone(job.old_curr_process_id)

    def test_earliest_unloaded_dyeing_task_advances_after_first_loading(self):
        first_job, _ = self.cards['FIRST']
        job, line = self.cards['NEXT']
        dye_schedule(first_job, self.today - timedelta(days=1))
        scheduled = dye_schedule(job, self.today)
        choice = self.lookup('card', 'NEXT', value=job.old_bar_code)['processes'][0]
        self.assertEqual((choice['code'], choice['action'], choice['weight_required']), ('GX03', 'once', True))
        self.assertEqual(self.lookup('machines', 'NEXT'), {'machines': [], 'machine_required': False})
        deferred = self.payload('NEXT')
        self.assert_rejected_schedule(deferred, '未轮到本缸装缸')
        self.assertFalse(source('WProcess', 'erp_production').exists())
        self.ok(self.save(self.payload('FIRST')))
        saved = self.ok(self.save(deferred))['work']
        self.assertTrue(self.ok(self.save(deferred))['replayed'])
        actual = source('WProcess', 'erp_production').get(pk=saved['id'])
        line.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual((actual.old_process_id, actual.old_station_id, actual.old_machine_id, actual.old_status),
                         ('GX03', '03', None, '1'))
        self.assertEqual((actual.old_curr_rolls, actual.old_curr_kg, actual.old_work_qty),
                         (Decimal('4.25'), Decimal('12.345'), Decimal('12.345')))
        self.assertEqual((line.old_status, line.old_start_time, line.old_end_time, line.old_wprocess_no),
                         ('1', actual.old_start_time, actual.old_end_time, actual.old_wprocess_no))
        self.assertEqual((job.old_curr_process_id, job.old_curr_process_no, job.old_curr_station_id,
                          job.old_next_process_id, job.old_next_station_id), ('GX03', 1, '03', 'GX07', '06'))
        self.assertEqual(source('JobShiftEmp', 'erp_production').filter(old_wprocess_no=actual.old_wprocess_no).count(), 2)
        self.assertTrue(source('ProcessSchedule', 'erp_production').filter(pk=scheduled.pk).exists())
        self.assertEqual(self.save(self.payload('NEXT')).status_code, 400)

    def test_queue_compares_only_the_machine_type_and_allows_the_same_day_rank(self):
        dye_schedule(self.cards['UNPLANNED'][0], self.today - timedelta(days=2), machine_type='DT-B')
        dye_schedule(self.cards['FIRST'][0], self.today - timedelta(hours=4))
        dye_schedule(self.cards['NEXT'][0], self.today)
        self.assertEqual(self.ok(self.save(self.payload('NEXT')))['work']['process'], 'GX03')

    def test_explicit_plan_priority_takes_precedence_over_the_plan_date(self):
        dye_schedule(self.cards['FIRST'][0], self.today - timedelta(days=1))
        dye_schedule(self.cards['NEXT'][0], self.today, old_is_not=1)
        self.assertEqual(self.ok(self.save(self.payload('NEXT')))['work']['process'], 'GX03')

    def test_multiple_sequence_rows_are_not_reduced_to_one_candidate(self):
        job, _ = self.cards['NEXT']
        dye_schedule(job, self.today, old_id='LOAD-A')
        dye_schedule(job, self.today + timedelta(days=1), old_id='LOAD-B')
        self.assert_rejected_schedule(self.payload('NEXT'), '多条装缸排程序位')
        self.assertFalse(source('WProcess', 'erp_production').exists())

    def test_tied_dye_reports_in_the_checked_machine_type_are_deferred(self):
        peer, _ = self.cards['FIRST']
        target, _ = self.cards['NEXT']
        pending = dye_schedule(peer, self.today - timedelta(days=1))
        dye_schedule(target, self.today)
        for number, state in [('LOAD-W1', '3'), ('LOAD-W2', '5')]:
            source('WProcess', 'erp_production').create(old_wprocess_no=number, old_job_sheet_no=peer.old_sheet_no,
                old_process_id='GX07', old_station_id='06', old_machine_id='J28',
                old_start_time=self.today, old_dye_state=state)
        source('StuffWeight', 'erp_production').create(old_sheet_series='LOAD-WEIGHT',
            old_sheet_kind=2, old_recipe_type=1, old_wprocess_no='LOAD-W2')
        payload = self.payload('NEXT')
        self.assert_rejected_schedule(payload, '并列的最近染色记录')
        pending.old_stereotypes_name = 'DT-B'
        pending.save(update_fields=['old_stereotypes_name'])
        self.assertEqual(self.ok(self.save(payload))['work']['process'], 'GX03')

    def test_actual_weight_is_required_and_existing_correction_keeps_work_quantity_equal(self):
        job, _ = self.cards['FIRST']
        dye_schedule(job, self.today)
        self.assertIn('weight', self.save(self.payload('FIRST', weight=None)).data['data'])
        self.assertIn('machine', self.save(self.payload('FIRST', machine='J28')).data['data'])
        saved = self.ok(self.save(self.payload('FIRST')))['work']
        self.ok(self.client.post(ROOT + 'correction/', {'station': '03', 'work': saved['id'],
            'revision': saved['revision'], 'request_id': str(uuid4()), 'reason': '装缸重量复核',
            'rolls': '4.500', 'weight': '13.250'}, format='json'))
        work = source('WProcess', 'erp_production').get(pk=saved['id'])
        self.assertEqual((work.old_curr_rolls, work.old_curr_kg, work.old_work_qty),
                         (Decimal('4.5'), Decimal('13.25'), Decimal('13.25')))
