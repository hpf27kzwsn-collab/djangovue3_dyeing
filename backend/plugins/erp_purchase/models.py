"""客户本地业务模型。"""
from django.db import models
from django.db.models import Q

from core.models import CoreModel
from .source_models import (
    SourceDyeArticlePurDetail,
    SourceDyeArticlePurMain,
    SourceDyeFabricPurDetail,
    SourceDyeFabricPurMain,
    SourceDyePurApplyDetail,
    SourceDyePurApplyMain,
    SourceDyePurDetail,
    SourceDyePurMain,
    SourceDyeStuffPurDetail,
    SourceDyeStuffPurMain,
)


ARCHIVES = [('fabric', '坯纱坯料'), ('stuff', '染化料'), ('article', '机物料及辅料'), ('cook', '厨房用品')]
PRICE_DIMENSIONS = ['archive_type', 'archive_id', 'currency', 'unit_group', 'effective_date']


class PurchasePrice(CoreModel):
    description = None
    supplier_id = models.CharField('供应商', max_length=10, null=True, blank=True)
    archive_type = models.CharField('物料档案', max_length=10, choices=ARCHIVES)
    archive_id = models.PositiveBigIntegerField('档案记录')
    currency = models.CharField('币别', max_length=10, default='CNY')
    quote_unit = models.CharField('报价单位', max_length=20)
    unit_group = models.CharField('计价组', max_length=20, editable=False)
    price = models.DecimalField('报价单价', max_digits=18, decimal_places=6)
    effective_date = models.DateField('生效日期')
    expires_on = models.DateField('失效日期', null=True, blank=True, help_text='自本日起停用')

    class Meta:
        verbose_name = verbose_name_plural = '采购价格'
        ordering = ['-effective_date', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['supplier_id', *PRICE_DIMENSIONS],
                                    condition=Q(supplier_id__isnull=False), name='purchase_quote_supplier_day'),
            models.UniqueConstraint(fields=PRICE_DIMENSIONS,
                                    condition=Q(supplier_id__isnull=True), name='purchase_quote_walkin_day'),
            models.CheckConstraint(condition=Q(price__gte=0), name='purchase_quote_nonnegative'),
            models.CheckConstraint(condition=Q(expires_on__isnull=True) | Q(expires_on__gt=models.F('effective_date')),
                                   name='purchase_quote_date_order'),
        ]


class PurchaseLinePricing(models.Model):
    source_model = models.CharField(max_length=80)
    source_line_id = models.PositiveBigIntegerField()
    purchase_price = models.ForeignKey(PurchasePrice, null=True, blank=True, on_delete=models.PROTECT,
                                       related_name='purchase_lines')
    pricing_unit = models.CharField(max_length=20, blank=True)
    pricing_quantity_field = models.CharField(max_length=20, blank=True)
    quote_units_per_pricing_unit = models.DecimalField(max_digits=18, decimal_places=9, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['source_model', 'source_line_id'], name='purchase_line_pricing_origin'),
        ]
