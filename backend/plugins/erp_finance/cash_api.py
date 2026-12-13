from django.db import transaction
from django.db.models.functions import Right
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from core.responses import Pagination, success

from . import cashbook, allocation_history
from .access import FinanceDenied
from .actions import VOUCHER_DETAIL
from .generation_api import GeneratedLinks, MatchInput
from .models import MONEY, CashBankAccount, CashBankJournal, VoucherWord
from .serializers import ActionInput, VoucherList
from .views import FinanceView, MISSING, validated


class AccountDetailsInput(serializers.Serializer):
    name = serializers.CharField(max_length=80)
    bank_account_number = serializers.CharField(max_length=64, allow_blank=True, required=False)
    bank_name = serializers.CharField(max_length=160, allow_blank=True, required=False)
    bank_account_holder = serializers.CharField(max_length=160, allow_blank=True, required=False)


class AccountInput(AccountDetailsInput):
    account = serializers.IntegerField(min_value=1)
    bank_item = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    code = serializers.CharField(max_length=24)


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
                  'credit', 'origin', 'linked', 'voucher', 'voucher_status', 'partner', 'purpose']


class EntryFilter(serializers.Serializer):
    cash_account = serializers.IntegerField(min_value=1, required=False)
    unlinked = serializers.BooleanField(required=False)


class ImportInput(serializers.Serializer):
    cash_account = serializers.IntegerField(min_value=1)
    period = serializers.IntegerField(min_value=1)


class JournalVoucherInput(serializers.Serializer):
    voucher_word = serializers.IntegerField(min_value=1)
    account = serializers.IntegerField(min_value=1, required=False)
    aux_items = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=16, default=list)
    purpose = serializers.ChoiceField(
        choices=('sales_receipt', 'purchase_payment', 'customer_refund', 'supplier_refund'), required=False,
    )
    partner = serializers.IntegerField(min_value=1, required=False)
    allocations = MatchInput(many=True, max_length=50, default=list)
    advance = serializers.BooleanField(default=False)


class PrepaymentInput(serializers.Serializer):
    reference = serializers.CharField(max_length=80)
    date = serializers.DateField()
    voucher_word = serializers.IntegerField(min_value=1)
    allocations = MatchInput(many=True, allow_empty=False, max_length=50)


def entry_output(request, entries, **kwargs):
    return EntryOutput(entries, context={'show_voucher': request.finance_grant.allows(VOUCHER_DETAIL)}, **kwargs)


class CashAccounts(FinanceView):
    def get(self, request):
        accounts = cashbook.accounts(self.book())
        if request.finance_grant.cash_ids is not None:
            accounts = accounts.filter(pk__in=request.finance_grant.cash_ids)
        return success(list(accounts.annotate(bank_account_tail=Right('bank_account_number', 4)).values(
            'id', 'code', 'name', 'account_id', 'account__is_bank', 'bank_item_id', 'bank_account_tail',
        )))

    def post(self, request):
        cash = cashbook.create_account(self.book().pk, validated(AccountInput, request.data), request.user)
        return success({'id': cash.pk})


class CashAccountDetail(FinanceView):
    def get(self, request, pk):
        request.finance_grant.check_cash(pk)
        cash = get_object_or_404(cashbook.accounts(self.book()), pk=pk)
        return success({
            'id': cash.pk, 'code': cash.code, 'account': cash.account_id, 'bank_item': cash.bank_item_id,
            'is_bank': cash.account.is_bank, 'name': cash.name, 'bank_account_number': cash.bank_account_number or '',
            'bank_name': cash.bank_name, 'bank_account_holder': cash.bank_account_holder,
        })

    def put(self, request, pk):
        request.finance_grant.check_cash(pk)
        book = self.book()
        get_object_or_404(CashBankAccount, book=book, pk=pk)
        cash = cashbook.edit_account(book.pk, pk, validated(AccountDetailsInput, request.data), request.user)
        return success({'id': cash.pk})


def cash_targets(view, request, valid, action='generate', entry=None):
    grant = request.finance_grant
    if not grant.allows('finance_cashbook:targets') or not grant.allows('finance_cashbook:' + action):
        raise FinanceDenied('当前角色没有此日记账的核销权限。')
    params = request.query_params
    if params.get('targets') not in valid or not (params.get('partner') or params.get('partner_item')):
        raise ValidationError('请按资金方向和往来单位查核销来源。')
    if entry:
        if (entry.purpose!='purchase_payment' or not entry.partner_id or entry.pk not in allocation_history.prepayments([entry])
                or str(entry.partner_id) != str(params.get('partner_item',entry.partner_id))
                or params.get('partner') and params['partner']!=entry.partner.code):
            raise ValidationError('原付款没有可抵预付余额或供应商不匹配。')
    reply = view.page(request, prepay=bool(entry), partner_id=entry.partner_id if entry else None,
                      refund=params['targets'] in ('supplier-advance','customer-advance'))
    fields = ('id', 'source', 'reference', 'open_amount', 'voucher_date')
    if params.get('picker')=='1':
        fields += ('partner_name','measure','original_amount','advance_amount','receipt_no','invoice_nos','material_name',
                   'material_code','job','line_no','rule','rule_code','status','selectable')
    reply.data['data'] = [{field: row[field] for field in fields} for row in reply.data['data']]
    return reply


class CashEntries(GeneratedLinks):
    def get(self, request):
        data = validated(EntryFilter, request.query_params)
        if request.query_params.get('targets'):
            cash = get_object_or_404(CashBankAccount, book=self.book(), pk=data.get('cash_account'))
            request.finance_grant.check_cash(cash.pk)
            return cash_targets(self, request, {'cash-receivable', 'supplier-advance', 'payable', 'customer-advance'})
        rows = CashBankJournal.objects.filter(cash_account__book=self.book()).select_related(
            'cash_account', 'voucher_line__voucher','partner',
        ).order_by('-entry_date', '-id')
        grant = request.finance_grant
        if grant.cash_ids is not None:
            rows = rows.filter(cash_account_id__in=grant.cash_ids)
        if data.get('cash_account'):
            grant.check_cash(data['cash_account'])
            rows = rows.filter(cash_account_id=data['cash_account'])
        if data.get('unlinked'):
            rows = rows.filter(voucher_line__isnull=True)
        if request.query_params.get('history'):
            entry = get_object_or_404(rows,pk=serializers.IntegerField(min_value=1).run_validation(request.query_params['history']))
            return success(allocation_history.history(self.book(),entry=entry,cash_ids=grant.cash_ids))
        page = Pagination()
        entries = page.paginate_queryset(rows, request, view=self)
        output = entry_output(request,entries,many=True).data
        if request.query_params.get('picker')=='1':
            balances = allocation_history.prepayments(entries) if grant.allows('finance_cashbook:prepay') else {}
            for item, entry in zip(output,entries):
                item.update(partner_name=entry.partner.name if entry.partner_id else '', advance_available=balances.get(entry.pk))
        return page.get_paginated_response(output)

    @transaction.atomic
    def post(self, request):
        book = self.book()
        grant = request.finance_grant
        data = validated(EntryInput, request.data)
        grant.check_cash(data['cash_account'])
        get_object_or_404(CashBankAccount, pk=data['cash_account'], book=book)
        voucher = None
        if 'voucher' in request.data:
            if not grant.allows('finance_cashbook:generate'):
                raise FinanceDenied('没有日记账制证权限。')
            book = cashbook.lock_book(book.pk)
            if not book.auto_voucher:
                raise ValidationError('已关闭联动制证，请只登记流水，之后单独制证。')
            voucher = validated(JournalVoucherInput, request.data['voucher'])
            get_object_or_404(VoucherWord, book=book, pk=voucher['voucher_word'])
            if data['document_no'] and CashBankJournal.objects.filter(
                    cash_account_id=data['cash_account'], document_no__iexact=data['document_no'],
                    entry_date=data['entry_date'], debit=data['debit'], credit=data['credit']).exists():
                raise ValidationError('该单号已有相同流水，请核对原记录并从日记账补制。')
        entry = cashbook.save_entry(book.pk, data, request.user, check_cash=grant.check_cash)
        if voucher:
            cashbook.make_voucher(book.pk, entry.pk, voucher, request.user, check_cash=grant.check_cash)
            entry.refresh_from_db()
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
            CashBankJournal.objects.select_related('cash_account', 'partner'),
            pk=pk, cash_account__book=book, voucher_line__voucher__status='posted',
            voucher_line__voucher__voided_at__isnull=True,
        )
        request.finance_grant.check_cash(entry.cash_account_id)
        amount = entry.debit - entry.credit
        title = '收款凭据' if amount > 0 else '付款凭据'
        return pdf_response(title, [], [], download=True, header=[
            ('单位', company_name(book)), ('单据编号', entry.document_no), ('日期', entry.entry_date),
            ('往来单位', entry.partner.name if entry.partner_id else None), ('资金账户', entry.cash_account.name),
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


class CashPrepayment(FinanceView):
    def post(self, request, pk):
        book = self.book()
        get_object_or_404(CashBankJournal, pk=pk, cash_account__book=book, purpose='purchase_payment',
                          voucher_line__voucher__status='posted')
        data = validated(PrepaymentInput, request.data)
        get_object_or_404(VoucherWord, book=book, pk=data['voucher_word'])
        voucher = cashbook.apply_prepayment(book.pk, pk, data, request.user, check_cash=request.finance_grant.check_cash)
        return success(VoucherList(voucher).data if request.finance_grant.allows(VOUCHER_DETAIL) else {'status': voucher.status})


class CashTargets(GeneratedLinks):
    def get(self, request, pk):
        grant = request.finance_grant
        entry = get_object_or_404(CashBankJournal, pk=pk, cash_account__book=self.book())
        grant.check_cash(entry.cash_account_id)
        valid = ({'cash-receivable', 'supplier-advance'} if entry.debit > 0 else {'payable', 'customer-advance'})
        if entry.voucher_line_id:
            return cash_targets(self, request, {'payable'}, 'prepay',entry)
        return cash_targets(self, request, valid)
