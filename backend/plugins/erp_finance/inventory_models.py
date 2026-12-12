"""独立于凭证的实物来源、计价版本和开放期补差。"""
from django.db import models
from django.db.models import Q
from core.models import CoreModel
from .models import MONEY, QUANTITY, AccountingPeriod, AccountBook


class InventoryMode(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    start = models.DateField()
    enabled = models.BooleanField(default=True)
    control_level = models.CharField(max_length=12, default='warn')
    settings = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['book', 'start'], name='fin_inventory_start')]


class StockSource(CoreModel):
    """业务身份固定，ledger_pk 只用于定位当前仓库流水。"""
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    key = models.CharField(max_length=180)
    day = models.DateField()
    ledger = models.CharField(max_length=40, blank=True)
    ledger_pk = models.PositiveBigIntegerField(null=True)
    version = models.PositiveIntegerField(default=1)
    active = models.BooleanField(default=True)
    facts = models.JSONField()
    inputs = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['period', 'key'], name='fin_stock_source_key')]
        indexes = [models.Index(fields=['ledger', 'ledger_pk'], name='fin_stock_locator')]


class DispatchEvent(CoreModel):
    source = models.ForeignKey(StockSource, on_delete=models.PROTECT, related_name='events')
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    event = models.CharField(max_length=120)
    kind = models.CharField(max_length=16)
    day = models.DateField()
    quantity = models.DecimalField(**QUANTITY)
    original = models.ForeignKey('self', on_delete=models.PROTECT, null=True)
    active = models.BooleanField(default=True)
    evidence = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['source', 'event'], name='fin_ship_source_event')]


class InventoryCostRun(CoreModel):
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=16, default='trial')
    fingerprint = models.CharField(max_length=64)
    snapshot = models.JSONField(default=dict)
    confirmed_at = models.DateTimeField(null=True)
    confirmed_by = models.ForeignKey('system.Users', null=True, related_name='+', on_delete=models.PROTECT)
    closing = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['period', 'version'], name='fin_cost_version'),
            models.UniqueConstraint(fields=['period'], condition=Q(status='confirmed'), name='fin_confirmed_cost'),
        ]


class InventoryCostLine(CoreModel):
    run = models.ForeignKey(InventoryCostRun, related_name='lines', on_delete=models.PROTECT)
    source = models.ForeignKey(StockSource, null=True, on_delete=models.PROTECT)
    key = models.CharField(max_length=220)
    group_key = models.CharField(max_length=64)
    purpose = models.CharField(max_length=32)
    quantity = models.DecimalField(**QUANTITY)
    amount = models.DecimalField(null=True, **MONEY)
    basis = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['run', 'key'], name='fin_cost_line_key')]
        indexes = [models.Index(fields=['run', 'purpose', 'group_key'], name='fin_cost_group')]


class InventoryAdjustment(CoreModel):
    invoice = models.OneToOneField('erp_finance.FinanceInvoice', null=True, on_delete=models.PROTECT)
    targets = models.JSONField(default=dict)
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    original = models.ForeignKey(InventoryCostLine, related_name='adjustments', on_delete=models.PROTECT)
    reference = models.CharField(max_length=120)
    amount = models.DecimalField(**MONEY)
    distribution = models.JSONField()
    reason = models.CharField(max_length=255)
    reversal = models.OneToOneField('self', null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['original', 'reference'], name='fin_cost_adjust_ref')]
