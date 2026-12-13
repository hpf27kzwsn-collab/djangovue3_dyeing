from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.http import Http404
from rest_framework.exceptions import PermissionDenied

from plugins.erp_oa import finance_bridge as bridge
from plugins.erp_oa.finance_models import OaBookConfig, OaEmployeeFinanceMap, OaExpenseType, OaPayment
from plugins.erp_oa.models import OaCategory, OaInstance, OaTemplate, OaTemplateVersion

from . import oa_adapter
from .models import Account, CashBankAccount, CashBankJournal, Voucher
from .test_generation import FinanceChainCase
from .tests import DAY


class PaymentTests(FinanceChainCase):
    def setUp(self):
        employee = self.partner('employee', 'STAFF')
        account = Account.objects.get(book=self.book, code='1221')
        account.aux_category_ids = [employee.category_id]
        account.save()
        OaBookConfig.objects.create(book=self.book, loan_account=account)
        OaEmployeeFinanceMap.objects.create(book=self.book, user=self.maker, aux_item=employee)
        self.expense = OaExpenseType.objects.create(book=self.book, code='office', name='办公用品',
            account=Account.objects.get(book=self.book, code='660201'))
        self.bank = CashBankAccount.objects.get(book=self.book, code='1002')
        self.data = dict(date=DAY.isoformat(), voucher_word=self.word.pk, cash_account=self.bank.pk)

    def approve(self, kind, number, **fields):
        template = OaTemplate.objects.create(code=number, name=kind, kind=OaTemplate.Kind.FINANCE, finance_kind=kind,
            category=OaCategory.objects.create(name=number))
        instance = OaInstance.objects.create(template=template, title=number, number=number, initiator=self.maker,
            version=OaTemplateVersion.objects.create(template=template, version=1))
        bridge.save_request(instance, dict(book=self.book.pk, **fields))
        bridge.submit(instance)
        instance.status = 'approved'
        bridge.finish(instance, 'approved', self.reviewer)
        instance.save()
        self.assertEqual(instance.pay_status, 'unpaid')
        self.assertFalse(instance.payments.exists())
        self.assertFalse(CashBankJournal.objects.filter(document_no=number).exists())
        return instance

    def claim(self, loan, total, offset):
        return self.approve('expense', 'EXP' + str(total),
            lines=[dict(expense_type=self.expense.pk, amount=total, occur_date=DAY.isoformat(), summary='办公')],
            offsets=[dict(loan=loan.pk, amount=offset)])

    def test_cash_difference_and_withdraw(self):
        loan = self.approve('loan', 'LOAN-A', amount=1000)
        visitor = get_user_model().objects.create(username='ordinary_applicant')
        with self.assertRaises(PermissionDenied):
            oa_adapter.preview(loan.pk, visitor, self.data)
        self.bank.account.enabled = False
        self.bank.account.save()
        with self.assertRaises(Http404):
            oa_adapter.pay(loan.pk, self.reviewer, self.data)
        self.bank.account.enabled = True
        self.bank.account.save()
        payment = oa_adapter.pay(loan.pk, self.reviewer, self.data)
        self.assertEqual(payment.cash_journal.credit, 1000)
        with self.assertRaises(ValidationError):
            oa_adapter.pay(loan.pk, self.reviewer, self.data)
        claim = self.claim(loan, 1300, 1000)
        self.assertEqual(oa_adapter.preview(claim.pk, self.reviewer, self.data)['actual'], 300)
        result = oa_adapter.pay(claim.pk, self.reviewer, self.data)
        self.assertEqual(result.voucher.status, Voucher.Status.DRAFT)
        self.assertEqual(result.cash_journal.credit, 300)
        self.assertEqual(bridge.balance(loan), 0)
        oa_adapter.withdraw(result.pk, self.reviewer, '更正报销')
        self.assertEqual(bridge.balance(loan), 1000)
        self.assertFalse(CashBankJournal.objects.filter(document_no=claim.number).exists())

    def test_repayment_changes_offset_and_zero_cash(self):
        loan = self.approve('loan', 'LOAN-B', amount=1000)
        oa_adapter.pay(loan.pk, self.reviewer, self.data)
        claim = self.claim(loan, 1000, 1000)
        self.assertEqual(oa_adapter.preview(claim.pk, self.reviewer, self.data)['actual'], 0)
        repayment = dict(self.data, amount=200, reference='REPAY-1')
        oa_adapter.repay(loan.pk, self.reviewer, repayment)
        with self.assertRaises(ValidationError):
            oa_adapter.repay(loan.pk, self.reviewer, repayment)
        with self.assertRaises(ValidationError):
            oa_adapter.pay(claim.pk, self.reviewer, self.data)
        self.assertFalse(OaPayment.objects.filter(instance=claim).exists())
        smaller = self.claim(loan, 800, 800)
        result = oa_adapter.pay(smaller.pk, self.reviewer, dict(self.data, cash_account=None))
        self.assertIsNone(result.cash_journal_id)
        self.assertEqual(result.paid_amount, 0)
        self.client.force_authenticate(self.reviewer)
        root='/api/plugins/oa/payments/'
        group=self.client.get(root,{'history':result.pk}).data['data']['groups'][0]
        self.assertEqual(group['items'][0]['action'],'冲借款')
        self.assertEqual(float(group['items'][0]['amount']),800)
        self.assertEqual(bridge.balance(loan), 0)
        self.assertEqual(CashBankJournal.objects.filter(cash_account=self.bank).count(), 2)

    def test_supplier_advance(self):
        order = self.approve('payment', 'PAY-A', amount=500, partner=self.supplier.pk)
        result = oa_adapter.pay(order.pk, self.reviewer, dict(self.data, advance=True))
        self.assertEqual(result.cash_journal.credit, 500)
        result.cash_journal.refresh_from_db()
        self.assertEqual(result.cash_journal.voucher_line.voucher_id, result.voucher_id)
        self.assertEqual(result.cash_journal.purpose, 'purchase_payment')

    def test_supplier_picker_history_survives_withdrawal(self):
        order=self.approve('payment','LOOKUP-OA',amount=500,partner=self.supplier.pk)
        self.client.force_authenticate(self.reviewer)
        root='/api/plugins/oa/payments/'
        url=root+str(order.pk)+'/options/'
        base=self.client.get(url,{'part':'form'})
        self.assertEqual(base.status_code,200)
        self.assertFalse(base.data['data'].get('targets'))
        options=self.client.get(url,{'part':'targets','page':1,'cash_account':self.bank.pk})
        self.assertEqual(options.status_code,200)
        self.assertEqual(options.data['data']['targets_total'],0)
        result=oa_adapter.pay(order.pk,self.reviewer,dict(self.data,advance=True))
        self.assertEqual(self.client.get(url,{'part':'targets'}).status_code,403)
        self.assertEqual(self.client.get(url,{'part':'form'}).status_code,403)
        from unittest.mock import patch
        with patch.object(bridge,'grant') as grant:
            grant.return_value.cash_ids=[]
            grant.return_value.allows.return_value=False
            query=self.client.get(root,{'status':'paid','search':order.number})
            self.assertEqual(query.data['data']['total'],0)
            self.assertEqual(self.client.get(root,{'history':result.pk}).status_code,404)
        def history():
            response=self.client.get(root,{'history':result.pk})
            self.assertEqual(response.status_code,200)
            return response.data['data']['groups'][0]
        self.assertEqual(float(history()['advance']),500)
        oa_adapter.withdraw(result.pk,self.reviewer,'核对历史')
        self.assertIn(history()['status'],['已撤销','已失效'])
