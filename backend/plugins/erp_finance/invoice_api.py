from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from core.responses import success

from . import generation, posting, trade_invoices
from .models import FinanceInvoice, FinanceInvoiceAllocation, MONEY, QUANTITY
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
    source = serializers.IntegerField(min_value=1, required=False)
    stock_source = serializers.IntegerField(min_value=1, required=False)
    version = serializers.IntegerField(min_value=1, required=False)
    unit = serializers.CharField(max_length=16)
    quantity = serializers.DecimalField(**QUANTITY)
    net = serializers.DecimalField(**MONEY)
    tax = serializers.DecimalField(**MONEY)
    variance_account = serializers.IntegerField(min_value=1, required=False)

    def validate(self, data):
        if ('source' in data) == ('stock_source' in data):
            raise serializers.ValidationError('请选择凭证或库存明细之一。')
        return data


class InvoiceConfirmInput(serializers.Serializer):
    allocations = AllocationInput(many=True, allow_empty=False, max_length=50)
    tax_treatment = serializers.ChoiceField(choices=('deductible', 'pending', 'cost'), required=False)


class InvoiceOutput(serializers.ModelSerializer):
    original_stock = serializers.BooleanField(read_only=True)
    partner_code = serializers.CharField(source='partner.code')
    vouchers = serializers.SerializerMethodField()
    allocations = serializers.SerializerMethodField()

    class Meta:
        model = FinanceInvoice
        fields = ('id', 'direction', 'invoice_code', 'number', 'partner', 'partner_code', 'invoice_date', 'kind', 'medium',
                  'net', 'tax', 'currency', 'status', 'original', 'original_stock', 'vouchers', 'allocations')

    def get_vouchers(self, invoice):
        result={row.generated.voucher_id for row in invoice.allocations.all() if row.generated_id}
        result.update(self.context.get('monthly',{}).get(invoice.pk,()))
        return sorted(result)

    def get_allocations(self, invoice):
        return [{'id': row.pk, 'source': (row.source.business_reference if row.source_id else
                 row.stock_source.facts.get('series') or row.stock_source.key), 'quantity': str(row.quantity),
                 'stock_source':row.stock_source_id,
                 'unit': row.unit, 'net': str(row.net), 'tax': str(row.tax)}
                for row in invoice.allocations.all()]


class Invoices(FinanceView):
    def get(self, request):
        if request.query_params.get('receipts'):
            from .inventory_matching import candidates
            invoice = get_object_or_404(FinanceInvoice,book=self.book(),pk=request.query_params['receipts'])
            return success(candidates(invoice,request.query_params.get('search','')))
        from django.db.models import Exists, OuterRef
        rows = FinanceInvoice.objects.filter(book=self.book()).annotate(
            original_stock=Exists(FinanceInvoiceAllocation.objects.filter(
                invoice_id=OuterRef('original_id'), stock_source__isnull=False))
        ).select_related('partner').prefetch_related(
            'allocations__source', 'allocations__generated', 'allocations__stock_source',
        ).order_by('-id')
        if number := request.query_params.get('number'):
            rows = rows.filter(number__icontains=number)
        from collections import defaultdict
        from .models import VoucherGenerationLog
        rows=list(rows[:100])
        source_ids={a.stock_source_id for inv in rows for a in inv.allocations.all() if a.stock_source_id}
        monthly=defaultdict(set)
        if source_ids:
            from django.db.models import Q
            payments=VoucherGenerationLog.objects.filter(voucher__book=self.book(),is_active=True,
                inventory_line__isnull=False).filter(Q(inventory_line__source_id__in=source_ids)|
                    Q(inventory_line__basis__invoice__in=[inv.pk for inv in rows]))
            affected={a.pk:inv.pk for inv in rows for a in inv.allocations.all()}
            for voucher,basis in payments.values_list('voucher_id','inventory_line__basis'):
                if basis.get('kind')=='settle':
                    monthly[basis['invoice']].add(voucher)
                elif basis.get('kind')=='purchase':
                    for allocation,*_ in basis.get('invoices',[]):
                        if allocation in affected:
                            monthly[affected[allocation]].add(voucher)
        return success(InvoiceOutput(rows,many=True,context={'monthly':monthly}).data)

    def post(self, request):
        invoice = trade_invoices.register(self.book().pk, request.user, validated(InvoiceInput, request.data))
        return success(InvoiceOutput(invoice).data)


class InvoiceConfirm(FinanceView):
    def post(self, request, pk):
        book = self.book()
        if request.data.get('receipts') is True:
            from .inventory_matching import candidates
            with transaction.atomic():
                posting.lock_book(book.pk)
                invoice=get_object_or_404(FinanceInvoice,pk=pk,book=book)
                return success(candidates(invoice,'',refresh=True))
        get_object_or_404(FinanceInvoice, pk=pk, book=book)
        invoice = trade_invoices.confirm(book.pk, pk, request.user, validated(InvoiceConfirmInput, request.data))
        return success(InvoiceOutput(invoice).data)


class InvoiceVoid(FinanceView):
    @transaction.atomic
    def post(self, request, pk):
        book = posting.lock_book(self.book().pk)
        invoice = get_object_or_404(FinanceInvoice.objects.select_for_update(), pk=pk, book=book)
        if invoice.red_notes.exclude(status='voided').exists():
            raise serializers.ValidationError('请先处理关联红票。')
        from .inventory_inputs import ensure_editable
        for alloc in invoice.allocations.filter(stock_source__isnull=False).select_related('stock_source__period'):
            ensure_editable(alloc.stock_source.period)
        vouchers = invoice.allocations.exclude(generated__isnull=True).values_list('generated__voucher_id', flat=True).distinct()
        for voucher in vouchers:
            generation.withdraw(book.pk, voucher, request.user, '撤销发票确认', invoice=invoice)
        invoice.status = FinanceInvoice.Status.VOIDED
        invoice.modifier = request.user
        invoice.save(update_fields=['status', 'modifier', 'update_datetime'])
        return success(InvoiceOutput(invoice).data)
