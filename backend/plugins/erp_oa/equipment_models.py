from django.conf import settings
from django.db import models

from core.models import CoreModel
from plugins.erp_finance.models import MONEY


class EquipmentOrder(CoreModel):
    instance = models.OneToOneField('erp_oa.OaInstance', on_delete=models.CASCADE, related_name='equipment')
    book = models.ForeignKey('erp_finance.AccountBook', on_delete=models.PROTECT)
    supplier = models.ForeignKey('erp_finance.AuxItem', on_delete=models.PROTECT)
    department = models.ForeignKey('system.Dept', on_delete=models.PROTECT)
    contract = models.CharField(max_length=100, blank=True)
    expected = models.DateField(null=True)


class EquipmentLine(CoreModel):
    order = models.ForeignKey(EquipmentOrder, on_delete=models.CASCADE, related_name='lines')
    name = models.CharField(max_length=100)
    spec = models.CharField(max_length=100, blank=True)
    unit = models.CharField(max_length=16)
    quantity = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=18, decimal_places=4)
    tax = models.DecimalField(**MONEY)
    installation = models.BooleanField(default=False)

    class Meta:
        ordering = ['pk']


class EquipmentAcceptance(CoreModel):
    order = models.ForeignKey(EquipmentOrder, on_delete=models.PROTECT, related_name='acceptances')
    day = models.DateField()
    status = models.CharField(max_length=16, default='submitted')
    reason = models.CharField(max_length=255, blank=True)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    voucher = models.OneToOneField('erp_finance.Voucher', null=True, on_delete=models.PROTECT,
                                   related_name='equipment_acceptance')

    @property
    def number(self):
        return f'EQ-{self.pk:06d}'


class AcceptedEquipment(CoreModel):
    acceptance = models.ForeignKey(EquipmentAcceptance, on_delete=models.CASCADE, related_name='lines')
    line = models.ForeignKey(EquipmentLine, on_delete=models.PROTECT, related_name='receipts')
    received = models.PositiveIntegerField()
    quantity = models.PositiveIntegerField()
    amount = models.DecimalField(**MONEY)
    serial = models.CharField(max_length=255, blank=True)
    machine = models.ForeignKey('erp_base.SourceDyePMachine', null=True, on_delete=models.PROTECT)
    computer = models.ForeignKey('erp_base.SourceDyeITMANAGE', null=True, on_delete=models.PROTECT)
    account = models.ForeignKey('erp_finance.Account', null=True, on_delete=models.PROTECT)
    aux_items = models.ManyToManyField('erp_finance.AuxItem', blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['acceptance', 'line'], name='oa_equipment_receipt_line')]
