from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from core.responses import Pagination, success
from . import selection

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
    partner_name = serializers.CharField(source='partner.name')
    partner_code = serializers.CharField(source='partner.code')
    vouchers = serializers.SerializerMethodField()
    allocations = serializers.SerializerMethodField()

    class Meta:
        model = FinanceInvoice
        fields = ('id', 'direction', 'invoice_code', 'number', 'partner', 'partner_code', 'partner_name', 'invoice_date', 'kind', 'medium',
                  'net', 'tax', 'currency', 'status', 'original', 'original_stock', 'vouchers', 'allocations')

    def get_vouchers(self, invoice):
        result={row.generated.voucher_id for row in invoice.allocations.all() if row.generated_id}
        result.update(self.context.get('monthly',{}).get(invoice.pk,()))
        return sorted(result)

    def get_allocations(self, invoice):
        if self.context.get('detail'):
            result=[]
            for row in invoice.allocations.all():
                if row.stock_source_id:
                    source=row.stock_source
                    facts={**source.facts,**source.inputs}
                    label=[facts.get('series') or source.key,facts.get('detail'),facts.get('material')]
                    kind='库存收货'
                else:
                    source=row.source
                    label=[source.source_number,source.business_reference,source.source_line_pk,
                           source.material.name if source.material_id else source.source_values.get('material_code')]
                    kind=source.rule.name
                result.append(dict(id=row.pk,source=' · '.join(dict.fromkeys(str(x) for x in label if x not in ('',None))),
                    source_kind=kind,source_id=row.source_id,stock_source=row.stock_source_id,original=row.original_id,
                    quantity=str(row.quantity),unit=row.unit,net=str(row.net),tax=str(row.tax)))
            return result
        return [{'id': row.pk, 'source': (row.source.business_reference if row.source_id else
                 row.stock_source.facts.get('series') or row.stock_source.key), 'quantity': str(row.quantity),
                 'stock_source':row.stock_source_id,
                 'unit': row.unit, 'net': str(row.net), 'tax': str(row.tax)}
                for row in invoice.allocations.all()]


class Invoices(FinanceView):
    def get(self, request):
        if request.query_params.get('receipts'):
            from .inventory_matching import candidates
            invoice = get_object_or_404(FinanceInvoice,book=self.book(),pk=serializers.IntegerField(min_value=1).run_validation(request.query_params['receipts']))
            result = candidates(invoice,request.query_params.get('search',''),request=request)
            return success(result) if isinstance(result,list) else result
        from django.db.models import Exists, OuterRef
        rows = FinanceInvoice.objects.filter(book=self.book()).annotate(
            original_stock=Exists(FinanceInvoiceAllocation.objects.filter(
                invoice_id=OuterRef('original_id'), stock_source__isnull=False))
        ).select_related('partner').prefetch_related(
            'allocations__source', 'allocations__generated', 'allocations__stock_source',
        ).order_by('-id')
        if number := request.query_params.get('number'):
            rows = rows.filter(number__icontains=number)
        if term := request.query_params.get('ledger_search','').strip():
            from django.db.models import Q
            rows=rows.filter(Q(number__icontains=term)|Q(invoice_code__icontains=term)|
                             Q(partner__name__icontains=term)|Q(partner__code__icontains=term))
        from collections import defaultdict
        from .models import VoucherGenerationLog
        params=request.query_params
        pager=Pagination() if params.get('page') else None
        if params.get('blue')=='1':
            from django.db.models import Q, F
            rows=rows.filter(status='confirmed',original_id=None,direction=params.get('direction'),
                partner_id=serializers.IntegerField(min_value=1).run_validation(params.get('partner')))
            if params.get('red_date'):
                rows=rows.filter(invoice_date__lte=serializers.DateField().run_validation(params['red_date']))
            if term:=params.get('search'):
                rows=rows.filter(Q(number__icontains=term)|Q(invoice_code__icontains=term)|Q(partner__name__icontains=term)|Q(partner__code__icontains=term))
            rows=selection.limits(selection.dates(rows,params,'invoice_date'),params,'amount','net')
            reds=FinanceInvoice.objects.filter(original_id=OuterRef('pk'),status='confirmed')
            rows=rows.annotate(left_net=F('net')+selection.total(reds,'original_id','net'),
                               left_tax=F('tax')+selection.total(reds,'original_id','tax'))
            rows=rows.order_by('invoice_date' if params.get('sort')=='date' else '-invoice_date','-pk').prefetch_related(None)
            pager=Pagination()
            return pager.get_paginated_response([dict(id=i.pk,number=i.number,invoice_code=i.invoice_code,partner_name=i.partner.name,
                invoice_date=i.invoice_date,net=str(i.net),open_amount=str(i.left_net),remaining_tax=str(i.left_tax),
                selectable=i.left_net>0) for i in pager.paginate_queryset(rows,request)])
        if params.get('detail'):
            from django.db.models import Prefetch
            pager=None
            rows=rows.prefetch_related(None).prefetch_related(Prefetch('allocations',
                queryset=FinanceInvoiceAllocation.objects.select_related('source__rule','source__material','stock_source')))
            rows=rows.filter(pk=serializers.IntegerField(min_value=1).run_validation(params['detail']))
        if pager:
            from django.db.models import Prefetch
            rows=rows.prefetch_related(None).prefetch_related(Prefetch('allocations',
                queryset=FinanceInvoiceAllocation.objects.only('id','invoice_id','stock_source_id','generated_id',
                    'generated__voucher_id').select_related('generated')))
        rows=pager.paginate_queryset(rows,request) if pager else list(rows[:100])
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
        output=InvoiceOutput(rows,many=True,context={'monthly':monthly,'detail':bool(params.get('detail'))})
        if pager:
            output.child.fields.pop('allocations')
            data=output.data
            from .models import Voucher
            labels={v.pk:selection.voucher_label(v) for v in Voucher.objects.filter(book=self.book(),
                    pk__in={pk for item in data for pk in item['vouchers']}).select_related('voucher_word')}
            originals={i.pk:' · '.join(filter(None,(i.invoice_code,i.number))) for i in FinanceInvoice.objects.filter(
                book=self.book(),pk__in={row.original_id for row in rows if row.original_id}).only('pk','invoice_code','number')}
            for item,inv in zip(data,rows):
                item['original_label']=originals.get(inv.original_id)
                item['voucher_labels']={pk:labels[pk] for pk in item['vouchers'] if pk in labels}
                item['matched_stock']=any(a.stock_source_id for a in inv.allocations.all())
                item['match_count']=len(inv.allocations.all())
            return pager.get_paginated_response(data)
        return success(output.data)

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
                selected=serializers.ListField(child=serializers.IntegerField(min_value=1),max_length=100).run_validation(
                    request.data.get('selected',[]))
                return success(candidates(invoice,'',refresh=True,selected=selected))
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
