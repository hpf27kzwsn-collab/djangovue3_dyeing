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
