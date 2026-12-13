from decimal import Decimal
from datetime import timedelta
from uuid import uuid4

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from plugins.erp_base.models import ProcessSwipeReceipt
from plugins.erp_base.process_swipe_menu import register
from system.models import Menu, MenuButton, Role, RoleMenuButtonPermission


ROOT = '/api/plugins/erp/process-swipe/'


def source(name, app='erp_base'):
    return apps.get_model(app, 'SourceDye' + name).objects


def seed_workstation():
    employee = source('HEmployee').create(old_emp_id='SK001', old_name='测试操作员', old_rfid='000015')
    source('HEmployee').create(old_emp_id='SK002', old_name='测试班组员工', old_rfid='000016')
    source('PMachine').create(old_machine_id='J28', old_name='测试染缸', old_kind_name='DT-A', old_station_id='06')
    cards = {}
    for station, title, code, name in (('03', '装缸', 'GX04', '脱水'), ('06', '染色', 'GX07', '染色')):
        source('PFieldValid').create(old_field_type='Station', old_code=station, old_name=title)
        shift = source('PShift').create(old_shift_id=f'SK{station}', old_name=f'{title}测试班',
                                       old_class_id='03', old_station_id=station)
        for member in ('SK001', 'SK002'):
            source('PShiftEmp').create(old_shift_id=shift.old_shift_id, old_emp_id=member,
                                       old_machine_id='J28', old_post='操作', old_effi_rate=Decimal('0.5000'))
        source('PProcess').create(old_process_id=code, old_name=name, old_station_id=station,
                                  old_to_input_machine=station == '06', old_to_input_qty=True)
        number = 'TEST-SWIPE-' + station
        job = source('JobSheet', 'erp_production').create(old_sheet_series=number, old_sheet_no=number,
              old_bar_code='BAR-' + station, old_sheet_status=0, old_pre_rolls=10, old_pre_vat_qty=30)
        line = source('JobProcess', 'erp_production').create(source_parent_1=job, old_sheet_series=job.old_sheet_series,
              old_process_no=1, old_process_id=code, old_station_id=station, old_status='0')
        if station == '06':
            source('ProcessSchedule', 'erp_production').create(old_job_sheet_no=number, old_stereotypes_name='DT-A')
        cards[station] = (job, line, shift)
    return employee, cards


class ProcessSwipeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = get_user_model().objects.create_superuser(username='process-swipe-test', password=None)
        cls.employee, cls.cards = seed_workstation()

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.operator)

    def lookup(self, lookup, **params):
        return self.client.post(ROOT + 'workstation/', {'lookup': lookup, **params}, format='json')

    def payload(self, station, action, **values):
        job, step, shift = self.cards[station]
        return {'request_id': str(uuid4()), 'station': station, 'employee': self.employee.pk,
                'shift': shift.pk, 'job': job.pk, 'process': step.pk, 'action': action, **values}

    def save(self, payload):
        return self.client.post(ROOT + 'submit/', payload, format='json')

    def history(self, station):
        response = self.client.get(ROOT + 'history/', {'station': station, 'job': self.cards[station][0].pk})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def test_loading_save_retry_and_history_count_one_completed_report(self):
        self.assertEqual(self.lookup('employee', station='03', value='15').status_code, 400)
        identified = self.lookup('employee', station='03', value='000015')
        self.assertEqual(identified.data['data']['employee']['id'], self.employee.pk)
        payload = self.payload('03', 'once', rolls='4.125', weight='12.500')
        card = self.lookup('card', value='BAR-03', **{key: payload[key] for key in ('station', 'employee', 'shift')})
        self.assertEqual(card.data['data']['processes'][0]['action'], 'once')
        self.assertEqual(self.history('03')['total'], 0)
        first = self.save(payload)
        self.assertEqual(first.status_code, 200, first.data)
        replay = self.save(payload)
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertTrue(replay.data['data']['replayed'])
        self.assertEqual(replay.data['data']['work'], first.data['data']['work'])
        self.assertEqual(self.save({**payload, 'weight': '13'}).status_code, 409)
        self.assertEqual(self.save({**payload, 'request_id': str(uuid4())}).status_code, 400)
        self.assertEqual(ProcessSwipeReceipt.objects.count(), 1)
        self.assertEqual(source('WProcess', 'erp_production').count(), 1)
        self.assertEqual(source('JobShiftEmp', 'erp_production').count(), 2)
        self.assertEqual(self.history('03')['finished'], 1)
        self.assertEqual(self.history('03')['totals'], {'weight': Decimal('12.500'), 'rolls': Decimal('4.125')})
        now = timezone.now()
        filtered = self.client.get(ROOT + 'history/', {'station': '03', 'shift': payload['shift'],
            'start': (now - timedelta(minutes=1)).isoformat(), 'end': (now + timedelta(minutes=1)).isoformat()})
        self.assertEqual(filtered.status_code, 200, filtered.data)
        self.assertEqual(filtered.data['data']['finished'], 1)
        empty = self.client.get(ROOT + 'history/', {'station': '03',
            'start': (now - timedelta(days=2)).isoformat(), 'end': (now - timedelta(days=1)).isoformat()})
        self.assertEqual(empty.data['data']['finished'], 0)
        _, line, _ = self.cards['03']
        line.refresh_from_db()
        self.assertEqual(line.old_status, '1')
        self.assertIn(self.employee.old_name, line.old_wpworker or '')

    def test_receipt_is_read_only_and_bound_to_the_actor_and_operation(self):
        payload = self.payload('03', 'once', weight='12.5')
        params = {'request_id': payload['request_id'], 'operation': 'submit'}
        url = ROOT + 'recover/'
        self.assertEqual(self.client.get(url, params).data['data'], {'state': 'unknown'})
        self.assertFalse(ProcessSwipeReceipt.objects.exists())
        saved = self.save(payload).data['data']
        recovered = self.client.get(url, params).data['data']
        self.assertEqual(recovered, {'state': 'committed', 'result': {'work': saved['work'], 'action': 'once'}})
        self.assertEqual(self.client.get(url, {**params, 'operation': 'attendance'}).data['data'],
                         {'state': 'unknown'})
        another = get_user_model().objects.create_superuser(username='other-swipe-actor', password=None)
        self.client.force_authenticate(another)
        self.assertEqual(self.client.get(url, params).data['data'], {'state': 'unknown'})
        ordinary = get_user_model().objects.create_user(username='without-swipe-permission')
        self.client.force_authenticate(ordinary)
        self.assertEqual(self.client.get(url, params).status_code, 403)
        self.assertEqual(ProcessSwipeReceipt.objects.count(), 1)
        self.assertEqual(source('WProcess', 'erp_production').count(), 1)

    def test_lean_machine_list_matches_diagnostics_with_tied_reports_and_null_reprint(self):
        from plugins.erp_base.source_machine_choice import choices

        job, _, shift = self.cards['06']
        now = timezone.now()
        args = (job.old_sheet_no, shift.old_shift_id, self.employee.old_emp_id, 'GX07', now)
        reports = source('WProcess', 'erp_production')
        reports.create(old_station_id='06', old_machine_id='j28 ', old_start_time=now,
                       old_create_date=now, old_dye_state='1')
        reports.create(old_station_id='06', old_machine_id='J28', old_start_time=now,
                       old_create_date=now, old_dye_state='4')
        reports.create(old_station_id='06', old_machine_id='J99', old_start_time=now,
                       old_create_date=now, old_dye_state='5')
        common = {'station': '06', 'job': job.pk, 'process': self.cards['06'][1].pk,
                  'employee': self.employee.pk, 'shift': shift.pk}
        for expected in (['J28'], []):
            with self.subTest(expected=expected):
                self.assertEqual([row['MachineID'] for row in choices(*args)['rows']], expected)
                self.assertEqual(choices(*args, diagnostics=False)['rows'], expected)
                found = self.lookup('machines', **common)
                self.assertEqual([row['code'] for row in found.data['data']['machines']], expected)
            if expected:
                reports.create(old_station_id='06', old_machine_id=None, old_create_date=now,
                               old_dye_state='5', old_right_status=0)
        rejected = self.save(self.payload('06', 'start', machine='J28'))
        self.assertEqual(rejected.status_code, 400)
        self.assertIn('machine', rejected.data['data'])

    def test_dyeing_start_then_finish_updates_same_report_and_counts_only_finish(self):
        begin = self.payload('06', 'start', machine='J28')
        rejected = self.save({**begin, 'machine': 'unknown'})
        self.assertEqual(rejected.status_code, 400, rejected.data)
        self.assertFalse(ProcessSwipeReceipt.objects.filter(pk=begin['request_id']).exists())
        opened = self.save(begin)
        self.assertEqual(opened.status_code, 200, opened.data)
        work = opened.data['data']['work']
        self.assertIsNone(work['end'])
        self.assertEqual(self.history('06')['finished'], 0)
        _, line, _ = self.cards['06']
        line.refresh_from_db()
        self.assertEqual(line.old_status, '4')
        payload = self.payload('06', 'finish', machine='J28', rolls='8', weight='24')
        completed = self.save(payload)
        self.assertEqual(completed.status_code, 200, completed.data)
        self.assertEqual(completed.data['data']['work']['id'], work['id'])
        self.assertEqual(self.save(payload).data['data']['work'], completed.data['data']['work'])
        self.assertEqual(self.save(begin).data['data']['work'], work)
        self.assertEqual(source('WProcess', 'erp_production').count(), 1)
        self.assertEqual(source('JobShiftEmp', 'erp_production').count(), 2)
        line.refresh_from_db()
        self.assertEqual(line.old_status, '1')
        self.assertEqual(self.history('06')['totals']['weight'], Decimal('24'))

    def test_cross_station_and_request_from_another_user_are_rejected(self):
        payload = self.payload('03', 'once', rolls=1)
        wrong = {**payload, 'process': self.cards['06'][1].pk}
        self.assertEqual(self.save(wrong).status_code, 400)
        first = self.save(payload)
        self.assertEqual(first.status_code, 200, first.data)
        other = get_user_model().objects.create_superuser(username='process-swipe-other', password=None)
        self.client.force_authenticate(other)
        self.assertEqual(self.save(payload).status_code, 409)
        self.assertEqual(source('WProcess', 'erp_production').count(), 1)

    def test_menu_registration_is_repeatable_and_grants_only_workstation_roles(self):
        Menu.objects.get_or_create(component_name='erp_production', defaults={'name': '生产管理'})
        operator, _ = Role.objects.get_or_create(key='erp_production_operator', defaults={'name': '实际报工'})
        viewer, _ = Role.objects.get_or_create(key='erp_production_viewer', defaults={'name': '生产查询'})
        register(new_roles=[operator.key, viewer.key])
        register(new_roles=[operator.key, viewer.key])
        menu = Menu.objects.get(component_name='erp_process_swipe')
        self.assertEqual(menu.component, 'plugins/erp/ProcessSwipe')
        keys = ['erp_process_swipe:' + action for action in ('workstation','history','submit')]
        buttons = MenuButton.objects.filter(menu=menu, value__in=keys)
        self.assertCountEqual(buttons.values_list('value',flat=True), keys)
        grants = RoleMenuButtonPermission.objects.filter(menu_button__in=buttons)
        self.assertEqual(grants.filter(role=operator).count(), 3)
        self.assertFalse(grants.filter(role=viewer).exists())

    def test_repeated_sampling_and_shift(self):
        for action in ['start','handover','pause','resume','pause','resume','finish']:
            payload = self.payload('06',action,machine='J28')
            if action=='finish':
                payload['weight']='23'
            result=self.save(payload)
            self.assertEqual(result.status_code,200,result.data)
            self.assertEqual(self.save(payload).data['data']['work'],result.data['data']['work'])
        summary = self.kanban(True)['summary']
        self.assertEqual((summary['entered'], summary['completed'], summary['pause'], summary['weight']),
                         (1, 1, 2, 23))
        self.assertEqual(self.history('06')['finished'],1)
        self.assertEqual(self.history('06')['totals']['weight'],23)
        self.assertEqual(list(source('WProcess','erp_production').order_by('id').values_list('old_dye_state',flat=True)),list('1256563'))

    def vat_member(self,code):
        job=source('JobSheet','erp_production').create(old_sheet_series=code,old_sheet_no=code,old_sheet_status=0)
        step=source('JobProcess','erp_production').create(source_parent_1=job,old_sheet_series=code,
            old_process_no=1,old_station_id='06',old_process_id='GX07',old_status='0')
        source('ProcessSchedule','erp_production').create(old_job_sheet_no=code,old_stereotypes_name='DT-A')
        return dict(job=job.pk,process=step.pk)

    def kanban(self, daily=False, **filters):
        response = self.client.get('/api/plugins/kanban/' + ('daily/' if daily else 'board/'), filters)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def test_pending_sampling_allows_only_original_card_to_return(self):
        from plugins.erp_base.source_machine_choice import choices

        job, _, shift = self.cards['06']
        self.vat_member('SK-OTHER')
        for action in ('start', 'pause'):
            result = self.save(self.payload('06', action, machine='J28'))
            self.assertEqual(result.status_code, 200, result.data)
        report = result.data['data']['work']
        reports = source('WProcess', 'erp_production').filter(pk=report['id'])
        reports.update(old_right_status=0)
        args = (shift.old_shift_id, self.employee.old_emp_id, 'GX07', timezone.now())
        self.assertTrue(self.kanban(machine='J28')['detail']['approval_pending'])
        self.assertIn('J28', choices(job.old_sheet_no, *args, diagnostics=False)['rows'])
        self.assertNotIn('J28', choices('SK-OTHER', *args, diagnostics=False)['rows'])
        reports.update(old_right_status=1)
        self.assertFalse(self.kanban(machine='J28')['detail']['approval_pending'])
        self.assertIn('J28', choices('SK-OTHER', *args, diagnostics=False)['rows'])

    def test_vat_members_keep_actual_and_shared_machine(self):
        other,third=self.vat_member('SK-B'),self.vat_member('SK-C')
        data=self.payload('06','start',machine='J28',companions=[other])
        result=self.save(data)
        self.assertEqual(result.status_code,200,result.data)
        self.assertTrue(self.save(data).data['data']['replayed'])
        opened = self.kanban(machine='J28')['detail']
        self.assertEqual((opened['state'], opened['entered'], opened['wip'], len(opened['current'])),
                         ('running', 1, 1, 2))
        result=self.save(self.payload('06','finish',machine='J28',weight=60,total_weight=100,
            companions=[dict(other,weight=30)]))
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(Decimal(result.data['data']['remaining']),10)
        self.assertEqual(sum(Decimal(w['weight']) for w in result.data['data']['vat']),90)
        closed = self.kanban(True, view='exits', result='normal', machine='J28')
        self.assertEqual((closed['total'], closed['subtotal']['weight'], closed['summary']['completed']), (2, 90, 1))
        for row in closed['rows']:
            self.assertEqual(row['vat'], {'total': 100, 'allocated': 90, 'remaining': 10})
        from plugins.erp_kanban.queries import read_work
        events, _, _ = read_work(self.operator, timezone.now()+timedelta(seconds=1), ['J28'], set())
        for work in result.data['data']['vat']:
            self.assertEqual([e.state for e in events if e.id == work['id']], ['1','3'])
        self.assertEqual(self.save(self.payload('06','start',machine='J28',**third)).status_code,200)

    def test_vat_single_exit_keeps_other_member_busy(self):
        other,third=self.vat_member('SK-B'),self.vat_member('SK-C')
        self.assertEqual(self.save(self.payload('06','start',machine='J28',companions=[other])).status_code,200)
        self.assertEqual(self.save(self.payload('06','finish',machine='J28',weight=30,**other)).status_code,200)
        current = self.kanban(machine='J28')['detail']
        self.assertEqual((current['state'], current['wip'], current['completed'], current['weight']),
                         ('running', 1, 0, 30))
        self.assertEqual(self.save(self.payload('06','start',machine='J28',**third)).status_code,400)
        self.assertEqual(self.save(self.payload('06','finish',machine='J28',weight=60)).status_code,200)
        self.assertEqual(self.save(self.payload('06','start',machine='J28',**third)).status_code,200)

    def test_dye_partial_quantity_is_not_final(self):
        _,line,_=self.cards['06']
        for action,kg in [('start',None),('partial',12),('start',None),('finish',18)]:
            result=self.save(self.payload('06',action,machine='J28',weight=kg))
            self.assertEqual(result.status_code,200,result.data)
            line.refresh_from_db()
            self.assertEqual(line.old_status=='1',action=='finish')
        self.assertEqual(self.history('06')['totals']['weight'],30)
        exits = self.kanban(True, view='exits', machine='J28', result='normal')
        self.assertEqual(exits['subtotal']['weight'], 30)
        self.assertEqual([row['result'] for row in exits['rows']], ['最终完工', '分批'])
