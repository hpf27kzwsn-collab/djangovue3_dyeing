from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from plugins.erp_base.models import BusinessAction
from plugins.erp_base.process_swipe_menu import register, register_second_phase
from plugins.erp_base.source_execution_state import active
from system.models import Menu, Role, RoleMenuButtonPermission
from .test_process_swipe import ROOT, seed_workstation, source


class ProcessSwipeOperationsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = get_user_model().objects.create_superuser(username='swipe-phase-two', password=None)
        cls.employee, cls.cards = seed_workstation()
        cls.noon = timezone.make_aware(datetime(2026, 8, 15, 12))

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.actor)
        self.job, self.line, self.shift = self.cards['03']
        self.location = {'station': '03', 'employee': self.employee.pk, 'shift': self.shift.pk}

    def post(self, operation, values, elapsed=0):
        with patch('django.utils.timezone.now', return_value=self.noon + timedelta(minutes=elapsed)):
            return self.client.post(ROOT + operation + '/', values, format='json')

    def work(self, **options):
        response = self.post('submit', {**self.location, 'job': self.job.pk, 'process': self.line.pk,
            'action': 'once', 'rolls': '4', 'weight': '12.500', 'request_id': str(uuid4()), **options})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']['work']

    def test_attendance_pairs_one_clock_in_and_out_without_production(self):
        first = {**self.location, 'request_id': str(uuid4()), 'direction': 'in'}
        response = self.post('attendance', first)
        self.assertEqual(response.status_code, 200, response.data)
        start = response.data['data']['record']
        self.assertTrue(start['number'].startswith('WR'))
        self.assertIsNone(start['end'])
        self.assertTrue(self.post('attendance', first).data['data']['replayed'])
        self.assertEqual(self.post('attendance', {**first, 'request_id': str(uuid4())}).status_code, 400)
        last = self.post('attendance', {**first, 'request_id': str(uuid4()), 'direction': 'out'}, elapsed=90)
        self.assertEqual(last.status_code, 200, last.data)
        self.assertEqual(last.data['data']['record']['id'], start['id'])
        self.assertEqual(last.data['data']['record']['hours'], '1.50')
        self.assertEqual(source('WWorkRecord', 'erp_production').count(), 1)
        self.assertEqual(source('WWorkTime', 'erp_production').count(), 0)
        self.assertEqual(source('WProcess', 'erp_production').count(), 0)

    def test_out_closes_original_shift_even_after_midnight_and_shift_retirement(self):
        signed_in = {**self.location, 'request_id': str(uuid4()), 'direction': 'in'}
        opened = self.post('attendance', signed_in, elapsed=690).data['data']['record']
        replacement = source('PShift').create(old_shift_id='NEXT', old_station_id='03', old_name='交接班')
        source('PShiftEmp').create(old_shift_id='NEXT', old_emp_id=self.employee.old_emp_id)
        source('PShift').filter(pk=self.shift.pk).update(old_sheet_status=9)
        current = {**self.location, 'shift': replacement.pk}
        status = self.client.get(ROOT + 'attendance/', current).data['data']
        self.assertEqual(status['record'], opened)
        identified = {'station': '03', 'employee': self.employee.pk}
        self.assertEqual(self.client.get(ROOT + 'attendance/', identified).data['data']['record'], opened)
        payload = {**identified, 'request_id': str(uuid4()), 'direction': 'out'}
        response = self.post('attendance', payload, elapsed=750)
        self.assertEqual(response.status_code, 200, response.data)
        closed = response.data['data']['record']
        self.assertEqual((closed['id'], closed['shift'], closed['start'], closed['hours']),
                         (opened['id'], self.shift.old_shift_id, opened['start'], '1.00'))
        self.assertTrue(self.post('attendance', payload, elapsed=751).data['data']['replayed'])
        new_record = self.post('attendance', {**current, 'request_id': str(uuid4()), 'direction': 'in'},
                               elapsed=755).data['data']['record']
        self.assertEqual(new_record['shift'], 'NEXT')

    def test_multiple_open_attendance_records_need_manual_review(self):
        model = source('WWorkRecord', 'erp_production')
        for shift in (self.shift.old_shift_id, 'OTHER'):
            model.create(old_emp_id=self.employee.old_emp_id, old_shift_id=shift, old_start_time=self.noon)
        self.assertEqual(self.client.get(ROOT + 'attendance/', self.location).status_code, 400)
        result = self.post('attendance', {**self.location, 'request_id': str(uuid4()), 'direction': 'out'}, elapsed=90)
        self.assertEqual(result.status_code, 400)
        self.assertEqual(model.filter(old_end_time__isnull=True).count(), 2)

    def test_confirmed_team_is_used_for_new_report_only(self):
        member = source('PShiftEmp').get(old_emp_id=self.employee.old_emp_id, old_shift_id=self.shift.old_shift_id)
        other_shift = self.cards['06'][2]
        invalid = source('PShiftEmp').get(old_emp_id=self.employee.old_emp_id, old_shift_id=other_shift.old_shift_id)
        values = {**self.location, 'job': self.job.pk, 'process': self.line.pk,
                  'action': 'once', 'rolls': 4, 'request_id': str(uuid4())}
        self.assertEqual(self.post('submit', {**values, 'members': [invalid.pk]}).status_code, 400)
        self.work(members=[member.pk])
        records = source('JobShiftEmp', 'erp_production').all()
        self.assertEqual(list(records.values_list('old_emp_id', flat=True)), [self.employee.old_emp_id])
        self.assertEqual(source('PShiftEmp').filter(old_shift_id=self.shift.old_shift_id).count(), 2)

    def test_registration_and_print_preview_have_separate_records(self):
        source('PCustomer').create(old_customer_id='LABEL-CUST')
        source('JobSheet', 'erp_production').filter(pk=self.job.pk).update(old_customer_id='LABEL-CUST')
        data = {**self.location, 'job': self.job.pk}
        request = {**data, 'request_id': str(uuid4()), 'rolls': '5.25', 'weight': '14.20', 'remarks': '模拟登记'}
        result = self.post('registration', request)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertTrue(self.post('registration', request).data['data']['replayed'])
        register_row = source('JobSheetRegister', 'erp_production').get()
        self.assertTrue(register_row.old_sheet_series.startswith('JR'))
        self.assertEqual(register_row.old_weight_qty, Decimal('14.20'))
        response = self.client.get(ROOT + 'label/', {**data, 'template': 'H121'})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['data']['label']['qr'].startswith('data:image/svg+xml;base64,'))
        self.assertEqual(response.data['data']['label']['columns'], 3)
        for template, expected in {'H120': (102, 26, 3), 'H122': (102, 19, 3), 'R66-1': (83.8, 32, 1)}.items():
            with self.subTest(template=template):
                preview = self.client.get(ROOT + 'label/', {**data, 'template': template})
                self.assertEqual(preview.status_code, 200, preview.data)
                layout = preview.data['data']['label']
                self.assertEqual((layout['width'], layout['height'], layout['columns']), expected)
                self.assertIsNone(layout['qr'])
        self.assertEqual(source('SwipeLabelPrint', 'erp_warehouse').count(), 0)
        print_request = {**data, 'template': 'H121', 'copies': 3, 'request_id': str(uuid4())}
        printed = self.post('label', print_request)
        self.assertEqual(printed.status_code, 200, printed.data)
        self.assertEqual(printed.data['data']['state'], 'requested')
        self.assertTrue(self.post('label', print_request).data['data']['replayed'])
        printed_row = source('SwipeLabelPrint', 'erp_warehouse').get()
        self.assertEqual((printed_row.old_rpt_id, printed_row.old_print_number, printed_row.old_print_count),
                         ('H121', 3, 1))
        self.assertEqual(source('WProcess', 'erp_production').count(), 0)

    def test_h122_copies_the_customer_master_remark_into_each_print_request(self):
        notes = '请分批，勿混装。\n外箱贴客户标识'
        customer = source('PCustomer').create(old_customer_id='LABEL-CUST', old_remarks=notes)
        source('JobSheet', 'erp_production').filter(pk=self.job.pk).update(old_customer_id='LABEL-CUST')
        model = source('SwipeLabelPrint', 'erp_warehouse')
        params = {**self.location, 'job': self.job.pk, 'template': 'H122'}
        for expected in (notes, None):
            with self.subTest(remark=expected):
                source('PCustomer').filter(pk=customer.pk).update(old_remarks=expected)
                preview = self.client.get(ROOT + 'label/', params).data['data']['label']
                payload = {**params, 'copies': 3, 'request_id': str(uuid4())}
                result = self.post('label', payload)
                self.assertEqual(result.status_code, 200, result.data)
                data = result.data['data']
                remark = next(field['value'] for field in preview['fields'] if field['name'] == '备注')
                self.assertEqual(remark, expected)
                self.assertEqual(data['label']['fields'][:-1], preview['fields'][:-1])
                self.assertEqual(model.get(pk=data['id']).old_customer_remarks, expected)
                receipt = self.client.get(ROOT + 'recover/', {'operation': 'label', 'request_id': payload['request_id']})
                self.assertEqual(receipt.data['data']['result']['label'], data['label'])
        self.assertEqual(model.count(), 2)

    def test_correct_then_withdraw_persists_audits_and_updates_report_totals(self):
        work = self.work()
        adjust = {'station': '03', 'work': work['id'], 'revision': work['revision'], 'request_id': str(uuid4()),
                  'reason': '实称复核', 'rolls': '5', 'weight': '13'}
        corrected = self.post('correction', adjust, elapsed=1)
        self.assertEqual(corrected.status_code, 200, corrected.data)
        after = corrected.data['data']['work']
        self.assertEqual(after['id'], work['id'])
        self.assertEqual(after['weight'], '13.000')
        self.assertTrue(self.post('correction', adjust, elapsed=1).data['data']['replayed'])
        request = {'station': '03', 'work': work['id'], 'revision': work['revision'],
                   'request_id': str(uuid4()), 'reason': '误刷撤回'}
        self.assertEqual(self.post('withdrawal', request, elapsed=2).status_code, 409)
        result = self.post('withdrawal', {**request, 'revision': after['revision']}, elapsed=2)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertFalse(source('WProcess', 'erp_production').filter(pk=work['id']).exists())
        assignments = source('JobShiftEmp', 'erp_production')
        self.assertEqual(assignments.count(), 2)
        self.assertFalse(active(assignments.all()).exists())
        self.line.refresh_from_db()
        self.assertFalse(self.line.old_start_time)
        self.assertEqual(BusinessAction.objects.filter(action='swipe_quantity_correction', reason='实称复核').count(), 1)
        self.assertEqual(BusinessAction.objects.filter(action='shift_delete_requested').count(), 1)

    def test_dyeing_correction_keeps_machine_and_latest_report_can_be_withdrawn(self):
        job, line, shift = self.cards['06']
        common = {'station': '06', 'employee': self.employee.pk, 'shift': shift.pk,
                  'job': job.pk, 'process': line.pk, 'machine': 'J28'}
        begin = self.post('submit', {**common, 'action': 'start', 'request_id': str(uuid4())})
        self.assertEqual(begin.status_code, 200, begin.data)
        done = self.post('submit', {**common, 'action': 'finish', 'request_id': str(uuid4()),
                                    'rolls': '5', 'weight': '15'}, elapsed=10)
        self.assertEqual(done.status_code, 200, done.data)
        work = done.data['data']['work']
        change = self.post('correction', {'station': '06', 'work': work['id'], 'revision': work['revision'],
            'request_id': str(uuid4()), 'reason': '染色称重复核', 'rolls': '6', 'weight': '18'}, elapsed=11)
        self.assertEqual(change.status_code, 200, change.data)
        corrected = change.data['data']['work']
        self.assertEqual((corrected['machine'], corrected['weight']), ('J28', '18.000'))
        withdrawn = self.post('withdrawal', {'station': '06', 'work': corrected['id'], 'revision': corrected['revision'],
            'request_id': str(uuid4()), 'reason': '染色误刷'}, elapsed=12)
        self.assertEqual(withdrawn.status_code, 200, withdrawn.data)
        self.assertFalse(source('WProcess', 'erp_production').filter(pk=work['id']).exists())
        line.refresh_from_db()
        self.assertFalse(line.old_end_time)

    def test_registration_of_permissions_keeps_adjustments_with_supervisors(self):
        Menu.objects.get_or_create(component_name='erp_production', defaults={'name': '生产管理'})
        operator, _ = Role.objects.get_or_create(key='erp_production_operator', defaults={'name': '生产报工'})
        manager, _ = Role.objects.get_or_create(key='erp_production_manager', defaults={'name': '生产主管'})
        register()
        register_second_phase()
        permissions = RoleMenuButtonPermission.objects.filter(menu_button__menu__component_name='erp_process_swipe')
        self.assertTrue(permissions.filter(role=operator, menu_button__value='erp_process_swipe:attendance').exists())
        self.assertFalse(permissions.filter(role=operator, menu_button__value='erp_process_swipe:withdrawal').exists())
        self.assertTrue(permissions.filter(role=manager, menu_button__value='erp_process_swipe:withdrawal').exists())
