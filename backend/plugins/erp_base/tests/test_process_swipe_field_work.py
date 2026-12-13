from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from plugins.erp_base.models import BusinessAction
from plugins.erp_base.process_swipe_menu import register, register_field_work
from plugins.erp_base.source_execution_state import active
from system.catalog import ENTITIES
from system.models import Menu, Role, RoleMenuButtonPermission

from .test_process_swipe import ROOT, seed_workstation, source


def seed_queries(cards):
    now = timezone.now()
    job, line, _ = cards['03']
    job.old_order_sheet_no = 'SWIPE-ORDER'
    job.old_lot_no = 'LOT-A'
    job.save()
    line.old_vehicle_no = 'CAR-17'
    line.old_place = 'AREA-2'
    line.old_start_time = now - timedelta(days=1)
    line.old_end_time = now + timedelta(minutes=25)
    line.save()
    source('OrderMain', 'erp_sales').create(old_sheet_no='SWIPE-ORDER', old_customer_id='TEST-CUST')
    source('JobSheet', 'erp_production').create(old_sheet_no='TEST-RELATED-CARD', old_sheet_series='TEST-RELATED',
        old_order_sheet_no='SWIPE-ORDER', old_lot_no='LOT-B')
    source('JobSheet', 'erp_production').create(old_sheet_no='TEST-UNRELATED-CARD', old_sheet_series='TEST-UNRELATED',
        old_order_sheet_no='OTHER-ORDER', old_lot_no='LOT-A')
    source('ProcessSchedule', 'erp_production').create(old_id='PENDING-03', old_job_sheet_no=job.old_sheet_no,
        old_station_id='03', old_process_id='GX04', old_process_no=1, old_plan_date=now, old_start_time=now,
        old_machine_id='J17', old_status='0', old_plan_rolls=4)
    source('JobSheetSchedule', 'erp_production').create(old_id='FLOW-03', old_job_sheet_no=job.old_sheet_no,
        old_plan_date=now, old_status='0')
    plan = source('PlanMain', 'erp_production').create(old_sheet_series='MAIN-PLAN', old_sheet_no='SWIPE-MAIN')
    source('PlanDetail', 'erp_production').create(old_sheet_series=plan.old_sheet_series,
        old_sequence_no=1, old_plan_detail_no='MAIN-DETAIL', old_order_sheet_no='SWIPE-ORDER', old_start_date=now)


def seed_target(station, machine):
    employee = source('HEmployee').create(old_emp_id='SK003', old_name='调班测试员工', old_rfid='000017')
    shift = source('PShift').create(old_shift_id='NEW-' + station, old_name='调班测试班',
        old_class_id='05', old_station_id=station)
    source('PShiftEmp').create(old_shift_id=shift.old_shift_id, old_emp_id=employee.old_emp_id,
        old_machine_id=machine, old_post='操作', old_effi_rate=Decimal('1.0000'))
    return shift, employee


class FieldWorkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(username='swipe-field-work', password=None)
        cls.employee, cls.cards = seed_workstation()

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def query(self, kind, **values):
        return self.client.get(ROOT + 'queries/', {'station': '03', 'kind': kind, **values})

    def post(self, action, values):
        return self.client.post(ROOT + action + '/', values, format='json')

    def submit(self, station, action, **values):
        job, step, shift = self.cards[station]
        return self.ok(self.post('submit', {
            'station': station, 'job': job.pk, 'process': step.pk, 'action': action,
            'request_id': str(uuid4()), 'employee': self.employee.pk, 'shift': shift.pk, **values,
        }))['work']

    def action(self, work, **values):
        return {'station': work['station'], 'work': work['id'], 'revision': work['revision'],
                'request_id': str(uuid4()), **values}

    def test_plan_uses_pending_lines_and_filters_by_station_machine_and_date(self):
        seed_queries(self.cards)
        job, line, _ = self.cards['03']
        query = dict(process='GX04', machine='J17')
        self.assertEqual([row['job'] for row in self.ok(self.query('plan', **query))['rows']], [job.old_sheet_no])
        self.assertEqual(self.ok(self.query('plan', station='06', **query))['total'], 0)
        self.assertEqual(self.ok(self.query('plan', machine='J99'))['total'], 0)
        before = (timezone.localdate() - timedelta(days=2)).isoformat()
        self.assertEqual(self.ok(self.query('plan', start=before, end=before))['total'], 0)
        self.assertEqual(self.ok(self.query('plan', mode='card'))['rows'][0]['job'], job.old_sheet_no)
        self.assertEqual(self.ok(self.query('plan', mode='main', job=job.pk))['rows'][0]['plan'], 'SWIPE-MAIN')
        line.old_wprocess_no = 'ALREADY-REPORTED'
        line.save(update_fields=['old_wprocess_no'])
        self.assertEqual(self.ok(self.query('plan'))['total'], 0)
        self.assertEqual(self.ok(self.query('plan', mode='card'))['total'], 1)

    def test_dye_plan_uses_card_station_even_when_schedule_station_is_null(self):
        now = timezone.now()
        job, line, _ = self.cards['06']
        plan = source('ProcessSchedule', 'erp_production').get(old_job_sheet_no=job.old_sheet_no)
        plan.old_process_no, plan.old_process_id = line.old_process_no, line.old_process_id
        plan.old_station_id, plan.old_machine_id, plan.old_start_time = None, 'J28', now
        plan.save()
        params = {'station': '06', 'job': job.pk, 'process': 'GX07', 'machine': 'J28'}
        self.assertEqual(self.ok(self.query('plan', **params))['rows'][0]['id'], plan.pk)
        for change in ({'station': '03'}, {'machine': 'J99'}, {'process': 'GX03'}):
            self.assertEqual(self.ok(self.query('plan', **{**params, **change}))['total'], 0)
        plan.old_process_id = 'GX03'
        plan.save(update_fields=['old_process_id'])
        self.assertEqual(self.ok(self.query('plan', **{**params, 'process': 'GX03'}))['total'], 0)
        plan.old_process_id = 'GX07'
        plan.save(update_fields=['old_process_id'])
        line.old_wprocess_no = 'REPORTED'
        line.save(update_fields=['old_wprocess_no'])
        self.assertEqual(self.ok(self.query('plan', **params))['total'], 0)

    def test_same_batch_follows_order_and_vehicle_interval_is_station_scoped(self):
        seed_queries(self.cards)
        job, line, _ = self.cards['03']
        batch = self.ok(self.query('batch', job=job.pk))
        self.assertEqual((batch['order'], batch['customer']), ('SWIPE-ORDER', 'TEST-CUST'))
        self.assertEqual({row['lot'] for row in batch['rows']}, {'LOT-A', 'LOT-B'})
        self.assertEqual(batch['total'], 2)
        self.assertEqual(self.ok(self.query('batch', order='SWIPE-ORDER')), batch)
        self.assertEqual(self.query('batch').status_code, 400)
        self.assertEqual(self.query('vehicle').status_code, 400)
        vehicle = self.ok(self.query('vehicle', vehicle='car-17', place='AREA-2'))
        self.assertEqual([(row['job'], row['place']) for row in vehicle['rows']], [(job.old_sheet_no, 'AREA-2')])
        self.assertEqual(self.ok(self.query('vehicle', place='AREA-2'))['total'], 1)
        self.assertEqual(self.ok(self.query('vehicle', vehicle='CAR', place='AREA-2'))['total'], 0)
        self.assertEqual(self.ok(self.query('vehicle', station='06', vehicle='CAR-17'))['total'], 0)
        after = (timezone.localdate() + timedelta(days=2)).isoformat()
        self.assertEqual(self.ok(self.query('vehicle', vehicle='CAR-17', start=after, end=after))['total'], 0)
        line.old_end_time = None
        line.save(update_fields=['old_end_time'])
        self.assertEqual(self.ok(self.query('vehicle', vehicle='CAR-17'))['total'], 1)
        self.assertEqual(self.ok(self.query('vehicle', vehicle='CAR-17', start=after, end=after))['total'], 0)
        self.assertFalse(source('WProcess', 'erp_production').exists())
        self.assertFalse(source('WDefect', 'erp_quality').exists())

    def test_inspection_writes_quality_record_replays_and_updates_only_result(self):
        work = self.submit('03', 'once', rolls='4', weight='12.5')
        common = {'mode': '自检', 'issue': '色差', 'description': '复测色差', 'rolls': '1', 'weight': '2.6'}
        payload = self.action(work, **common)
        item = self.ok(self.post('inspection', payload))
        self.assertTrue(self.ok(self.post('inspection', payload))['replayed'])
        self.ok(self.post('inspection', self.action(work, **{**common, 'mode': '互检'})))
        records = source('WDefect', 'erp_quality')
        self.assertEqual(records.count(), 2)
        entry = records.get(pk=item['id'])
        self.assertEqual((entry.old_wprocess_no, entry.old_job_sheet_no, entry.old_station_id, entry.old_defect_qty),
                         (work['number'], work['job'], '03', Decimal('2.60')))
        inspect = {'inspection': item['id'], 'inspection_revision': item['revision'], 'result': '隔离待复核'}
        self.ok(self.post('inspection', self.action(work, **inspect)))
        self.assertEqual(self.post('inspection', self.action(work, **inspect)).status_code, 409)
        self.assertEqual(self.post('inspection', {**self.action(work, **common), 'station': '06'}).status_code, 400)
        options = self.ok(self.client.get(ROOT + 'field-options/', {
            'station': '03', 'kind': 'inspection', 'work': work['id']}))
        self.assertEqual({row['kind'] for row in options['records']}, {'自检', '互检'})
        entry.refresh_from_db()
        self.assertEqual((entry.old_check_desc, entry.old_result), ('复测色差', '隔离待复核'))
        self.assertTrue(BusinessAction.objects.filter(action='swipe_inspection_result').exists())
        self.assertEqual(self.post('withdrawal', self.action(work, reason='测试撤回')).status_code, 400)
        history = self.ok(self.client.get(ROOT + 'history/', {'station': '03'}))
        self.assertEqual(history['totals'], {'rolls': Decimal('4'), 'weight': Decimal('12.5')})

    def test_transfer_completed_report_keeps_quantity_and_archives_the_old_roster(self):
        work = self.submit('03', 'once', rolls='4', weight='12.5')
        other = self.submit('06', 'start', machine='J28')
        shift, employee = seed_target('03', None)
        payload = self.action(work, shift=shift.pk, employee=employee.pk, reason='测试交班')
        changed = self.ok(self.post('shift-transfer', payload))['work']
        self.assertEqual((changed['shift'], changed['employee']), (shift.old_shift_id, employee.old_emp_id))
        for field in ('id', 'number', 'machine', 'start', 'end', 'rolls', 'weight'):
            self.assertEqual(changed[field], work[field])
        self.assertTrue(self.ok(self.post('shift-transfer', payload))['replayed'])
        self.assertEqual(self.post('shift-transfer', {**payload, 'request_id': str(uuid4())}).status_code, 409)
        members = source('JobShiftEmp', 'erp_production').filter(old_wprocess_no=work['number'])
        self.assertEqual(members.count(), 3)
        self.assertEqual(list(active(members).values_list('old_shift_id', 'old_emp_id')),
                         [(shift.old_shift_id, employee.old_emp_id)])
        self.assertEqual(source('WProcess', 'erp_production').get(pk=other['id']).old_shift_id, other['shift'])
        self.assertEqual(source('PShiftEmp').filter(old_shift_id=work['shift']).count(), 2)
        self.assertEqual(BusinessAction.objects.filter(action='swipe_shift_transfer').count(), 1)

    def test_dyeing_accepts_only_eligible_machine_member_and_finishes_in_target_shift(self):
        work = self.submit('06', 'start', machine='J28')
        shift, employee = seed_target('06', 'J99')
        payload = self.action(work, shift=shift.pk, employee=employee.pk, reason='测试染色交班')
        self.assertEqual(self.post('shift-transfer', payload).status_code, 400)
        source('PShiftEmp').filter(old_shift_id=shift.old_shift_id).update(old_machine_id='J28')
        source('PShiftEmp').create(old_shift_id=shift.old_shift_id, old_emp_id='SK002', old_post='辅助')
        options = self.ok(self.client.get(ROOT + 'field-options/', {
            'station': '06', 'kind': 'shift', 'work': work['id'], 'shift': shift.pk}))
        self.assertEqual([member['id'] for member in options['members']], [employee.pk])
        shifted = self.ok(self.post('shift-transfer', payload))['work']
        self.assertIsNone(shifted['end'])
        complete = self.submit('06', 'finish', machine='J28', rolls='6', weight='18',
                               employee=employee.pk, shift=shift.pk)
        self.assertEqual((complete['id'], complete['shift'], complete['weight']),
                         (work['id'], shift.old_shift_id, '18.000'))
        self.assertEqual(source('WProcess', 'erp_production').count(), 1)
        lineup = active(source('JobShiftEmp', 'erp_production').filter(old_wprocess_no=work['number']))
        self.assertEqual(set(lineup.values_list('old_emp_id', flat=True)), {'SK002', employee.old_emp_id})

    def test_only_supervisor_gets_shift_transfer_permission(self):
        Menu.objects.get_or_create(component_name='erp_production', defaults={'name': '生产管理'})
        operator, _ = Role.objects.get_or_create(key='erp_production_operator', defaults={'name':'刷卡员'})
        manager, _ = Role.objects.get_or_create(key='erp_production_manager', defaults={'name':'主管'})
        register()
        register_field_work()
        grants = RoleMenuButtonPermission.objects.filter(menu_button__menu__component_name='erp_process_swipe')
        self.assertTrue(grants.filter(role=operator, menu_button__value='erp_process_swipe:inspection').exists())
        self.assertFalse(grants.filter(role=operator, menu_button__value='erp_process_swipe:shift-transfer').exists())
        self.assertTrue(grants.filter(role=manager, menu_button__value='erp_process_swipe:shift-transfer').exists())

    def test_initialized_ordinary_operator_can_query_and_inspect_but_cannot_transfer(self):
        used = {'PurchasePrice', 'PurDetail', 'ArticlePurDetail', 'StuffPurDetail', 'FabricPurDetail',
                'PFieldValid', 'JobSheet', 'JobProcess', 'ProcessSchedule', 'JobSheetSchedule', 'PlanMain',
                'PlanDetail', 'OrderMain', 'WProcess', 'WDefect', 'HEmployee', 'PShift', 'PShiftEmp',
                'PCustomer', 'SwipeLabelPrint'}
        entities = {key: model for key, model in ENTITIES.items() if model.__name__.removeprefix('SourceDye') in used}
        initializers = ['plugins.erp_base.initialize.load', 'plugins.erp_base.business_initialize.load']
        with (patch('system.management.commands.init_data.ENTITIES', entities),
              patch('plugins.erp_base.business_initialize.ENTITIES', entities),
              patch('application.plugins.INITIALIZERS', initializers)):
            for _ in range(2):
                call_command('init_data', stdout=StringIO())
        menu = Menu.objects.get(component_name='erp_process_swipe')
        self.assertTrue(menu.status and menu.visible)
        work = self.submit('06', 'start', machine='J28')
        seed_queries(self.cards)
        job, _, shift = self.cards['03']
        source('PCustomer').create(old_customer_id='LABEL-CUST', old_remarks='外厂标签备注')
        source('JobSheet', 'erp_production').filter(pk=job.pk).update(old_customer_id='LABEL-CUST')
        label_input = {'station': '03', 'job': job.pk, 'employee': self.employee.pk, 'shift': shift.pk,
                       'template': 'H122'}
        operator = get_user_model().objects.create_user(username='field-work-operator')
        operator.role.add(Role.objects.get(key='erp_production_operator'))
        self.client.force_authenticate(operator)
        self.assertEqual(self.ok(self.query('plan'))['total'], 1)
        self.assertEqual(self.ok(self.query('plan', mode='card'))['total'], 1)
        self.assertEqual(self.ok(self.query('plan', mode='main'))['total'], 1)
        self.assertEqual(self.ok(self.query('batch', job=self.cards['03'][0].pk))['total'], 2)
        self.assertEqual(self.ok(self.query('vehicle', vehicle='CAR-17'))['total'], 1)
        history = self.ok(self.client.get(ROOT + 'history/', {'station': '06'}))
        self.assertTrue(history['actions']['inspection'])
        self.assertFalse(history['actions']['shift-transfer'])
        inspection = self.action(work, mode='自检', issue='色差', description='复测色差')
        saved = self.ok(self.post('inspection', inspection))
        recovered = self.ok(self.client.get(ROOT + 'recover/', {
            'operation': 'inspection', 'request_id': inspection['request_id']}))
        self.assertEqual(recovered['result']['number'], saved['number'])
        preview = self.ok(self.client.get(ROOT + 'label/', label_input))['label']
        self.assertIn({'name': '备注', 'value': '外厂标签备注'}, preview['fields'])
        self.ok(self.post('label', {**label_input, 'copies': 3, 'request_id': str(uuid4())}))
        options = {'station': '06', 'kind': 'shift', 'work': work['id']}
        self.assertEqual(self.client.get(ROOT + 'field-options/', options).status_code, 403)
        self.assertEqual(self.post('shift-transfer', self.action(work)).status_code, 403)
