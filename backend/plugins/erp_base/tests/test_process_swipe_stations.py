from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from plugins.erp_base.models import BusinessAction, ProcessSwipeReceipt
from plugins.erp_base.source_execution_state import active
from plugins.erp_base.source_site_work import create_record

from .test_process_swipe import ROOT, seed_workstation, source


STATIONS = {
    '01': ('松筒', (('GX00', '松筒上机'), ('GX14', '松筒下机'), ('GX15', '翻松'))),
    '02': ('加捻', (('GX01', '加捻上机'), ('GX13', '加捻下机'), ('GX11', '加捻花灰'))),
    '08': ('络筒', (('GX08', '络筒'), ('GX09', '加网花灰'), ('GX12', '合股'), ('GX16', '喷网'))),
}


def seed_additional_stations(employee):
    cards = {}
    for station, (name, processes) in STATIONS.items():
        source('PFieldValid').create(old_field_type='Station', old_code=station, old_name=name)
        machine = f'M-{station}'
        source('PMachine').create(old_machine_id=machine, old_name=f'{name}测试机', old_station_id=station)
        shift = source('PShift').create(old_shift_id=f'SK{station}', old_name=f'{name}测试班',
                                       old_class_id='03', old_station_id=station)
        source('PShiftEmp').create(old_shift_id=shift.old_shift_id, old_emp_id=employee.old_emp_id,
                                   old_machine_id=machine, old_post='操作', old_effi_rate=1)
        number = 'TEST-SWIPE-' + station
        job = source('JobSheet', 'erp_production').create(old_sheet_series=number, old_sheet_no=number,
            old_bar_code='BAR-' + station, old_sheet_status=0, old_pre_rolls=16, old_pre_vat_qty=50)
        lines = {}
        for sequence, (code, title) in enumerate(processes, 1):
            source('PProcess').create(old_process_id=code, old_name=title, old_station_id=station,
                old_to_input_machine=code != 'GX13', old_to_input_qty=True,
                old_is_can_add_work_qty=code != 'GX13', old_input_qty_check_way=0)
            lines[code] = source('JobProcess', 'erp_production').create(source_parent_1=job,
                old_sheet_series=job.old_sheet_series, old_process_no=sequence, old_process_id=code,
                old_station_id=station, old_status='0')
        cards[station] = (job, lines, shift)
    return cards


class AdditionalSwipeStationsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = get_user_model().objects.create_superuser(username='swipe-stations', password=None)
        cls.employee, _ = seed_workstation()
        cls.cards = seed_additional_stations(cls.employee)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.operator)

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def location(self, station):
        return {'station': station, 'employee': self.employee.pk, 'shift': self.cards[station][2].pk}

    def lookup(self, name, **values):
        return self.ok(self.client.post(ROOT + 'workstation/', {'lookup': name, **values}, format='json'))

    def context(self, station):
        return self.lookup('card', **self.location(station), value='BAR-' + station)

    def machines(self, station, code):
        job, lines, _ = self.cards[station]
        return self.lookup('machines', **self.location(station), job=job.pk, process=lines[code].pk)

    def payload(self, station, code, **changes):
        job, lines, _ = self.cards[station]
        return {**self.location(station), 'job': job.pk, 'process': lines[code].pk,
                'action': 'once', 'request_id': str(uuid4()), 'rolls': '2.500', 'weight': '12.345',
                'machine': None if code == 'GX13' else 'M-' + station, **changes}

    def save(self, payload):
        return self.client.post(ROOT + 'submit/', payload, format='json')

    def assert_saved(self, station, code, plan_status):
        machine_options = self.machines(station, code)
        machine = None if code == 'GX13' else 'M-' + station
        self.assertEqual(machine_options['machine_required'], machine is not None)
        self.assertEqual([row['code'] for row in machine_options['machines']], [machine] if machine else [])
        work = self.ok(self.save(self.payload(station, code)))['work']
        self.assertEqual((work['process'], work['station'], work['machine']), (code, station, machine))
        item = source('WProcess', 'erp_production').get(pk=work['id'])
        line = self.cards[station][1][code]
        line.refresh_from_db()
        self.assertEqual((item.old_status, line.old_status, line.old_wprocess_no),
                         ('1', plan_status, item.old_wprocess_no))
        self.assertIsNotNone(item.old_end_time)
        self.assertIsNotNone(line.old_start_time)
        self.assertEqual(line.old_end_time, item.old_end_time if plan_status == '1' else None)
        self.assertEqual(line.old_machine_id, machine)
        self.assertTrue(source('JobShiftEmp', 'erp_production').filter(old_wprocess_no=item.old_wprocess_no,
            old_emp_id=self.employee.old_emp_id, old_shift_id=self.cards[station][2].old_shift_id).exists())
        if code == 'GX13':
            self.assertEqual((item.old_curr_rolls, item.old_curr_kg, item.old_work_qty),
                             (Decimal('2.5'), Decimal('12.345'), Decimal('12.345')))
        else:
            self.assertEqual((item.old_curr_rolls, item.old_curr_meter, item.old_curr_kg, item.old_work_qty),
                             (0, 0, 0, 0))
            self.assertEqual((item.old_curr_vats, item.old_curr_effirate), (0, 0))
        return item

    def test_zero_quantity_report_cannot_be_corrected_but_can_be_withdrawn(self):
        work = self.ok(self.save(self.payload('08', 'GX08')))['work']
        history = self.ok(self.client.get(ROOT + 'history/', {'station': '08'}))
        self.assertTrue(history['rows'][0]['quantity_locked'])
        self.assertTrue(history['rows'][0]['adjustable'])
        data = {'station': '08', 'work': work['id'], 'revision': work['revision'],
                'request_id': str(uuid4()), 'reason': '实际称重复核'}
        correction = self.client.post(ROOT + 'correction/', {**data, 'rolls': 4, 'weight': 20}, format='json')
        self.assertEqual(correction.status_code, 400)
        self.assertIn('quantity', correction.data['data'])
        item = source('WProcess', 'erp_production').get(pk=work['id'])
        self.assertEqual((item.old_curr_kg, item.old_work_qty), (0, 0))
        self.assertFalse(BusinessAction.objects.filter(action='swipe_quantity_correction').exists())
        self.assertFalse(ProcessSwipeReceipt.objects.filter(pk=data['request_id']).exists())
        self.ok(self.client.post(ROOT + 'withdrawal/', data, format='json'))
        self.assertFalse(source('WProcess', 'erp_production').filter(pk=work['id']).exists())

    def assert_transfer(self, work, unrestricted=None):
        station, machine = work['station'], work['machine']
        other, _ = source('HEmployee').get_or_create(old_emp_id='SK003', defaults={'old_name': '交接操作员'})
        target = source('PShift').create(old_shift_id='TARGET-' + station, old_station_id=station)
        member = source('PShiftEmp').create(old_shift_id=target.old_shift_id, old_emp_id=other.old_emp_id,
                                            old_machine_id='OTHER')
        data = {'station': station, 'work': work['id'], 'revision': work['revision'], 'shift': target.pk,
                'employee': other.pk, 'request_id': str(uuid4()), 'reason': '现场交接'}
        options = {'station': station, 'work': work['id'], 'shift': target.pk, 'kind': 'shift'}
        if machine:
            self.assertEqual(self.ok(self.client.get(ROOT + 'field-options/', options))['members'], [])
            self.assertEqual(self.client.post(ROOT + 'shift-transfer/', data, format='json').status_code, 400)
            self.assertFalse(ProcessSwipeReceipt.objects.filter(pk=data['request_id']).exists())
            source('PShiftEmp').filter(pk=member.pk).update(old_machine_id=unrestricted)
        self.assertEqual([row['id'] for row in self.ok(self.client.get(ROOT + 'field-options/', options))['members']],
                         [other.pk])
        result = self.ok(self.client.post(ROOT + 'shift-transfer/', data, format='json'))['work']
        for field in ('number', 'machine', 'start', 'end', 'rolls', 'weight'):
            self.assertEqual(result[field], work[field])
        members = source('JobShiftEmp', 'erp_production').filter(old_wprocess_no=work['number'])
        self.assertEqual(members.count(), 2)
        self.assertEqual(list(active(members).values_list('old_emp_id', flat=True)), [other.old_emp_id])
        receipt = self.ok(self.client.get(ROOT + 'recover/',
                                         {'operation': 'shift-transfer', 'request_id': data['request_id']}))
        self.assertEqual(receipt['result']['work'], result)

    def test_transfers_share_each_stations_machine_membership(self):
        for station, process, allowed in (('01', 'GX00', 'm-01 ; M-03'), ('02', 'GX01', 'AA'), ('08', 'GX08', None)):
            with self.subTest(station=station):
                work = self.ok(self.save(self.payload(station, process)))['work']
                self.assert_transfer(work, allowed)

    def test_no_machine_twisting_report_can_transfer_to_target_shift(self):
        self.ok(self.save(self.payload('02', 'GX01')))
        work = self.ok(self.save(self.payload('02', 'GX13')))['work']
        self.assertIsNone(work['machine'])
        self.assert_transfer(work)

    def test_loose_winding_keeps_existing_plan_start_and_links_the_unloading_report(self):
        self.assertEqual([row['old_code'] for row in self.lookup('stations')['stations']],
                         ['01', '02', '03', '06', '08'])
        picked = self.lookup('employee', station='01', value='000015')
        self.assertEqual(picked['shifts'][0]['id'], self.cards['01'][2].pk)
        first = self.cards['01'][1]['GX00']
        first.old_status = '5'
        first.old_start_time = timezone.now() - timedelta(hours=1)
        first.save(update_fields=['old_status', 'old_start_time'])
        self.assertEqual(self.context('01')['processes'][0]['action'], 'once')
        loaded = self.assert_saved('01', 'GX00', '5')
        first.refresh_from_db()
        self.assertLess(first.old_start_time, loaded.old_start_time - timedelta(minutes=30))
        rejected = self.save(self.payload('01', 'GX14', machine='M-02'))
        self.assertEqual(rejected.status_code, 400)
        self.assertIn('machine', rejected.data['data'])
        unloaded = self.assert_saved('01', 'GX14', '5')
        self.assertEqual((unloaded.old_prev_process_id, unloaded.old_prev_wprocess_no),
                         ('GX00', loaded.old_wprocess_no))

    def test_twisting_processes_and_weight_correction_keep_plan_projection(self):
        loaded = self.assert_saved('02', 'GX01', '5')
        self.assertEqual(self.save(self.payload('02', 'GX13', weight=None)).status_code, 400)
        self.assertEqual(self.save(self.payload('02', 'GX13', machine='M-02')).status_code, 400)
        unloaded = self.assert_saved('02', 'GX13', '5')
        self.assertEqual((unloaded.old_prev_process_id, unloaded.old_prev_wprocess_no),
                         ('GX01', loaded.old_wprocess_no))
        revision = self.context('02')['history'][1]['revision']
        self.ok(self.client.post(ROOT + 'correction/', {'station': '02', 'work': unloaded.pk,
            'request_id': str(uuid4()), 'revision': revision, 'reason': '重量复核',
            'rolls': '2.500', 'weight': '16.250'}, format='json'))
        unloaded.refresh_from_db()
        line = self.cards['02'][1]['GX13']
        line.refresh_from_db()
        self.assertEqual((unloaded.old_curr_kg, unloaded.old_work_qty, line.old_status, line.old_end_time),
                         (Decimal('16.25'), Decimal('16.25'), '5', None))
        self.assert_saved('02', 'GX11', '1')
        totals = self.ok(self.client.get(ROOT + 'history/', {'station': '02'}))
        self.assertEqual((totals['finished'], totals['totals']['weight']), (3, Decimal('16.25')))

    def test_unloading_can_record_the_previous_code_without_manufacturing_a_report(self):
        item = self.assert_saved('01', 'GX14', '5')
        self.assertEqual((item.old_prev_process_id, item.old_prev_wprocess_no), ('GX00', None))
        self.assertEqual(source('WProcess', 'erp_production').count(), 1)

    def test_winding_processes_and_explicit_repeat(self):
        payload = self.payload('08', 'GX08')
        initial = self.ok(self.save(payload))['work']
        self.assertTrue(self.ok(self.save(payload))['replayed'])
        self.assertEqual(self.context('08')['processes'][0]['action'], 'repeat')
        self.assertEqual(self.save(self.payload('08', 'GX08')).status_code, 400)
        repeated_payload = self.payload('08', 'GX08', action='repeat')
        repeated = self.ok(self.save(repeated_payload))['work']
        self.assertNotEqual(initial['number'], repeated['number'])
        self.assertTrue(self.ok(self.save(repeated_payload))['replayed'])
        line = self.cards['08'][1]['GX08']
        line.refresh_from_db()
        self.assertEqual((line.old_status, line.old_wprocess_no), ('1', repeated['number']))
        self.assertIsNotNone(line.old_end_time)
        items = source('WProcess', 'erp_production').filter(old_process_id='GX08')
        self.assertEqual(items.count(), 2)
        self.assertEqual(set(items.values_list('old_machine_id', 'old_curr_kg', 'old_work_qty')), {('M-08', 0, 0)})
        for code in ('GX09', 'GX12', 'GX16'):
            with self.subTest(process=code):
                self.assert_saved('08', code, '1')

    def test_fluffing_is_visible_but_save_awaits_confirmed_status_rule(self):
        self.assertEqual(self.machines('01', 'GX15')['machines'][0]['code'], 'M-01')
        line = self.cards['01'][1]['GX15']
        for status in ('1', '5'):
            line.old_status = status
            line.save(update_fields=['old_status'])
            item = self.context('01')['processes'][2]
            self.assertEqual((item['status'], item['pending_confirmation'], item['action']), (status, True, None))
        payload = self.payload('01', 'GX15')
        self.assertEqual(self.save(payload).status_code, 400)
        self.assertFalse(ProcessSwipeReceipt.objects.filter(pk=payload['request_id']).exists())
        self.assertFalse(source('WProcess', 'erp_production').exists())

    def test_withdrawing_a_winding_round_restores_remaining_report_progress(self):
        now = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
        with patch('django.utils.timezone.now', return_value=now):
            first = self.ok(self.save(self.payload('08', 'GX08')))['work']
            second = self.ok(self.save(self.payload('08', 'GX08', action='repeat')))['work']
            self.ok(self.client.post(ROOT + 'withdrawal/', {'station': '08', 'work': second['id'],
                'request_id': str(uuid4()), 'revision': second['revision'], 'reason': '撤回第二次报工'}, format='json'))
        line = self.cards['08'][1]['GX08']
        line.refresh_from_db()
        self.assertEqual((line.old_status, line.old_wprocess_no, line.old_end_time), ('1', first['number'], now))
        self.assertEqual(source('WProcess', 'erp_production').count(), 1)

    def test_existing_generic_report_keeps_its_completion_projection(self):
        job, lines, shift = self.cards['01']
        now = timezone.now()
        for code in ('GX14', 'GX15'):
            with self.subTest(process=code):
                line = lines[code]
                work = create_record(job, 'DPWProcess', {'process': code, 'process_no': line.old_process_no,
                    'employee': self.employee.old_emp_id, 'station': '01', 'shift': shift.old_shift_id,
                    'class_id': shift.old_class_id, 'machine': 'M-01', 'rolls': Decimal('2'), 'weight': Decimal('5'),
                    'length': None, 'remarks': None, 'dye_state': None, 'status': '1', 'start': now, 'end': now},
                    self.operator)
                work.refresh_from_db()
                line.refresh_from_db()
                self.assertEqual((work.old_curr_rolls, work.old_curr_kg, line.old_status, line.old_end_time),
                                 (0, 0, '1', now))
