from .integration_models import VoucherRule, VoucherRuleLine
from .models import Account


# 科目映射只由账套规则提供；输入只确认事项、金额与证据。
RULES = {
    'delivery': ('客户交付确认收入', [
        ('1122', 'D', 'gross', True), ('600101', 'C', 'net'), ('22210107', 'C', 'tax'),
    ]),
    'stuff-in': ('染化料暂估入库', [('140302', 'D', 'net', True, True), ('220202', 'C', 'net', True)]),
    'article-in': ('机物料暂估入库', [('140303', 'D', 'net', True, True), ('220202', 'C', 'net', True)]),
    'fabric-in': ('自购坯布暂估入库', [('140301', 'D', 'net', True, True), ('220202', 'C', 'net', True)]),
    'repair-service': ('外修服务验收', [('510101', 'D', 'net'), ('220202', 'C', 'net', True)]),
    'invoice': ('采购到票', [
        ('220202', 'D', 'estimate', True), ('22210101', 'D', 'tax'),
        ('220201', 'C', 'gross', True),
    ]),
    'bank-receipt': ('已确认银行收款', [
        ('1002', 'D', 'gross'), ('1122', 'C', 'applied', True), ('2204', 'C', 'advance', True),
    ]),
    'cash-receipt': ('已确认现金收款', [
        ('1001', 'D', 'gross'), ('1122', 'C', 'applied', True), ('2204', 'C', 'advance', True),
    ]),
    'advance-apply': ('预收款转应收', [('2204', 'D', 'applied', True), ('1122', 'C', 'applied', True)]),
    'outwork': ('确认外协结算', [('500101', 'D', 'net'), ('22210101', 'D', 'tax'), ('220201', 'C', 'gross', True)]),
    'semi-outwork': ('确认半成品外协结算', [
        ('500101', 'D', 'net'), ('22210101', 'D', 'tax'), ('220201', 'C', 'gross', True),
    ]),
    'allowance': ('确认质量折让', [
        ('600101', 'D', 'net'), ('22210107', 'D', 'tax'), ('1122', 'C', 'gross', True),
    ]),
    'claim': ('质量赔付冲应收', [('6711', 'D', 'net'), ('1122', 'C', 'net', True)]),
    'claim-payment': ('质量赔付实付', [('6711', 'D', 'net'), ('1002', 'C', 'net')]),
    'deduction': ('确认质量扣款', [
        ('600101', 'D', 'net'), ('22210107', 'D', 'tax'), ('1122', 'C', 'gross', True),
    ]),
}

RECEIPTS = {'bank-receipt', 'cash-receipt'}
PAYABLES = {'invoice', 'outwork', 'semi-outwork'}
TRADE_MECHANISMS = {
    'sales-invoice': '销售发票调差及转税',
    'purchase-invoice-red': '采购红字发票',
    'bank-payment': '银行付款', 'cash-payment': '现金付款',
    'prepay-apply': '预付款转应付',
    'receipt-refund': '客户收款退回', 'payment-refund': '供应商付款退回',
    'purchase-return': '采购退货冲减暂估', 'delivery-return': '销售退货冲减应收',
    'delivery-cost': '成品出库成本结转',
    'delivery-dispatch': '发出商品', 'delivery-dispatch-return': '未售商品退库',
    'delivery-cost-return': '销售退回冲回成品成本',
}
STOCK_RECEIPTS = {'stuff-in', 'article-in', 'fabric-in'}
PURCHASE_ESTIMATES = STOCK_RECEIPTS | {'repair-service'}
QUALITY_AR = {'allowance', 'claim', 'deduction'}
QUALITY = QUALITY_AR | {'claim-payment'}


def init_rules(book):
    accounts = {row.code: row for row in Account.objects.filter(book=book)}
    for code, (name, templates) in RULES.items():
        rule, created = VoucherRule.objects.get_or_create(book=book, code=code, defaults={'name': name})
        if created:
            for account, side, component, *flags in templates:
                VoucherRuleLine.objects.create(
                    rule=rule, account=accounts[account], side=side, component=component,
                    with_auxiliary=flags[0] if flags else False,
                    with_quantity=len(flags) > 1 and flags[1],
                )
    for code, name in TRADE_MECHANISMS.items():
        VoucherRule.objects.get_or_create(book=book, code=code, defaults={'name': name})
