from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from core.responses import Pagination, success

from . import cashbook
from .actions import VOUCHER_DETAIL
from .models import MONEY, CashBankAccount, CashBankJournal, VoucherWord
from .serializers import ActionInput, VoucherList
from .views import FinanceView, MISSING, validated


class AccountInput(serializers.Serializer):
    account = serializers.IntegerField(min_value=1)
    bank_item = serializers.IntegerField(min_value=1, required=False)
    code = serializers.CharField(max_length=24)
    name = serializers.CharField(max_length=80)


class EntryInput(serializers.Serializer):
    cash_account = serializers.IntegerField(min_value=1)
    entry_date = serializers.DateField()
    summary = serializers.CharField(max_length=255)
    document_no = serializers.CharField(max_length=80, allow_blank=True, default='')
    debit = serializers.DecimalField(**MONEY, default=cashbook.ZERO)
    credit = serializers.DecimalField(**MONEY, default=cashbook.ZERO)


class EntryOutput(serializers.ModelSerializer):
    voucher = serializers.ReadOnlyField(source='voucher_line.voucher_id')
    voucher_status = serializers.ReadOnlyField(source='voucher_line.voucher.status')
    cash_name = serializers.CharField(source='cash_account.name', read_only=True)
    linked = serializers.SerializerMethodField()

    def get_linked(self, entry):
        return entry.voucher_line_id is not None

    def get_fields(self):
        fields = super().get_fields()
        if not self.context['show_voucher']:
            fields.pop('voucher')
        return fields

    class Meta:
        model = CashBankJournal
        fields = ['id', 'cash_account', 'cash_name', 'entry_date', 'summary', 'document_no', 'debit',
                  'credit', 'origin', 'linked', 'voucher', 'voucher_status']


class EntryFilter(serializers.Serializer):
    cash_account = serializers.IntegerField(min_value=1, required=False)
    unlinked = serializers.BooleanField(required=False)


class ImportInput(serializers.Serializer):
    cash_account = serializers.IntegerField(min_value=1)
    period = serializers.IntegerField(min_value=1)


class JournalVoucherInput(serializers.Serializer):
    voucher_word = serializers.IntegerField(min_value=1)
    account = serializers.IntegerField(min_value=1)
    aux_items = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=16, default=list)


def entry_output(request, entries, **kwargs):
    return EntryOutput(entries, context={'show_voucher': request.finance_grant.allows(VOUCHER_DETAIL)}, **kwargs)


class CashAccounts(FinanceView):
    def get(self, request):
        accounts = cashbook.accounts(self.book())
        if request.finance_grant.cash_ids is not None:
            accounts = accounts.filter(pk__in=request.finance_grant.cash_ids)
        return success(list(accounts.values(
            'id', 'code', 'name', 'account_id', 'account__is_bank', 'bank_item_id',
        )))

    def post(self, request):
        cash = cashbook.create_account(self.book().pk, validated(AccountInput, request.data), request.user)
        return success({'id': cash.pk})


class CashEntries(FinanceView):
    def get(self, request):
        data = validated(EntryFilter, request.query_params)
        rows = CashBankJournal.objects.filter(cash_account__book=self.book()).select_related(
            'cash_account', 'voucher_line__voucher',
        ).order_by('-entry_date', '-id')
        grant = request.finance_grant
        if grant.cash_ids is not None:
            rows = rows.filter(cash_account_id__in=grant.cash_ids)
        if data.get('cash_account'):
            grant.check_cash(data['cash_account'])
            rows = rows.filter(cash_account_id=data['cash_account'])
        if data.get('unlinked'):
            rows = rows.filter(voucher_line__isnull=True)
        page = Pagination()
        return page.get_paginated_response(entry_output(request, page.paginate_queryset(rows, request, view=self), many=True).data)

    def post(self, request):
        book = self.book()
        data = validated(EntryInput, request.data)
        get_object_or_404(CashBankAccount, pk=data['cash_account'], book=book)
        entry = cashbook.save_entry(book.pk, data, request.user, check_cash=request.finance_grant.check_cash)
        return success(entry_output(request, entry).data)


class CashEntry(FinanceView):
    def put(self, request, pk):
        book = self.book()
        data = validated(EntryInput, request.data)
        get_object_or_404(CashBankAccount, pk=data['cash_account'], book=book)
        get_object_or_404(CashBankJournal, pk=pk, cash_account__book=book)
        entry = cashbook.save_entry(book.pk, data, request.user, pk=pk, check_cash=request.finance_grant.check_cash)
        return success(entry_output(request, entry).data)

    def delete(self, request, pk):
        book = self.book()
        get_object_or_404(CashBankJournal, pk=pk, cash_account__book=book)
        cashbook.remove_entry(book.pk, pk, check_cash=request.finance_grant.check_cash)
        return success()


class CashEntryPdf(FinanceView):
    def get(self, request, pk):
        from plugins.erp_base.pdf_layout import pdf_response
        from .views import company_name

        book = self.book()
        entry = get_object_or_404(
            CashBankJournal.objects.select_related('cash_account'),
            pk=pk, cash_account__book=book, voucher_line__voucher__status='posted',
            voucher_line__voucher__voided_at__isnull=True,
        )
        request.finance_grant.check_cash(entry.cash_account_id)
        amount = entry.debit - entry.credit
        title = '收款凭据' if amount > 0 else '付款凭据'
        return pdf_response(title, [], [], download=True, header=[
            ('单位', company_name(book)), ('单据编号', entry.document_no), ('日期', entry.entry_date),
            ('资金账户', entry.cash_account.name),
            ('金额', f'{abs(amount):.2f} {book.currency}'), ('摘要', entry.summary),
        ])


class CashImport(FinanceView):
    def post(self, request):
        book = self.book()
        data = validated(ImportInput, request.data)
        request.finance_grant.check_cash(data['cash_account'])
        try:
            count = cashbook.import_ledger(book.pk, data['cash_account'], data['period'], request.user)
        except (CashBankAccount.DoesNotExist, *MISSING) as exc:
            raise ValidationError('资金账户或会计期间不属于本账套。') from exc
        return success({'created': count})


class CashVoucher(FinanceView):
    withdraw = False

    def post(self, request, pk):
        book = self.book()
        get_object_or_404(CashBankJournal, pk=pk, cash_account__book=book)
        if self.withdraw:
            data = validated(ActionInput, request.data)
            cashbook.withdraw_voucher(book.pk, pk, request.user, data['reason'], check_cash=request.finance_grant.check_cash)
            return success()
        data = validated(JournalVoucherInput, request.data)
        get_object_or_404(VoucherWord, book=book, pk=data['voucher_word'])
        voucher = cashbook.make_voucher(book.pk, pk, data, request.user, check_cash=request.finance_grant.check_cash)
        return success(VoucherList(voucher).data if request.finance_grant.allows(VOUCHER_DETAIL) else {'status': voucher.status})
