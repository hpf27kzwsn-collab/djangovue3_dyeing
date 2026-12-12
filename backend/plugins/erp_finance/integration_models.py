from django.db import models
from django.db.models import Q

from core.models import CoreModel

from .models import MONEY, QUANTITY, Account, AccountBook, Voucher


class VoucherRule(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    code = models.SlugField(max_length=40)
    name = models.CharField(max_length=64)
    enabled = models.BooleanField(default=True)

    class Meta:
        verbose_name = '生成凭证规则'
        constraints = [models.UniqueConstraint(fields=['book', 'code'], name='fin_rule_code')]


class VoucherRuleLine(CoreModel):
    rule = models.ForeignKey(VoucherRule, related_name='lines', on_delete=models.CASCADE)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    component = models.CharField(max_length=32)
    side = models.CharField(max_length=1, choices=[('D', '借'), ('C', '贷')])
    with_auxiliary = models.BooleanField(default=False)
    with_quantity = models.BooleanField(default=False)

    class Meta:
        verbose_name = '生成凭证规则分录'
        ordering = ['id']


class VoucherGenerationLog(CoreModel):
    inventory_line = models.ForeignKey('erp_finance.InventoryCostLine', null=True,
                                      related_name='generations', on_delete=models.PROTECT)
    voucher = models.ForeignKey(Voucher, related_name='generation_rows', on_delete=models.PROTECT)
    rule = models.ForeignKey(VoucherRule, on_delete=models.PROTECT)
    source_model = models.CharField(max_length=100, blank=True)
    source_pk = models.PositiveBigIntegerField(null=True)
    source_line_pk = models.PositiveBigIntegerField(null=True)
    source_number = models.CharField(max_length=80, blank=True)
    business_reference = models.CharField(max_length=100)
    idempotency_key = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True)
    allocated_amount = models.DecimalField(**MONEY)
    allocated_quantity = models.DecimalField(default=0, **QUANTITY)
    estimate_cleared = models.DecimalField(default=0, **MONEY)
    advance_amount = models.DecimalField(default=0, **MONEY)
    partner = models.CharField(max_length=40, blank=True)
    partner_item = models.ForeignKey('erp_finance.AuxItem', null=True, blank=True, on_delete=models.PROTECT,
                                     related_name='partner_logs')
    material = models.ForeignKey('erp_finance.AuxItem', null=True, blank=True, on_delete=models.PROTECT)
    # 仅保留本次取数涉及的原始字段，用于过账前比较。
    source_values = models.JSONField(default=dict, blank=True)
    matched = models.ForeignKey('self', null=True, related_name='allocations', on_delete=models.PROTECT)
    advance = models.ForeignKey('self', null=True, related_name='advance_uses', on_delete=models.PROTECT)

    class Meta:
        verbose_name = '凭证生成关联'
        constraints = [models.UniqueConstraint(fields=['idempotency_key'], condition=Q(is_active=True),
                                               name='fin_active_generation_key')]
        indexes = [models.Index(fields=['source_model', 'source_pk'], condition=Q(is_active=True),
                                name='fin_active_source_idx')]


class FinanceInvoice(CoreModel):
    class Direction(models.TextChoices):
        PURCHASE = 'purchase', '采购'
        SALE = 'sale', '销售'

    class Status(models.TextChoices):
        PENDING = 'pending', '待匹配'
        CONFIRMED = 'confirmed', '已确认'
        VOIDED = 'voided', '已作废'

    book = models.ForeignKey('erp_finance.AccountBook', on_delete=models.PROTECT)
    direction = models.CharField(max_length=12, choices=Direction)
    partner = models.ForeignKey('erp_finance.AuxItem', on_delete=models.PROTECT)
    invoice_code = models.CharField('发票代码', max_length=30, blank=True)
    number = models.CharField('发票号码', max_length=80)
    invoice_date = models.DateField('开票日期')
    currency = models.CharField(max_length=3)
    kind = models.CharField('票种', max_length=40, blank=True)
    medium = models.CharField('票据载体', max_length=12, blank=True)
    net = models.DecimalField('不含税金额', **MONEY)
    tax = models.DecimalField('票面税额', **MONEY)
    original = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='red_notes')
    status = models.CharField(max_length=12, choices=Status, default=Status.PENDING)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['book', 'direction', 'invoice_code', 'number'], condition=~Q(status='voided'),
                                    name='fin_invoice_active_number'),
        ]


class FinanceInvoiceAllocation(CoreModel):
    invoice = models.ForeignKey(FinanceInvoice, on_delete=models.PROTECT, related_name='allocations')
    source = models.ForeignKey(VoucherGenerationLog, on_delete=models.PROTECT, related_name='invoice_allocations', null=True)
    stock_source = models.ForeignKey('erp_finance.StockSource', on_delete=models.PROTECT,
                                     related_name='allocations', null=True)
    original = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='red_allocations')
    quantity = models.DecimalField('核销数量', **QUANTITY)
    unit = models.CharField('计价单位', max_length=16)
    net = models.DecimalField('不含税金额', **MONEY)
    tax = models.DecimalField('票面税额', **MONEY)
    variance_account = models.ForeignKey('erp_finance.Account', null=True, blank=True, on_delete=models.PROTECT)
    generated = models.ForeignKey(VoucherGenerationLog, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='invoice_source_allocations')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['invoice', 'source'], name='fin_invoice_source_line'),
            models.UniqueConstraint(fields=['invoice', 'stock_source'], name='fin_invoice_stock_line'),
            models.CheckConstraint(condition=(Q(source__isnull=False, stock_source__isnull=True) |
                                              Q(source__isnull=True, stock_source__isnull=False)),
                                   name='fin_invoice_one_source'),
        ]
