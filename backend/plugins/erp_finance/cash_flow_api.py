from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from core.responses import Pagination, success

from . import cash_flow as flows, posting
from .actions import VOUCHER_DETAIL
from .finance_output import amount_text, excel
from .models import MONEY, Account, AccountingPeriod
from .phase4_api import PeriodInput
from .statements import income_range
from .views import FinanceView, company_name, period_options, validated


TITLE = '现金流量表'


class CashFlowInput(PeriodInput):
    span = serializers.ChoiceField(choices=('month', 'quarter', 'ytd', 'year'), default='month')


class CashScope(serializers.Serializer):
    include = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=True)
    exclude = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=True)


class Allocation(serializers.Serializer):
    project = serializers.ChoiceField(choices=flows.PROJECTS)
    amount = serializers.DecimalField(**MONEY)

    def validate_amount(self, amount):
        if not amount:
            raise serializers.ValidationError('分配金额不能为零。')
        return amount


class Allocations(serializers.Serializer):
    allocations = Allocation(many=True, allow_empty=False, max_length=len(flows.PROJECTS))

    def validate_allocations(self, rows):
        amounts = {row['project']: row['amount'] for row in rows}
        if len(amounts) != len(rows):
            raise serializers.ValidationError('同一分录的现金流量项目不能重复。')
        return amounts


def requested_interval(book, request):
    data = validated(CashFlowInput, request.query_params)
    period = get_object_or_404(AccountingPeriod, book=book, pk=data['period'])
    interval = income_range(period.year, period.month, data['span'])
    return period, data['span'], interval


def coverage(book, interval):
    start, end = interval
    if book.opening_date and start < book.opening_date:
        return '未覆盖账套启用前的实际现金流水。'
    count = book.accountingperiod_set.filter(year=start.year, month__range=(start.month, end.month)).count()
    if count < end.month - start.month + 1:
        return '取数区间有月份缺少会计期间。'
    return None


def label(interval):
    return f'{interval[0]} 至 {interval[1]}' if interval else None


def statement(book, accounts, period, span, current):
    prior = income_range(period.year - 1, period.month, span) if period.year > 1 else None
    warnings = []
    comparison_details = None
    current_values, prior_values, current_check = {}, {}, None
    actual = (max(current[0], book.opening_date or current[0]), current[1])
    current_coverage = coverage(book, current)
    if current_coverage:
        warnings.append('本期' + current_coverage)
    if actual[0] <= actual[1]:
        current_values, issues, difference = flows.totals(book, accounts, *actual)
        current_check = {'balanced': not issues and not current_coverage and not difference, 'difference': difference,
                         'issues': dict(issues)}
    prior_coverage = coverage(book, prior) if prior else '缺少上年同期。'
    if prior_coverage:
        warnings.append('上年同期' + prior_coverage)
    else:
        prior_values, issues, difference = flows.totals(book, accounts, *prior)
        comparison_details = {'balanced': not issues and not difference, 'difference': difference, 'issues': dict(issues)}
    for text, check in (('本期', current_check), ('上年同期', comparison_details)):
        if check:
            warnings.extend(f'{text}{flows.REASONS[issue]} {count} 笔。' for issue, count in check['issues'].items())
            if check['difference']:
                warnings.append(f'{text}勾稽差额 {check["difference"]:.2f}。')
    return {
        'rows': [(key, text, current_values.get(key), prior_values.get(key)) for key, text in flows.layout()],
        'warnings': warnings, 'current': label(current), 'effective': label(actual) if current_values else None,
        'prior': label(prior), 'current_check': current_check, 'prior_check': comparison_details,
    }


class CashFlowReport(FinanceView):
    export = False

    def get(self, request):
        book = self.book()
        default, config = flows.account_scope(book)
        if not self.export and request.query_params.get('options') == '1':
            choices = Account.objects.filter(book=book, children__isnull=True).order_by('code').values('id', 'code', 'name')
            return success({'periods': period_options(book), 'projects': flows.PROJECTS, 'scope': config,
                            'accounts': list(choices), 'default_accounts': sorted(default), 'currency': book.currency})
        period, span, current = requested_interval(book, request)
        provisional = posting.earlier_reopening(book, period)
        if provisional and self.export:
            raise ValidationError('前期仍处于反月结状态，请重新月结后再导出。')
        result = statement(book, flows.selected_accounts(default, config), period, span, current)
        if provisional:
            result['warnings'].append('前期处于反月结状态，期初和同期取数待复核。')
            if result['current_check']:
                result['current_check']['balanced'] = False
        if self.export:
            return excel(TITLE + '.xlsx', [
                (TITLE, ('项目', '本期金额', '上年同期金额'), ((text, now, prior) for _, text, now, prior in result['rows'])),
                ('取数及勾稽', ('项目', '内容'), [
                    ('编制单位', company_name(book)), ('币别', book.currency), ('本期', result['current']),
                    ('实际取数', result['effective']), ('上年同期', result['prior']),
                    *[('待核对', message) for message in result['warnings']],
                ]),
            ])
        result['provisional_opening'] = provisional
        result['rows'] = [[amount_text(value) for value in row] for row in result['rows']]
        for key in ('current_check', 'prior_check'):
            if result[key]:
                result[key]['difference'] = amount_text(result[key]['difference'])
        return success(result)


class CashFlowScope(FinanceView):
    def put(self, request):
        return success(flows.save_scope(self.book(), validated(CashScope, request.data), request.user))


class CashFlowCheck(FinanceView):
    def get(self, request):
        book = self.book()
        _, _, interval = requested_interval(book, request)
        accounts = flows.selected_accounts(*flows.account_scope(book))
        start = max(interval[0], book.opening_date or interval[0])
        lines = flows.activity(flows.booked(book, accounts), start, interval[1]).order_by(
            'voucher__voucher_date', 'voucher_id', 'line_no',
        )
        page = Pagination()
        selected = list(page.paginate_queryset(lines.values_list('pk', 'voucher_id'), request, view=self))
        by_line = {}
        may_read_voucher = request.finance_grant.allows(VOUCHER_DETAIL)
        vouchers = flows.vouchers(book).filter(pk__in={voucher for _, voucher in selected})
        for voucher in vouchers:
            for line, splits, manual, issue in flows.classify(voucher, accounts, book.currency):
                by_line[line.pk] = {
                    'id': line.pk, 'voucher': voucher.pk if may_read_voucher else None,
                    'number': f'{voucher.voucher_word.name} {voucher.voucher_no}', 'date': voucher.voucher_date,
                    'account': f'{line.account.code} {line.account.name}', 'summary': line.summary or voucher.summary,
                    'amount': amount_text(flows.net(line)), 'currency': line.currency,
                    'status': 'review' if issue else 'confirmed' if manual else 'automatic',
                    'reason': flows.REASONS.get(issue),
                    'allocations': [{'project': key, 'amount': amount_text(value)} for key, value in splits.items()],
                }
        return page.get_paginated_response([by_line[line_id] for line_id, _ in selected if line_id in by_line])


class CashFlowConfirm(FinanceView):
    def put(self, request, pk):
        data = validated(Allocations, request.data)
        flows.confirm(self.book(), pk, data['allocations'], request.user)
        return success()
