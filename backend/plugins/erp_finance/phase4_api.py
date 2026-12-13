from decimal import Decimal
from io import BytesIO
from zipfile import BadZipFile

from django.core.cache import cache
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from rest_framework import serializers

from core.responses import Pagination, success

from . import period_end, phase4, reconciliation
from .models import MONEY, QUANTITY, Account, AccountingPeriod, AuxItem, Voucher, VoucherGenerationLog, VoucherWord
from .serializers import VoucherList
from .source_adapters import COST_SOURCES, ISSUE_RETURNS
from .views import FinanceView, MISSING, period_options, reference, validated


class PeriodInput(serializers.Serializer):
    period = serializers.IntegerField(min_value=1)


class VoucherInput(PeriodInput):
    voucher_word = serializers.IntegerField(min_value=1)


class ReopenInput(PeriodInput):
    reason = serializers.CharField(max_length=255)


AMOUNT_COLUMNS = ('prior_debit', 'prior_credit', 'ytd_debit', 'ytd_credit')
QUANTITY_COLUMNS = ('prior_debit_qty', 'prior_credit_qty', 'ytd_debit_qty', 'ytd_credit_qty')
OPENING_COLUMNS = dict(zip(
    ('account', 'aux_items', *AMOUNT_COLUMNS[:2], *QUANTITY_COLUMNS[:2], *AMOUNT_COLUMNS[2:], *QUANTITY_COLUMNS[2:]),
    ('科目编码', '核算项目ID', '上年年末借方', '上年年末贷方', '上年年末借方数量', '上年年末贷方数量',
     '切换前本年累计借方', '切换前本年累计贷方', '切换前本年累计借方数量', '切换前本年累计贷方数量'),
))


class OpeningRow(serializers.Serializer):
    account = serializers.IntegerField(min_value=1)
    aux_items = serializers.ListField(child=serializers.IntegerField(min_value=1), default=list, max_length=16)

    def get_fields(self):
        return {
            **super().get_fields(),
            **{key: serializers.DecimalField(**MONEY, default=Decimal('0.00')) for key in AMOUNT_COLUMNS},
            **{key: serializers.DecimalField(**QUANTITY, default=Decimal('0')) for key in QUANTITY_COLUMNS},
        }


class OpeningInput(VoucherInput):
    trial = serializers.BooleanField(default=True)
    ytd_profit_verified = serializers.BooleanField(default=False)
    rows = OpeningRow(many=True, allow_empty=False, max_length=3000)


class MovementMeasure(serializers.Serializer):
    basic_quantity = serializers.DecimalField(**QUANTITY, min_value=Decimal('0.000001'), required=False)
    measure_reference = serializers.CharField(max_length=100, required=False)


class BatchSelection(serializers.Serializer):
    lot = serializers.IntegerField(min_value=1)
    origin = serializers.CharField(max_length=150)
    quantity = serializers.DecimalField(**QUANTITY, min_value=Decimal('0.000001'))
    evidence = serializers.CharField(max_length=255)


class CostSource(MovementMeasure):
    lots = BatchSelection(many=True, required=False)
    mixed_location = serializers.CharField(max_length=150, required=False)
    mixed_evidence = serializers.CharField(max_length=240, required=False)
    kind = serializers.ChoiceField(choices=tuple(COST_SOURCES))
    id = serializers.IntegerField(min_value=1)


class CostInput(VoucherInput):
    sources = CostSource(many=True, allow_empty=False, max_length=500)
    material_item = serializers.IntegerField(min_value=1)
    department = serializers.IntegerField(min_value=1, required=False)
    unit = serializers.CharField(max_length=16, required=False)



class IssueReturnInput(VoucherInput, MovementMeasure):
    lots = BatchSelection(many=True, required=False)
    kind = serializers.ChoiceField(choices=tuple(ISSUE_RETURNS))
    source = serializers.IntegerField(min_value=1)
    issue = serializers.IntegerField(min_value=1)


class AdjustmentInput(VoucherInput):
    kind = serializers.ChoiceField(choices=('payroll', 'overhead', 'production-transfer'))
    reference = serializers.CharField(max_length=100)
    department = serializers.IntegerField(min_value=1, required=False)
    project = serializers.IntegerField(min_value=1, required=False)
    job = serializers.CharField(required=False, allow_blank=True)
    material_item = serializers.IntegerField(min_value=1, required=False)
    source_id = serializers.IntegerField(min_value=1, required=False)
    completion = serializers.IntegerField(min_value=1, required=False)
    processing = serializers.IntegerField(min_value=1, required=False)
    salary_kind = serializers.ChoiceField(choices=tuple(phase4.SALARY), required=False)
    source_account = serializers.IntegerField(min_value=1, required=False)
    destination = serializers.IntegerField(min_value=1, required=False)
    amount = serializers.DecimalField(**MONEY, min_value=Decimal('0.01'), required=False)


def read_opening(book, upload):
    if upload.size > 5 * 1024 * 1024:
        raise serializers.ValidationError('期初文件不能超过 5 MB。')
    try:
        workbook = load_workbook(upload, read_only=True, data_only=True)
    except (InvalidFileException, BadZipFile, ValueError, KeyError) as exc:
        raise serializers.ValidationError('请上传有效的 .xlsx 期初文件。') from exc
    try:
        rows = workbook.active.iter_rows(max_col=len(OPENING_COLUMNS), max_row=3002, values_only=True)
        if next(rows, ()) != tuple(OPENING_COLUMNS.values()):
            raise serializers.ValidationError('期初文件表头不匹配，请使用期初模板。')
        accounts = dict(Account.objects.filter(book=book, enabled=True).values_list('code', 'pk'))
        result = []
        for index, line in enumerate(rows, 2):
            if all(value is None for value in line):
                continue
            if index > 3001:
                raise serializers.ValidationError('期初模板最多填写 3000 行。')
            row = dict(zip(OPENING_COLUMNS, line))
            account = accounts.get(str(row['account']).strip())
            if account is None:
                raise serializers.ValidationError(f'第 {index} 行的科目编码无效。')
            items = str(row['aux_items'] or '').replace('，', ',')
            result.append({**{key: value for key, value in row.items() if value is not None},
                           'account': account, 'aux_items': [item.strip() for item in items.split(',') if item.strip()]})
        return result
    finally:
        workbook.close()


class PeriodStatus(FinanceView):
    def get(self, request):
        book = self.book()
        grant = request.finance_grant
        light = request.query_params.get('light') == '1'
        if request.query_params.get('options') == '1':
            if any(grant.allows(f'finance_period_end:{key}') for key in (
                'opening', 'profit', 'year-profit', 'cost', 'valuation', 'dispatch', 'issue-return', 'adjustment', 'cost-generate',
            )):
                if light:
                    words = [] if grant.cash_only() and not grant.allows('finance_cashbook:generate') else list(
                        VoucherWord.objects.filter(book=book).order_by('id').values('id', 'name'))
                    return success({'periods': period_options(book), 'words': words})
                data=reference(book, grant, params=request.query_params, request=request)
                if 'categories' in data:
                    data['families']=list(AuxItem.objects.filter(category_id__in=[x['id'] for x in data['categories']],enabled=True).order_by().values_list('category__code',flat=True).distinct())
                return success(data)
            return success({'periods': period_options(book), 'words': []})
        data = validated(PeriodInput, request.query_params)
        period = get_object_or_404(AccountingPeriod, book=book, pk=data['period'])
        applicable = not book.opening_date or period.starts >= book.opening_date
        check = grant.allows('finance_period_end:status') or grant.allows('finance_period_end:close')
        result = {
            'is_closed': period.is_closed, 'applicable': applicable, 'month': period.month, 'inventory_closed': period.inventory_closed,
            'opening_date': book.opening_date,
            'issues': None,
        }
        # 摘要仅供提示。重新进入页面时无法证明来源仍未发生变化，绝不用它授权月结。
        key = f'finance:period-check:{book.pk}:{period.pk}:{request.user.pk}'
        eligible = check and applicable and not period.is_closed
        if light:
            from .inventory_mode import resolve_mode
            current = resolve_mode(book,period.starts)
            result['monthly'] = bool(current)
            result['control_level'] = current.control_level if current else None
            result['last_check'] = cache.get(key) if eligible else None
            result['needs_check'] = eligible
        elif check:
            result['issues'] = period_end.pending_checks(book, period) if eligible else []
            if eligible and request.query_params.get('check') == '1':
                summary = {'at': timezone.now().isoformat(), 'count': len(result['issues'])}
                cache.set(key, summary, timeout=3600)
                result.update(last_check=summary, needs_check=False)
        return success(result)


class OpeningTemplate(FinanceView):
    def get(self, request):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '财务期初导入'
        sheet.append(list(OPENING_COLUMNS.values()))
        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        return FileResponse(output, as_attachment=True, filename='财务期初导入模板.xlsx')


class DifferenceInput(PeriodInput):
    module = serializers.ChoiceField(choices=reconciliation.MODULES)


class PeriodDifferences(FinanceView):
    def get(self, request):
        data = validated(DifferenceInput, request.query_params)
        book = self.book()
        period = get_object_or_404(AccountingPeriod, book=book, pk=data['period'])
        return success(reconciliation.differences(book, period, data['module'], request))


class IssueInput(PeriodInput):
    kind = serializers.ChoiceField(choices=('unposted', 'profit', 'estimates'))


class PeriodIssues(FinanceView):
    def get(self, request):
        data = validated(IssueInput, request.query_params)
        period = get_object_or_404(AccountingPeriod, book=self.book(), pk=data['period'])
        if data['kind'] == 'profit':
            rows = period_end.pnl_rows(period).values('account_id', 'account__code', 'account__name', 'currency', 'debit', 'credit')
        elif data['kind'] == 'estimates':
            rows = phase4.incomplete_estimates(VoucherGenerationLog.objects.filter(voucher__period=period)).order_by('pk').values(
                'voucher_id', 'business_reference', 'allocated_amount',
            )
        else:
            rows = Voucher.objects.filter(period=period, voided_at__isnull=True).exclude(status=Voucher.Status.POSTED).order_by('pk').values(
                'id', 'draft_no', 'voucher_no', 'voucher_date', 'summary', 'status',
            )
        page = Pagination()
        result = page.paginate_queryset(rows, request, view=self)
        for row in result:
            for key in ('debit', 'credit', 'allocated_amount'):
                if key in row:
                    row[key] = f'{row[key]:.2f}'
        return page.get_paginated_response(result)


class InventoryClose(PeriodInput):
    closed = serializers.BooleanField()
    reason = serializers.CharField(max_length=200)


class CloseInput(PeriodInput):
    digest = serializers.CharField(max_length=64, required=False)
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True)
    accepted = serializers.BooleanField(default=False)


class PeriodAction(FinanceView):
    action = ''
    serializers = {
        'inventory': InventoryClose,
        'opening': OpeningInput, 'cost': CostInput, 'profit': VoucherInput, 'year-profit': VoucherInput,
        'close': CloseInput, 'reopen': ReopenInput, 'adjustment': AdjustmentInput, 'issue-return': IssueReturnInput,
    }
    services = {
        'inventory': period_end.inventory,
        'opening': period_end.import_opening, 'cost': phase4.issue_cost,
        'profit': period_end.transfer_profit, 'year-profit': period_end.transfer_year_profit,
        'close': period_end.close, 'reopen': period_end.reopen,
        'adjustment': phase4.accounting_adjustment, 'issue-return': phase4.return_issue,
    }

    def post(self, request):
        book = self.book()
        raw = request.data
        if self.action == 'opening' and 'file' in request.FILES:
            raw = {'period': raw.get('period'), 'voucher_word': raw.get('voucher_word'),
                   'trial': raw.get('trial', True), 'ytd_profit_verified': raw.get('ytd_profit_verified', False),
                   'rows': read_opening(book, request.FILES['file'])}
        data = validated(self.serializers[self.action], raw)
        try:
            args = (book.pk, request.user, data)
            result = self.services[self.action](*args, request) if self.action in ('cost', 'adjustment', 'issue-return') else self.services[self.action](*args)
        except MISSING as exc:
            raise serializers.ValidationError('账套中找不到会计期间或凭证字。') from exc
        if self.action == 'opening':
            for key in ('prior', 'ytd'):
                result[key] = {side: format(amount, '.2f') for side, amount in result[key].items()}
            return success(result)
        if self.action == 'cost':
            rows = list(result.generation_rows.all())
            return success({'voucher': VoucherList(result).data,
                            'issue_amount': format(sum(row.allocated_amount for row in rows), '.2f'),
                            'issue_quantity': format(sum(row.allocated_quantity for row in rows), 'f'),
                            'issue_unit': rows[0].source_values['finance_measure']['account_unit']})
        if self.action in ('close', 'reopen', 'inventory'):
            return success({'id': result.pk, 'year': result.year, 'month': result.month})
        return success(VoucherList(result).data if result else None)
