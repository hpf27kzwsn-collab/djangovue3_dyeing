from django.conf import settings
from django.db import models

from core.models import CoreModel
from plugins.erp_finance.models import MONEY


class OaBookConfig(CoreModel):
    book = models.OneToOneField('erp_finance.AccountBook', on_delete=models.PROTECT)
    loan_account = models.ForeignKey('erp_finance.Account', on_delete=models.PROTECT)


class OaExpenseType(CoreModel):
    book = models.ForeignKey('erp_finance.AccountBook', on_delete=models.PROTECT)
    code = models.SlugField(max_length=32)
    name = models.CharField(max_length=100)
    account = models.ForeignKey('erp_finance.Account', on_delete=models.PROTECT)
    require_dept = models.BooleanField(default=False)
    enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['book', 'code'], name='oa_expense_type_code')]


class OaDeptFinanceMap(CoreModel):
    book = models.ForeignKey('erp_finance.AccountBook', on_delete=models.PROTECT)
    dept = models.ForeignKey('system.Dept', on_delete=models.PROTECT)
    aux_item = models.ForeignKey('erp_finance.AuxItem', on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['book', 'dept'], name='oa_book_department')]


class OaEmployeeFinanceMap(CoreModel):
    book = models.ForeignKey('erp_finance.AccountBook', on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    aux_item = models.ForeignKey('erp_finance.AuxItem', on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['book', 'user'], name='oa_book_employee'),
            models.UniqueConstraint(fields=['book', 'aux_item'], name='oa_employee_account_item'),
        ]


class OaFinanceRequest(CoreModel):
    equipment_order = models.ForeignKey('erp_oa.EquipmentOrder', null=True, blank=True, on_delete=models.PROTECT)
    prepayment = models.BooleanField(default=False)
    travel_instance = models.ForeignKey('erp_oa.OaInstance', null=True, blank=True, on_delete=models.PROTECT,
                                        related_name='travel_expenses')
    instance = models.OneToOneField('erp_oa.OaInstance', on_delete=models.CASCADE, related_name='finance')
    book = models.ForeignKey('erp_finance.AccountBook', on_delete=models.PROTECT)
    partner = models.ForeignKey('erp_finance.AuxItem', null=True, blank=True, on_delete=models.PROTECT)
    amount = models.DecimalField(null=True, **MONEY)
    due_date = models.DateField(null=True)
    payee = models.CharField(max_length=100, blank=True)
    reference = models.CharField(max_length=100, blank=True)


class EquipmentPaymentAllocation(CoreModel):
    request = models.ForeignKey(OaFinanceRequest, on_delete=models.CASCADE, related_name='allocations')
    source = models.ForeignKey('erp_finance.VoucherGenerationLog', on_delete=models.PROTECT)
    amount = models.DecimalField(**MONEY)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['request', 'source'], name='oa_equipment_payment_source')]


class OaExpenseLine(CoreModel):
    request = models.ForeignKey(OaFinanceRequest, on_delete=models.CASCADE, related_name='lines')
    line_no = models.PositiveIntegerField()
    expense_type = models.ForeignKey(OaExpenseType, on_delete=models.PROTECT)
    dept = models.ForeignKey('system.Dept', null=True, on_delete=models.PROTECT)
    occur_date = models.DateField(null=True)
    amount = models.DecimalField(**MONEY)
    approved_amount = models.DecimalField(**MONEY)
    tax_amount = models.DecimalField(default=0, **MONEY)
    tax_account = models.ForeignKey('erp_finance.Account', null=True, on_delete=models.PROTECT)
    invoice_no = models.CharField(max_length=80, blank=True)
    invoice_active = models.BooleanField(default=False)
    summary = models.CharField(max_length=160, blank=True)

    class Meta:
        ordering = ['line_no', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['invoice_no'], condition=models.Q(invoice_active=True) & ~models.Q(invoice_no=''),
                                    name='oa_active_invoice_no'),
        ]


class OaLoanOffset(CoreModel):
    claim = models.ForeignKey(OaFinanceRequest, on_delete=models.CASCADE, related_name='offsets')
    loan = models.ForeignKey('erp_oa.OaInstance', on_delete=models.PROTECT, related_name='loan_offsets')
    amount = models.DecimalField(**MONEY)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['claim', 'loan'], name='oa_offset_loan')]


class OaPayment(CoreModel):
    instance = models.ForeignKey('erp_oa.OaInstance', on_delete=models.PROTECT, related_name='payments')
    book = models.ForeignKey('erp_finance.AccountBook', on_delete=models.PROTECT)
    cash_account = models.ForeignKey('erp_finance.CashBankAccount', null=True, on_delete=models.PROTECT)
    cash_journal = models.ForeignKey('erp_finance.CashBankJournal', null=True, on_delete=models.SET_NULL)
    voucher = models.ForeignKey('erp_finance.Voucher', on_delete=models.PROTECT, related_name='oa_payments')
    batch_no = models.CharField(max_length=80, blank=True)
    loan_line = models.ForeignKey('erp_finance.VoucherLine', null=True, blank=True, on_delete=models.PROTECT)
    paid_amount = models.DecimalField(**MONEY)
    paid_date = models.DateField()
    payer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    status = models.CharField(max_length=10, default='paid')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['instance'], condition=models.Q(status='paid'), name='oa_one_paid_instance'),
        ]
