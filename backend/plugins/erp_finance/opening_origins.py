"""Attach verified business identities to existing opening lines without posting a second balance."""
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone

from . import configuration, valuation
from .models import Account, CostLot, VoucherGenerationLog
from .source_adapters import SOURCES, source_queryset


def inventory_lot(book, period, actor, line, data):
    link = line.aux_links.filter(category__code='material').first()
    policy = valuation.policy_for(link.item, period.starts) if link else None
    if not policy or policy.method != 'lot' or not line.account.code.startswith('1403') or not data.get('location'):
        raise ValidationError('请选择按批次计价的期初原材料分录，填写实存仓位。')
    if data.get('item') and data['item'] != link.item_id:
        raise ValidationError('存货与期初分录不符。')
    prefix = f'opening:{line.pk}:'
    key = prefix + 'stock:' + data['reference']
    existing = CostLot.objects.filter(book=book, source=key).first()
    if existing:
        if (existing.quantity, existing.amount, existing.location) != (data['quantity'], data['amount'], data['location']):
            raise ValidationError('原期初库存编号已使用。')
        return existing
    allocated = CostLot.objects.filter(book=book, source__startswith=prefix).aggregate(
        qty=Sum('quantity'), value=Sum('amount'))
    if (data['quantity'] + (allocated['qty'] or 0) > line.quantity or
            data['amount'] + (allocated['value'] or 0) > line.debit):
        raise ValidationError('期初分配量额超过存货分录。')
    return CostLot.objects.create(book=book, material=link.item, source=key, day=period.starts,
        quantity=data['quantity'], amount=data['amount'], location=data['location'], creator=actor, evidence=data['evidence'])


def product(book, period, data, request, line, accounts, aux):
    from .automatic_facts import cost_weight
    from .trade_movements import movement_payload
    dispatched = data['rule'] == 'delivery-dispatch'
    model = apps.get_model(SOURCES['delivery'].detail if dispatched else 'erp_warehouse.SourceDyeProdIn')
    row = get_object_or_404(source_queryset(model, request), pk=data['origin_id'])
    head = row.source_parent_1 if dispatched else row
    if (not head.old_sheet_date or timezone.localdate(head.old_sheet_date) >= period.starts
            or row.old_yarn_category != '本厂采购' or not row.old_job_sheet_no or not row.old_prod_id):
        raise ValidationError('须选择启用日前有工卡和明确货权的原始产品明细。')
    if VoucherGenerationLog.objects.filter(
        voucher__book=book, source_model=row._meta.label, source_pk=row.pk, is_active=True,
        voucher__is_history_reference=False).exists():
        raise ValidationError('原产品明细已经入账或承接。')
    job = line.aux_links.filter(category__code='project').first()
    if job and job.code != row.old_job_sheet_no:
        raise ValidationError('原单工卡与期初不符。')
    if dispatched:
        values = movement_payload(row)
        from decimal import Decimal
        maximum = Decimal(values['weight'])
        inventory = Account.objects.filter(book=book, enabled=True, code='1405', children__isnull=True).first()
        if not inventory:
            raise ValidationError('缺少库存商品末级科目。')
        accounts['credit'] = inventory.pk
        aux['credit'] = configuration.applicable_items(
            configuration.effective(book, period.starts), inventory, {'project': job.item if job else None})
    else:
        if row.old_sheet_kind != 11 or row.old_stock_unit != 1:
            raise ValidationError('须选择以公斤计量的原完工入库。')
        maximum = cost_weight(row.old_net_kg, row.old_weight_qty)
        values = {'completion': [{'project': row.old_job_sheet_no, 'material': row.old_prod_id,
                                  'weight_basis': 'net' if row.old_net_kg is not None else 'gross',
                                  'quantity': str(data['quantity']), 'amount': str(data['amount'])}]}
    if data['quantity'] > maximum:
        raise ValidationError('期初可用数量超过原始出入库数量。')
    return {'source_pk': row.pk, 'source_model': row._meta.label}, values
