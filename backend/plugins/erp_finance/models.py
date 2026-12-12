from calendar import monthrange
from datetime import date
from uuid import uuid4

from django.db import models
from django.db.models import Q

from core.models import CoreModel


MONEY = {'max_digits': 18, 'decimal_places': 2}
QUANTITY = {'max_digits': 18, 'decimal_places': 6}


class AccountBook(CoreModel):
    code = models.CharField('账套代码', max_length=24, unique=True)
    name = models.CharField('名称', max_length=80)
    currency = models.CharField('本位币', max_length=3, default='CNY')
    opening_date = models.DateField('启用日期', null=True, blank=True)
    auto_voucher = models.BooleanField('自动制证', default=True)

    class Meta:
        verbose_name = '账套'


class AccountingPeriod(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    year = models.PositiveSmallIntegerField('年度')
    month = models.PositiveSmallIntegerField('月份')
    is_closed = models.BooleanField('已结账', default=False)
    inventory_closed = models.BooleanField('库存已关账', default=False)

    class Meta:
        verbose_name = '会计期间'
        constraints = [
            models.UniqueConstraint(fields=['book', 'year', 'month'], name='fin_period_key'),
            models.CheckConstraint(condition=Q(year__gte=1, year__lte=9999, month__gte=1, month__lte=12),
                                   name='fin_period_calendar'),
        ]

    @property
    def starts(self):
        return date(self.year, self.month, 1)

    @property
    def ends(self):
        return date(self.year, self.month, monthrange(self.year, self.month)[1])


class FinanceConfiguration(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    effective_date = models.DateField('生效月份')
    values = models.JSONField('会计配置')

    class Meta:
        indexes = [models.Index(fields=['book', '-effective_date', '-id'], name='fin_config_effective')]


class VoucherWord(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    name = models.CharField('凭证字', max_length=12)

    class Meta:
        verbose_name = '凭证字'
        constraints = [models.UniqueConstraint(fields=['book', 'name'], name='fin_word_key')]


class AuxCategory(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    code = models.SlugField('编码', max_length=24)
    name = models.CharField('名称', max_length=64)

    class Meta:
        verbose_name = '核算类别'
        constraints = [models.UniqueConstraint(fields=['book', 'code'], name='fin_aux_category_key')]


class MaterialArchive(models.TextChoices):
    FABRIC = 'fabric', '本厂规格'
    STUFF = 'stuff', '染化料'
    ARTICLE = 'article', '机物料'
    COOK = 'cook', '厨房用品'


class AuxItem(CoreModel):
    category = models.ForeignKey(AuxCategory, on_delete=models.PROTECT)
    code = models.CharField('编码', max_length=40)
    name = models.CharField('名称', max_length=100)
    enabled = models.BooleanField('启用', default=True)
    source_archive = models.CharField('所属档案', max_length=16, choices=MaterialArchive.choices, blank=True, default='')

    class Meta:
        verbose_name = '核算项目'
        constraints = [models.UniqueConstraint(fields=['category', 'source_archive', 'code'], name='fin_aux_item_archive_key')]


class Account(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    code = models.CharField('科目编码', max_length=24)
    name = models.CharField('科目名称', max_length=128)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='children')
    direction = models.CharField('余额方向', max_length=1, choices=[('D', '借'), ('C', '贷')])
    enabled = models.BooleanField('启用', default=True)
    is_cash = models.BooleanField('现金', default=False)
    is_bank = models.BooleanField('银行', default=False)
    is_quantity = models.BooleanField('数量核算', default=False)
    unit = models.CharField('计量单位', max_length=16, blank=True)
    aux_category_ids = models.JSONField('必填核算类别', default=list, blank=True)

    class Meta:
        verbose_name = '会计科目'
        ordering = ['code']
        constraints = [models.UniqueConstraint(fields=['book', 'code'], name='fin_account_key')]


class Voucher(CoreModel):
    class Status(models.TextChoices):
        DRAFT = 'draft', '草稿'
        AUDITED = 'audited', '已审核'
        POSTED = 'posted', '已过账'

    class Correction(models.TextChoices):
        RED = 'red', '红字冲销'
        SUPPLEMENT = 'supplement', '补充凭证'

    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    voucher_word = models.ForeignKey(VoucherWord, on_delete=models.PROTECT)
    draft_no = models.UUIDField(default=uuid4, editable=False, unique=True)
    voucher_no = models.PositiveIntegerField('正式凭证号', null=True, blank=True)
    voucher_date = models.DateField('凭证日期')
    summary = models.CharField('摘要', max_length=255)
    attachment_count = models.PositiveIntegerField('附件数', default=0)
    status = models.CharField('状态', max_length=8, choices=Status, default=Status.DRAFT)
    voided_at = models.DateTimeField('作废时间', null=True, blank=True)
    auditor = models.ForeignKey('system.Users', null=True, blank=True, related_name='+', on_delete=models.PROTECT)
    poster = models.ForeignKey('system.Users', null=True, blank=True, related_name='+', on_delete=models.PROTECT)
    audited_at = models.DateTimeField(null=True, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    is_readonly_source = models.BooleanField('业务生成只读', default=False)
    is_closing_pnl = models.BooleanField('损益结转', default=False)
    is_opening = models.BooleanField('期初导入', default=False)
    is_history_reference = models.BooleanField('历史核对凭证', default=False)
    valuation_run = models.ForeignKey('ValuationRun', null=True, related_name='vouchers', on_delete=models.PROTECT)
    correction = models.CharField(max_length=10, choices=Correction, blank=True)
    reversed_from = models.ForeignKey('self', null=True, blank=True, related_name='corrections', on_delete=models.PROTECT)

    class Meta:
        verbose_name = '凭证'
        constraints = [
            models.UniqueConstraint(fields=['book', 'period', 'voucher_word', 'voucher_no'],
                                    condition=Q(voucher_no__isnull=False), name='fin_voucher_number'),
            models.UniqueConstraint(fields=['reversed_from'], condition=Q(correction='red', voided_at__isnull=True),
                                    name='fin_one_active_red'),
            models.CheckConstraint(condition=Q(status__in=['draft', 'audited', 'posted']), name='fin_voucher_status'),
        ]
        indexes = [
            models.Index(fields=['book', 'period', 'status'], name='fin_voucher_period_status'),
            models.Index(fields=['book', 'voucher_date'], name='fin_voucher_date'),
        ]


class VoucherAttachment(CoreModel):
    voucher = models.ForeignKey(Voucher, related_name='attachments', on_delete=models.PROTECT)
    storage_key = models.CharField('存储键', max_length=100)
    name = models.CharField('原文件名', max_length=255)
    size = models.PositiveBigIntegerField('字节数')
    mime_type = models.CharField('媒体类型', max_length=128)

    class Meta:
        verbose_name = '凭证电子附件'
        ordering = ['id']


class VoucherLine(CoreModel):
    voucher = models.ForeignKey(Voucher, related_name='lines', on_delete=models.CASCADE)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    line_no = models.PositiveIntegerField('行号')
    summary = models.CharField('分录摘要', max_length=255)
    debit = models.DecimalField('借方', default=0, **MONEY)
    credit = models.DecimalField('贷方', default=0, **MONEY)
    currency = models.CharField('币别', max_length=3)
    original_amount = models.DecimalField('原币金额', **MONEY)
    exchange_rate = models.DecimalField('汇率', default=1, **QUANTITY)
    quantity = models.DecimalField('数量', default=0, **QUANTITY)
    unit = models.CharField('计量单位', max_length=16, blank=True)
    unit_price = models.DecimalField('单价', null=True, blank=True, **QUANTITY)
    aux_key = models.CharField('核算组合', max_length=200, blank=True)

    class Meta:
        verbose_name = '凭证分录'
        ordering = ['line_no']
        constraints = [
            models.UniqueConstraint(fields=['voucher', 'line_no'], name='fin_voucher_line_no'),
            models.CheckConstraint(condition=(Q(debit=0) & ~Q(credit=0)) | (Q(credit=0) & ~Q(debit=0)),
                                   name='fin_line_one_side'),
        ]


class VoucherLineAux(CoreModel):
    line = models.ForeignKey(VoucherLine, related_name='aux_links', on_delete=models.CASCADE)
    category = models.ForeignKey(AuxCategory, on_delete=models.PROTECT)
    item = models.ForeignKey(AuxItem, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)

    class Meta:
        verbose_name = '分录核算项目'
        constraints = [models.UniqueConstraint(fields=['line', 'category'], name='fin_line_aux_category')]


class AccountPeriodBalance(CoreModel):
    """存期间发生额；期初、期末和累计由发生额推导。"""

    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    currency = models.CharField(max_length=3)
    aux_key = models.CharField(max_length=200, blank=True)
    debit = models.DecimalField(default=0, **MONEY)
    credit = models.DecimalField(default=0, **MONEY)
    debit_quantity = models.DecimalField(default=0, **QUANTITY)
    credit_quantity = models.DecimalField(default=0, **QUANTITY)

    class Meta:
        verbose_name = '科目期间发生额'
        constraints = [models.UniqueConstraint(fields=['book', 'period', 'account', 'currency', 'aux_key'],
                                               name='fin_balance_key')]

class CashBankAccount(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    bank_item = models.ForeignKey(AuxItem, null=True, blank=True, on_delete=models.PROTECT)
    code = models.CharField('资金账户编码', max_length=24)
    name = models.CharField('资金账户名称', max_length=80)
    bank_account_number = models.CharField('实际银行账号', max_length=64, blank=True, null=True)
    bank_name = models.CharField('开户行', max_length=160, blank=True)
    bank_account_holder = models.CharField('户名', max_length=160, blank=True)

    class Meta:
        verbose_name = '资金账户'
        constraints = [
            models.UniqueConstraint(fields=['book', 'code'], name='fin_cash_account_code'),
            models.UniqueConstraint(fields=['book', 'account'], condition=Q(bank_item__isnull=True),
                                    name='fin_cash_account_default'),
            models.UniqueConstraint(fields=['book', 'account', 'bank_item'], condition=Q(bank_item__isnull=False),
                                    name='fin_cash_account_item'),
            models.UniqueConstraint(fields=['book', 'bank_account_number'],
                                    condition=Q(bank_account_number__isnull=False), name='fin_cash_bank_number'),
        ]


class CashBankJournal(CoreModel):
    class Origin(models.TextChoices):
        MANUAL = 'manual', '手工登账'
        LEDGER = 'ledger', '总账引入'

    cash_account = models.ForeignKey(CashBankAccount, on_delete=models.PROTECT, related_name='entries')
    voucher_line = models.OneToOneField(VoucherLine, null=True, blank=True, on_delete=models.PROTECT,
                                        related_name='cash_journal')
    entry_date = models.DateField('记账日期')
    document_no = models.CharField('单据编号', max_length=80, blank=True)
    summary = models.CharField('摘要', max_length=255)
    debit = models.DecimalField('借方金额', default=0, **MONEY)
    credit = models.DecimalField('贷方金额', default=0, **MONEY)
    origin = models.CharField('数据来源', max_length=8, choices=Origin, default=Origin.MANUAL)
    partner = models.ForeignKey(AuxItem, null=True, blank=True, on_delete=models.PROTECT)
    purpose = models.CharField('收付用途', max_length=24, blank=True)
    bank_source = models.CharField('银行流水来源', max_length=120, blank=True)

    class Meta:
        verbose_name = '资金日记账'
        indexes = [models.Index(fields=['cash_account', 'entry_date', 'id'], name='fin_cash_entry_date')]
        constraints = [
            models.CheckConstraint(condition=(Q(debit=0) & ~Q(credit=0)) | (Q(credit=0) & ~Q(debit=0)),
                                   name='fin_cash_one_side'),
            models.UniqueConstraint(fields=['cash_account', 'bank_source'], condition=~Q(bank_source=''),
                                    name='fin_cash_bank_source'),
        ]


class BankStatement(CoreModel):
    cash_account = models.ForeignKey(CashBankAccount, on_delete=models.PROTECT)
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    currency = models.CharField(max_length=3)
    opening = models.DecimalField(**MONEY)
    closing = models.DecimalField(**MONEY)
    fingerprint = models.CharField(max_length=64)

    class Meta:
        verbose_name = '银行对账单'
        constraints = [models.UniqueConstraint(fields=['cash_account', 'currency', 'period'], name='fin_bank_statement_key')]


class BankStatementLine(CoreModel):
    statement = models.ForeignKey(BankStatement, related_name='lines', on_delete=models.CASCADE)
    row_number = models.PositiveIntegerField()
    entry_date = models.DateField()
    number = models.CharField(max_length=80, blank=True)
    document_no = models.CharField(max_length=80, blank=True)
    summary = models.CharField(max_length=255, blank=True)
    counterparty = models.CharField(max_length=160, blank=True)
    debit = models.DecimalField(default=0, **MONEY)
    credit = models.DecimalField(default=0, **MONEY)
    journal = models.OneToOneField(CashBankJournal, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='bank_match')
    matched_by = models.ForeignKey('system.Users', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    matched_at = models.DateTimeField(null=True, blank=True)
    matched_date = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = '银行对账单明细'
        constraints = [
            models.UniqueConstraint(fields=['statement', 'row_number'], name='fin_bank_statement_row'),
            models.CheckConstraint(condition=(Q(debit__gt=0, credit=0) | Q(debit=0, credit__gt=0)),
                                   name='fin_bank_statement_side'),
        ]


class CashFlowAllocation(CoreModel):
    line = models.ForeignKey(VoucherLine, related_name='cash_flow_allocations', on_delete=models.CASCADE)
    project = models.CharField(max_length=24)
    amount = models.DecimalField(**MONEY)

    class Meta:
        verbose_name = '现金流量项目分配'
        constraints = [models.UniqueConstraint(fields=['line', 'project'], name='fin_cash_flow_line_project')]


class InventoryCostPeriod(CoreModel):
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    material = models.ForeignKey(AuxItem, on_delete=models.PROTECT)
    voucher = models.ForeignKey(Voucher, on_delete=models.PROTECT)
    available_quantity = models.DecimalField(**QUANTITY)
    available_amount = models.DecimalField(**MONEY)
    unit_price = models.DecimalField(**QUANTITY)
    issue_quantity = models.DecimalField(**QUANTITY)
    issue_amount = models.DecimalField(**MONEY)

    class Meta:
        verbose_name = '材料期间计价'
        constraints = [models.UniqueConstraint(fields=['period','account','material'], name='fin_inventory_cost_key')]


# Django 通过此模块发现与业务制证关联的模型。
from .integration_models import FinanceInvoice, FinanceInvoiceAllocation, VoucherGenerationLog, VoucherRule, VoucherRuleLine  # noqa: E402,F401


class PartnerBinding(CoreModel):
    item = models.ForeignKey(AuxItem, on_delete=models.PROTECT, related_name='business_bindings')
    master = models.ForeignKey('erp_base.SourceDyePCustomer', on_delete=models.PROTECT)
    source_code = models.CharField(max_length=40)
    effective_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    evidence = models.CharField(max_length=255)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['item', 'source_code', 'effective_date'],
                                               name='fin_partner_start')]


class MaterialPolicy(CoreModel):
    cost_by_batch = models.BooleanField(default=False)
    material = models.ForeignKey(AuxItem, on_delete=models.PROTECT)
    start = models.DateField()
    method = models.CharField(max_length=8, choices=[('lot', '按批次'), ('monthly', '月末一次加权')])
    variance_account = models.ForeignKey(Account, null=True, on_delete=models.PROTECT)
    evidence = models.CharField(max_length=255)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['material', 'start'], name='fin_material_method_month')]


class CostLot(CoreModel):
    """An opening position or a posted receipt, never a warehouse transfer."""
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    material = models.ForeignKey(AuxItem, on_delete=models.PROTECT)
    receipt = models.OneToOneField(VoucherGenerationLog, null=True, on_delete=models.PROTECT)
    source = models.CharField(max_length=150)
    day = models.DateField()
    location = models.CharField(max_length=150)
    quantity = models.DecimalField(**QUANTITY)
    amount = models.DecimalField(**MONEY)
    evidence = models.CharField(max_length=255)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['book', 'source'], name='fin_cost_origin')]


class LotMovement(CoreModel):
    lot = models.ForeignKey(CostLot, on_delete=models.PROTECT, related_name='moves')
    generation = models.ForeignKey(VoucherGenerationLog, null=True, on_delete=models.PROTECT, related_name='lot_moves')
    day = models.DateField()
    operation = models.CharField(max_length=180)
    origin = models.CharField(max_length=150, blank=True)
    destination = models.CharField(max_length=150, blank=True)
    quantity = models.DecimalField(**QUANTITY)
    amount = models.DecimalField(**MONEY)
    evidence = models.CharField(max_length=255)
    reversal = models.OneToOneField('self', null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['lot', 'operation', 'origin', 'destination'],
                                               name='fin_lot_flow')]


class ValuationRun(CoreModel):
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    policy = models.ForeignKey(MaterialPolicy, on_delete=models.PROTECT)
    snapshot = models.JSONField()
    fingerprint = models.CharField(max_length=64)
    confirmed = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['period', 'policy'], condition=Q(confirmed=True),
                                               name='fin_active_month_cost')]


class ValuationShare(CoreModel):
    run = models.ForeignKey(ValuationRun, on_delete=models.PROTECT, related_name='shares')
    movement = models.CharField(max_length=255)
    source = models.JSONField()
    quantity = models.DecimalField(**QUANTITY)
    amount = models.DecimalField(**MONEY)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['run', 'movement'], name='fin_run_share')]


class OpeningSource(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    reference = models.CharField(max_length=150)
    line = models.ForeignKey(VoucherLine, on_delete=models.PROTECT)
    generation = models.OneToOneField(VoucherGenerationLog, on_delete=models.PROTECT)
    evidence = models.CharField(max_length=255)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['book', 'reference'], name='fin_open_origin')]


class ReceiptDecision(CoreModel):
    book = models.ForeignKey(AccountBook, on_delete=models.PROTECT)
    head = models.ForeignKey('erp_warehouse.SourceDyeStuffIn', on_delete=models.PROTECT)
    kind = models.PositiveSmallIntegerField()
    nature = models.CharField(max_length=12, choices=[
        ('purchase', '自购入库'), ('opening', '期初承接'), ('transfer', '同货权调拨')])
    evidence = models.CharField(max_length=255)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['book', 'head'], name='fin_receipt_decision')]


from .inventory_models import (DispatchEvent, InventoryAdjustment, InventoryCostLine,  # noqa: E402,F401
                               InventoryCostRun, InventoryMode, StockSource)
