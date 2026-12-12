from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from core.responses import success

from . import generation, posting, trade_invoices
from .models import FinanceInvoice, MONEY, QUANTITY
from .views import FinanceView, validated


class InvoiceInput(serializers.Serializer):
    direction = serializers.ChoiceField(choices=FinanceInvoice.Direction.choices)
    partner = serializers.IntegerField(min_value=1)
    invoice_code = serializers.CharField(max_length=30, allow_blank=True, default='')
    number = serializers.CharField(max_length=80)
    invoice_date = serializers.DateField()
    kind = serializers.CharField(max_length=40, allow_blank=True, default='')
    medium = serializers.ChoiceField(choices=('electronic', 'paper'), allow_blank=True, default='')
    net = serializers.DecimalField(**MONEY)
    tax = serializers.DecimalField(**MONEY)
    original = serializers.IntegerField(min_value=1, required=False)


class AllocationInput(serializers.Serializer):
    source = serializers.IntegerField(min_value=1)
    unit = serializers.CharField(max_length=16)
    quantity = serializers.DecimalField(**QUANTITY)
    net = serializers.DecimalField(**MONEY)
    tax = serializers.DecimalField(**MONEY)
    variance_account = serializers.IntegerField(min_value=1, required=False)


class InvoiceConfirmInput(serializers.Serializer):
    voucher_word = serializers.IntegerField(min_value=1, required=False)
    allocations = AllocationInput(many=True, allow_empty=False, max_length=50)
    tax_treatment = serializers.ChoiceField(choices=('deductible', 'pending', 'cost'), required=False)


class InvoiceOutput(serializers.ModelSerializer):
    partner_code = serializers.CharField(source='partner.code')
    vouchers = serializers.SerializerMethodField()
    allocations = serializers.SerializerMethodField()

    class Meta:
        model = FinanceInvoice
        fields = ('id', 'direction', 'invoice_code', 'number', 'partner', 'partner_code', 'invoice_date', 'kind', 'medium',
                  'net', 'tax', 'currency', 'status', 'original', 'vouchers', 'allocations')

    def get_vouchers(self, invoice):
        return sorted({row.generated.voucher_id for row in invoice.allocations.all() if row.generated_id})

    def get_allocations(self, invoice):
        return [{'id': row.pk, 'source': row.source.business_reference, 'quantity': str(row.quantity),
                 'unit': row.unit, 'net': str(row.net), 'tax': str(row.tax)}
                for row in invoice.allocations.all()]


class Invoices(FinanceView):
    book_scope = True

    def get(self, request):
        rows = FinanceInvoice.objects.filter(book=self.book()).select_related('partner').prefetch_related(
            'allocations__source', 'allocations__generated',
        ).order_by('-id')
        if partner := request.query_params.get('partner'):
            rows = rows.filter(partner_id=partner)
        if number := request.query_params.get('number'):
            rows = rows.filter(number__icontains=number)
        return success(InvoiceOutput(rows[:100], many=True).data)

    def post(self, request):
        invoice = trade_invoices.register(self.book().pk, request.user, validated(InvoiceInput, request.data))
        return success(InvoiceOutput(invoice).data)


class InvoiceConfirm(FinanceView):
    book_scope = True

    def post(self, request, pk):
        book = self.book()
        get_object_or_404(FinanceInvoice, pk=pk, book=book)
        invoice = trade_invoices.confirm(book.pk, pk, request.user, validated(InvoiceConfirmInput, request.data))
        return success(InvoiceOutput(invoice).data)


class InvoiceVoid(FinanceView):
    book_scope = True

    @transaction.atomic
    def post(self, request, pk):
        book = posting.lock_book(self.book().pk)
        invoice = get_object_or_404(FinanceInvoice.objects.select_for_update(), pk=pk, book=book)
        if invoice.red_notes.exclude(status='voided').exists():
            raise serializers.ValidationError('请先处理关联红票。')
        vouchers = invoice.allocations.exclude(generated__isnull=True).values_list(
            'generated__voucher_id', 'generated__voucher__status').distinct()
        for voucher, status in vouchers:
            posted = status == 'posted'
            if posted and not request.finance_grant.allows('finance_generation:release'):
                raise PermissionDenied('需要冲销后重办权限。')
            generation.withdraw(book.pk, voucher, request.user, '撤销发票确认', invoice=invoice, after_red=posted)
        invoice.status = FinanceInvoice.Status.VOIDED
        invoice.modifier = request.user
        invoice.save(update_fields=['status', 'modifier', 'update_datetime'])
        return success(InvoiceOutput(invoice).data)
