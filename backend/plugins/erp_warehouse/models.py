"""客户本地业务模型。"""
from django.db import models
from django.db.models import Q

from core.models import CoreModel

from .source_models import (
    SourceDboProdin1029,
    SourceDyeAProdRecord,
    SourceDyeArticleDeptApply,
    SourceDyeArticleDeptApplyDetail,
    SourceDyeArticleIn,
    SourceDyeArticleInDetail,
    SourceDyeArticleOut,
    SourceDyeArticleOutApply,
    SourceDyeArticleOutApplyDetail,
    SourceDyeArticleOutDetail,
    SourceDyeArticleStock,
    SourceDyeArticleStockAdjust,
    SourceDyeArticleStockAdjustDetail,
    SourceDyeArticleStockBook,
    SourceDyeCarryMaterial,
    SourceDyeCarryMaterialDetail,
    SourceDyeCookInDetail,
    SourceDyeDyeStuffOut,
    SourceDyeDyeStuffOutDetail,
    SourceDyeGrayBalance,
    SourceDyeGrayBalanceDetail,
    SourceDyeGrayIn,
    SourceDyeGrayInDefect,
    SourceDyeGrayInDetail,
    SourceDyeGrayInRecord,
    SourceDyeGrayMaterial,
    SourceDyeGrayMaterialDetail,
    SourceDyeGrayOut,
    SourceDyeGrayOutDetail,
    SourceDyeGrayOutRecord,
    SourceDyeGrayPostionUp,
    SourceDyeGrayRecord,
    SourceDyeGrayRecordCutLogs,
    SourceDyeGrayStock,
    SourceDyeGrayStockAdjust,
    SourceDyeGrayStockAdjustDetail,
    SourceDyeGrayStockAllot,
    SourceDyeGrayStockBook,
    SourceDyeGrayStockCheck,
    SourceDyeGrayStockSpecUp,
    SourceDyeGrayStockSpecUpDetail,
    SourceDyeGrayStorageAdjust,
    SourceDyeGrayStorageAdjustDetail,
    SourceDyeGrayStorageAdjustRecord,
    SourceDyeODMIn,
    SourceDyeODMInDetail,
    SourceDyeODMInRecord,
    SourceDyeODMOut,
    SourceDyeODMOutDetail,
    SourceDyeODMOutRecord,
    SourceDyeOtherIn,
    SourceDyeOtherInDetail,
    SourceDyeOutGoingBill,
    SourceDyeOutGoingBillDetail,
    SourceDyeOutPlan,
    SourceDyeOutPlanDetail,
    SourceDyePackQty,
    SourceDyePackQty1,
    SourceDyePackWorkQty,
    SourceDyePackWorkQty1,
    SourceDyePackWorkQtyDetail,
    SourceDyePackWorkSumQty,
    SourceDyeProdIn,
    SourceDyeProdInTo,
    SourceDyeProdInPDARecord,
    SourceDyeProdInPriceAtte,
    SourceDyeProdInPriceProcess,
    SourceDyeProdInRecord,
    SourceDyeProdLoading,
    SourceDyeProdLoadingDetail,
    SourceDyeProdOut,
    SourceDyeProdOutDetail,
    SourceDyeProdOutPDARecord,
    SourceDyeProdOutPriceAtte,
    SourceDyeProdOutPriceProcess,
    SourceDyeProdOutRecord,
    SourceDyeProdStock,
    SourceDyeProdStockAdjust,
    SourceDyeProdStockAdjustDetail,
    SourceDyeProdStockAllot,
    SourceDyeProdStockBook,
    SourceDyeProdStockCheck,
    SourceDyeProdStockCheckDetail,
    SourceDyeProdStorageAdjust,
    SourceDyeProdStorageAdjustDetail,
    SourceDyeProdStorageAdjustRecord,
    SourceDyeRecordYield,
    SourceDyeSemiAxisBook,
    SourceDyeSemiAxisRemain,
    SourceDyeSemiIn,
    SourceDyeSemiInDetail,
    SourceDyeSemiInRecord,
    SourceDyeSemiOut,
    SourceDyeSemiOutDetail,
    SourceDyeSemiOutRecord,
    SourceDyeSemiPostionUp,
    SourceDyeSemiStock,
    SourceDyeSemiStockAdjust,
    SourceDyeSemiStockAdjustDetail,
    SourceDyeSemiStockBook,
    SourceDyeSemiStockSpecUp,
    SourceDyeSemiStockSpecUpDetail,
    SourceDyeStuffStep,
    SourceDyeStuffAllot,
    SourceDyeStuffAllotDetail,
    SourceDyeStuffChange,
    SourceDyeStuffIn,
    SourceDyeStuffInDetail,
    SourceDyeStuffOut,
    SourceDyeStuffOutDetail,
    SourceDyeStuffStock,
    SourceDyeStuffStockAdjust,
    SourceDyeStuffStockAdjustDetail,
    SourceDyeStuffStockBook,
    SourceDyeSwipeLabelPrint,
    SourceDyeUrgentInStruct,
    SourceDyeUrgentInStructDetail,
    SourceDyeWareHouseProdCount,
    SourceDyeWeightTechInfo,
    SourceDyeWidthGramWeight,
)


class InventoryCount(CoreModel):
    class Kind(models.TextChoices):
        COUNT = 'count', '库存盘点'
        OPENING = 'opening', '切换期初'

    class Status(models.TextChoices):
        DRAFT = 'draft', '待复核'
        CONFIRMED = 'confirmed', '已复核'

    number = models.CharField('盘点单号', max_length=40, unique=True)
    kind = models.CharField('用途', max_length=8, choices=Kind)
    family = models.CharField('仓类', max_length=8)
    warehouse = models.CharField('仓库', max_length=10)
    baseline_at = models.DateTimeField('盘点基准时点')
    location = models.CharField('盘点库位', max_length=100, blank=True)
    material = models.CharField('盘点物料', max_length=60, blank=True)
    status = models.CharField('状态', max_length=9, choices=Status, default=Status.DRAFT)
    confirmed_by = models.ForeignKey('system.Users', null=True, on_delete=models.PROTECT, related_name='+')
    confirmed_at = models.DateTimeField('复核时点', null=True)

    class Meta:
        verbose_name = '库存盘点单'
        constraints = [
            models.UniqueConstraint(fields=['family', 'warehouse'], condition=Q(kind='opening', status='confirmed'),
                                    name='warehouse_confirmed_opening'),
        ]


class InventoryCountLine(models.Model):
    document = models.ForeignKey(InventoryCount, on_delete=models.CASCADE, related_name='lines')
    dimensions = models.JSONField('库存维度')
    book = models.JSONField('账面数量')
    actual = models.JSONField('实盘数量', default=dict)
    adopted = models.JSONField('复盘采用数量', default=dict)
    notes = models.CharField('备注', max_length=255, blank=True)

    class Meta:
        verbose_name = '库存盘点明细'
        ordering = ['pk']
