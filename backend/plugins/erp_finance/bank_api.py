from django.db.models import Exists, OuterRef, Q
from django.db.models.functions import Right
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.parsers import MultiPartParser

from core.responses import Pagination, success
from system.serializers import validate_attachment_size

from . import bank_reconciliation as bank
from .cash_api import ImportInput, entry_output
from .finance_output import amount_text, excel
from .models import AccountingPeriod, BankStatement, CashBankAccount
from .views import FinanceView, period_options, validated


class StatementUpload(ImportInput):
    file = serializers.FileField(validators=[validate_attachment_size])
    replace = serializers.BooleanField(default=False)


class MatchInput(serializers.Serializer):
    journal = serializers.IntegerField(min_value=1)


class AdjustmentInput(serializers.Serializer):
    cash_account = serializers.IntegerField(min_value=1)
    cutoff = serializers.DateField()
    side = serializers.ChoiceField(choices=('bank', 'enterprise'), default='enterprise')


def selection(book, data, request):
    cash = bank.bank_account(book, data['cash_account'], request.finance_grant.check_cash)
    return cash, get_object_or_404(AccountingPeriod, book=book, pk=data['period'])


def statement_header(statement):
    return {'id': statement.pk, 'opening': amount_text(statement.opening), 'closing': amount_text(statement.closing),
            'currency': statement.currency, 'rows': statement.lines.count()}


def line_data(line):
    return {
        'id': line.pk, 'row_number': line.row_number, 'entry_date': line.entry_date,
        'number': line.number, 'document_no': line.document_no, 'summary': line.summary,
        'counterparty': line.counterparty, 'debit': amount_text(line.debit), 'credit': amount_text(line.credit),
        'status': 'matched' if line.valid_match else 'review' if line.matched_at else 'unmatched',
        'matched_date': line.matched_date,
    }


class BankStatements(FinanceView):
    parser_classes = [MultiPartParser]

    def get(self, request):
        book = self.book()
        if request.query_params.get('options') == '1':
            scope = request.finance_grant.cash_ids
            rows = CashBankAccount.objects.filter(book=book, account__is_bank=True).order_by('code')
            if scope is not None:
                rows = rows.filter(pk__in=scope)
            accounts = rows.annotate(bank_account_tail=Right('bank_account_number', 4)).values('id', 'code', 'name', 'bank_account_tail')
            return success({'accounts': list(accounts), 'periods': period_options(book),
                            'currency': book.currency})
        cash, period = selection(book, validated(ImportInput, request.query_params), request)
        statement = BankStatement.objects.filter(cash_account=cash, period=period, currency=book.currency).first()
        if statement is None:
            return success([], statement=None, total=0)
        rows = statement.lines.annotate(valid_match=Exists(bank.valid_pairs().filter(pk=OuterRef('pk')))).order_by('row_number')
        page = Pagination()
        result = [line_data(line) for line in page.paginate_queryset(rows, request, view=self)]
        response = page.get_paginated_response(result)
        response.data['statement'] = statement_header(statement)
        return response

    def post(self, request):
        data = validated(StatementUpload, request.data)
        cash, period = selection(self.book(), data, request)
        incoming = bank.read_statement(data['file'], cash, period)
        statement, action = bank.save_statement(cash, period, incoming, request.user, data['replace'])
        return success({**statement_header(statement), 'action': action})


class BankTemplate(FinanceView):
    def get(self, request):
        cash, period = selection(self.book(), validated(ImportInput, request.query_params), request)
        return excel('银行对账单导入模板.xlsx', [
            ('银行对账单', bank.META, [(cash.code, cash.book.currency, period.starts.isoformat()[:7], None, None), bank.COLUMNS]),
        ])


class BankCandidates(FinanceView):
    def get(self, request, pk):
        line = bank.bank_line(self.book(), pk, request.finance_grant.check_cash)
        rows = bank.candidates(line).select_related('cash_account', 'voucher_line__voucher')
        if search := request.query_params.get('search'):
            rows = rows.filter(Q(document_no__icontains=search) | Q(summary__icontains=search))
        page = Pagination()
        result = page.paginate_queryset(rows, request, view=self)
        response = page.get_paginated_response(entry_output(request, result, many=True).data)
        response.data['recommended'], response.data['match_basis'] = bank.recommend(line)
        response.data['matched'] = line.journal_id if line.journal_id and bank.valid_pairs().filter(pk=pk).exists() else None
        return response


class BankMatch(FinanceView):
    cancel = False

    def post(self, request, pk):
        journal = None if self.cancel else validated(MatchInput, request.data)['journal']
        bank.change_match(self.book(), pk, request.user, request.finance_grant.check_cash, journal)
        return success()


class BankRegisterJournal(FinanceView):
    def post(self, request, pk):
        entry = bank.register_journal(self.book(), pk, request.user, request.finance_grant.check_cash)
        return success(entry_output(request, entry).data)


def detail_rows(rows, side):
    for row in rows:
        yield (
            bank.SIDES[(2 if side == 'bank' else 0) + (row.net < 0)],
            row.entry_date, row.number if side == 'bank' else '',
            row.document_no, row.summary, row.counterparty if side == 'bank' else '', abs(row.net),
        )


class BankAdjustment(FinanceView):
    export = False

    def get(self, request):
        book = self.book()
        data = validated(AdjustmentInput, request.query_params)
        cash = bank.bank_account(book, data['cash_account'], request.finance_grant.check_cash)
        cutoff = data['cutoff']
        bank_rows, enterprise = bank.outstanding(cash, cutoff)
        summary = bank.adjustment(cash, cutoff, bank_rows, enterprise)
        columns = ('未达类型', '交易日期', '银行流水号', '业务单据号', '摘要', '对方', '金额')
        if self.export:
            header = [('账户', cash.code + ' ' + cash.name, book.currency), ('截止日期', cutoff, None),
                      *summary.pop('rows'), ('调节差额', summary['difference'], None)]
            if summary['warnings']:
                header.extend(('待核对', warning, None) for warning in summary['warnings'])
            return excel('银行存款余额调节表.xlsx', [
                ('余额调节', ('项目', '银行侧', '企业侧'), header),
                ('企业侧未达项', columns, detail_rows(enterprise.order_by('entry_date', 'pk').iterator(), 'enterprise')),
                ('银行侧未达项', columns, detail_rows(bank_rows.order_by('entry_date', 'pk').iterator(), 'bank')),
            ])
        side = data['side']
        rows = (bank_rows if side == 'bank' else enterprise).order_by('entry_date', 'pk')
        page = Pagination()
        result = page.paginate_queryset(rows, request, view=self)
        response = page.get_paginated_response([[amount_text(cell) for cell in row] for row in detail_rows(result, side)])
        response.data['adjustment'] = {**summary, 'difference': amount_text(summary['difference']),
                                       'rows': [[amount_text(cell) for cell in row] for row in summary['rows']]}
        response.data['columns'] = columns
        return response
