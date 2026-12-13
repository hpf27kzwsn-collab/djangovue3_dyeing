"""按业务权限限定的核销候选。只读查询，提交仍由原业务在锁内复核。"""
from collections import defaultdict
from decimal import Decimal

from django.apps import apps
from django.db.models import (BooleanField, Case, CharField, Count, DecimalField, Exists, F, Func, OuterRef,
                              Q, Subquery, Sum, Value, When)
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Coalesce, Trim, Upper
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from . import generation
from .models import (MONEY, QUANTITY, AuxItem, FinanceInvoiceAllocation, Voucher, VoucherGenerationLog)
from .material_items import ARCHIVE_FIELDS


def total(query, group, field, quantity=False):
    output = DecimalField(**(QUANTITY if quantity else MONEY))
    values = query.order_by().values(group).annotate(value=Sum(field)).values('value')
    return Coalesce(Subquery(values, output_field=output), Value(Decimal(0)), output_field=output)


def valid_sources(rows):
    corrections = Voucher.objects.filter(reversed_from_id=OuterRef('voucher_id'),
        correction=Voucher.Correction.RED, status=Voucher.Status.POSTED, voided_at__isnull=True)
    return rows.filter(~Exists(corrections), is_active=True, voucher__voided_at__isnull=True)


def balance(kind):
    family = ('payable' if kind == 'payable' else 'advance' if kind.endswith('-advance') else 'delivery')
    add, subtract = generation.BALANCE_RULES[family]
    entries = VoucherGenerationLog.objects.filter(is_active=True, voucher__voided_at__isnull=True)
    matched = entries.filter(matched_id=OuterRef('pk'), rule__code__in=add | subtract)
    delta = Case(When(rule__code__in=add, then=F('allocated_amount')), default=-F('allocated_amount'))
    base = F('advance_amount' if family == 'advance' else 'allocated_amount')
    result = base + total(matched, 'matched_id', delta)
    if family == 'advance':
        result -= total(entries.filter(advance_id=OuterRef('pk')), 'advance_id', 'allocated_amount')
    return result


def remaining(kind, original_id=None):
    invoices = FinanceInvoiceAllocation.objects.filter(source_id=OuterRef('pk'), invoice__status='confirmed')
    logs = VoucherGenerationLog.objects.filter(is_active=True, voucher__voided_at__isnull=True)
    if original_id:
        return total(invoices.filter(Q(invoice_id=original_id) | Q(original__invoice_id=original_id)),
                     'source_id', 'quantity', True)
    if kind == 'invoice-sale':
        used = total(invoices, 'source_id', 'quantity', True)
        returns = logs.filter(matched_id=OuterRef('pk'), rule__code='delivery-return')
        used += total(returns, 'matched_id', 'allocated_quantity', True)
    else:
        normal = logs.filter(matched_id=OuterRef('pk'), rule__code__in=['invoice','purchase-return'])
        red = logs.filter(matched__matched_id=OuterRef('pk'), rule__code='purchase-invoice-red')
        used = total(normal, 'matched_id', 'allocated_quantity', True)
        used += total(red, 'matched__matched_id', 'allocated_quantity', True)
    return F('allocated_quantity') - used


def limits(rows, params, prefix, field):
    for suffix, op in [('min','gte'), ('max','lte')]:
        raw = params.get(prefix+'_'+suffix)
        if raw not in (None, ''):
            value = serializers.DecimalField(**(QUANTITY if prefix=='quantity' else MONEY)).run_validation(raw)
            rows = rows.filter(**{field+'__'+op:value})
            if suffix == 'min':
                minimum = value
            elif params.get(prefix+'_min') not in (None,'') and value < minimum:
                raise ValidationError('上限不能小于下限。')
    return rows


def dates(rows, params, field):
    start, end = (params.get('date_'+key) for key in ('from','to'))
    if start:
        rows = rows.filter(**{field+'__gte':serializers.DateField().run_validation(start)})
    if end:
        rows = rows.filter(**{field+'__lte':serializers.DateField().run_validation(end)})
    if start and end and start > end:
        raise ValidationError('起始日期不能晚于结束日期。')
    return rows


def scoped_materials(request, book, rows):
    """_code 和 _archive 由已限定账套的业务行提供。无权访问主档时只使用财务名称。"""
    from plugins.erp_base.source_material_display import MaterialNames
    access = MaterialNames(request)
    rows = rows.alias(_norm=Upper(Trim(F('_code'))))
    items = AuxItem.objects.filter(category__book=book, category__code='material', enabled=True,
                                   source_archive=OuterRef('_archive')).alias(
                                       normalized=Upper(Trim('code'))).filter(normalized=OuterRef('_norm'))
    choices = []
    for archive, (model, key, label, *_) in ARCHIVE_FIELDS.items():
        source = apps.get_model('erp_base',model)
        if not access.can_read_source(source,[key,label]):
            continue
        matches = access.source_scope(source).annotate(normalized=Upper(Trim(key))).filter(
            normalized=OuterRef('_norm')).order_by()
        choices.append(When(_archive=archive, then=Case(
            When(~Exists(matches.values('normalized').annotate(n=Count(label,distinct=True)).filter(n__gt=1)),then=Subquery(matches.exclude(**{label+'__isnull':True}).values(label)[:1],output_field=CharField())),
            output_field=CharField())))
    name = Case(*choices,default=Value(None),output_field=CharField())
    return rows.annotate(resolved_name=Case(
        When(Q(_norm='')|Q(_norm__isnull=True)|Q(_archive='')|Q(_archive__isnull=True),then=Value(None)),
        When(Exists(items.order_by()[1:]),then=Value(None)),
        default=Coalesce(Subquery(items.order_by().values('name')[:1]),name),output_field=CharField()))


class HasAllocation(Func):
    """成本行数组每项的第 0 个元素是分配行 ID。"""
    output_field = BooleanField()

    def as_sql(self, compiler, connection, **extra_context):
        basis, left = compiler.compile(self.source_expressions[0])
        key, right = compiler.compile(self.source_expressions[1])
        if connection.vendor == 'postgresql':
            sql = f"EXISTS (SELECT 1 FROM jsonb_array_elements({basis}->'invoices') a WHERE a->>0=({key})::text)"
        else:
            sql = f"EXISTS (SELECT 1 FROM json_each({basis}, '$.invoices') a WHERE json_extract(a.value, '$[0]')={key})"
        return sql, [*left,*right]


def invoice_numbers(book, rows):
    allocations, settled = defaultdict(list), {}
    for row in rows:
        line = row.inventory_line
        if not line:
            continue
        if line.purpose == 'purchase':
            for item in line.basis.get('invoices') or []:
                if isinstance(item,list) and item:
                    allocations[item[0]].append(row.pk)
        elif line.purpose == 'settle':
            settled[row.pk] = line.basis.get('invoice')
    from .models import FinanceInvoice
    numbers = defaultdict(set)
    for pk, number in FinanceInvoiceAllocation.objects.filter(invoice__book=book,pk__in=allocations.keys()).values_list('pk','invoice__number'):
        for key in allocations[pk]:
            numbers[key].add(number)
    heads = dict(FinanceInvoice.objects.filter(book=book,pk__in=list(settled.values())).values_list('pk','number'))
    for key, pk in settled.items():
        if pk in heads:
            numbers[key].add(heads[pk])
    for pk, number in FinanceInvoiceAllocation.objects.filter(invoice__book=book,generated_id__in=[
            r.pk for r in rows if r.rule.code=='invoice' and not r.inventory_line_id]).values_list('generated_id','invoice__number'):
        numbers[pk].add(number)
    return numbers


def source_query(rows, request, book, kind, params, original_id=None):
    is_qty = kind in ('invoice-purchase','invoice-sale','inventory')
    if 'selected_ids' in params:
        # 在入口已授权的候选范围内复核已选行，不能凭 ID 绕开往来或凭证状态。
        ids = serializers.ListField(
            child=serializers.IntegerField(min_value=1, max_value=2**63-1),
            max_length=50, allow_empty=False,
        ).run_validation(params['selected_ids'].split(','))
        rows = rows.filter(pk__in=ids)
    rows = valid_sources(rows).select_related('partner_item','matched__material','material')
    rows = dates(rows, params, 'voucher__voucher_date')
    if params.get('source_kind'):
        rows = rows.filter(rule__code=params['source_kind'])
    if params.get('status'):
        rows = rows.filter(voucher__status=params['status'])
    rows = rows.annotate(_code=Coalesce('material__code','matched__material__code',
        KeyTextTransform('material','inventory_line__basis'),KeyTextTransform('material_code','source_values'),
        output_field=CharField()), _archive=Case(When(rule__code='delivery',then=Value('fabric')),
        default=KeyTextTransform('stage','inventory_line__basis'),output_field=CharField()))
    rows = scoped_materials(request,book,rows).annotate(
        display_material=Coalesce('material__name','matched__material__name','resolved_name'),
        available=remaining(kind,original_id) if is_qty else balance(kind))
    if params.get('open_only') in ('true','1',True):
        rows = rows.filter(available__gt=0)
    if is_qty:
        rows = limits(rows,params,'quantity','available')
        if params.get('unit'):
            rows = rows.annotate(measure=Coalesce(KeyTextTransform('invoice_unit','source_values'),
                Case(When(rule__code='article-in',then=Value('件')),default=Value('kg')),output_field=CharField())
                ).filter(measure=params['unit'])
    else:
        field = {'original':'allocated_amount','advance':'advance_amount'}.get(params.get('amount_kind'),'available')
        rows = limits(rows,params,'amount',field)
    term = params.get('search','').strip()
    if term:
        match = (Q(source_number__icontains=term)|Q(business_reference__icontains=term)
                 |Q(partner_item__name__icontains=term)|Q(partner__icontains=term)
                 |Q(matched__source_number__icontains=term)|Q(_code__icontains=term)
                 |Q(display_material__icontains=term)|Q(source_values__settlement__job__icontains=term)
                 |Q(source_values__sign_event__icontains=term)|Q(inventory_line__basis__series__icontains=term)
                 |Q(inventory_line__basis__detail__icontains=term))
        if kind=='payable':
            from .models import FinanceInvoice
            heads = FinanceInvoice.objects.filter(book=book,number__icontains=term)
            links = FinanceInvoiceAllocation.objects.filter(invoice__in=heads)
            match |= Q(Exists(links.filter(generated_id=OuterRef('pk'))))
            from django.db.models.functions import Cast
            rows=rows.alias(_invoice_key=KeyTextTransform('invoice','inventory_line__basis'))
            match |= Q(inventory_line__purpose='settle',_invoice_key__in=heads.annotate(
                invoice_key=Cast('pk',CharField())).values('invoice_key'))
            match |= Q(inventory_line__purpose='purchase') & Q(Exists(links.filter(
                HasAllocation(OuterRef('inventory_line__basis'), F('pk')))))
        rows = rows.filter(match)
    order = {'date':'voucher__voucher_date','-date':'-voucher__voucher_date','available':'available',
             '-available':'-available','source':'source_number','-source':'-source_number'}.get(params.get('sort'),'-pk')
    return rows.order_by(order,'-pk')


def summary(row, numbers, quantity=False):
    matched = row.matched
    basis = row.inventory_line.basis if row.inventory_line_id else {}
    job = (row.source_values.get('settlement') or {}).get('job')
    unit = row.source_values.get('invoice_unit') or basis.get('unit')
    return {'measure':f'{row.allocated_quantity:f} {unit}' if unit and row.allocated_quantity else '',
            'partner_name':row.partner_item.name if row.partner_item_id else row.partner,
            'rule_code':row.rule.code,'material_code':row._code,'material_name':row.display_material,
            'line_no':basis.get('detail') or row.source_line_pk, 'job':job,
            'receipt_no':matched.source_number if matched else basis.get('series'),
            'invoice_nos':sorted(numbers.get(row.pk,())), 'original_amount':str(row.allocated_amount),
            'advance_amount':str(row.advance_amount), 'selectable':row.available>0,
            **({'open_quantity':format(row.available,'f')} if quantity else {'open_amount':format(row.available,'.2f')})}


def voucher_label(voucher):
    number = str(voucher.voucher_no)+'号' if voucher.voucher_no else '草稿 '+str(voucher.draft_no)[:8]
    return f'{voucher.voucher_date} · {voucher.voucher_word.name} · {number}'
