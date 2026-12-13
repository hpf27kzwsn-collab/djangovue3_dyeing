from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from plugins.erp_base.business import locked, persist, record, snapshot
from plugins.erp_base.source_context import SourceDocumentContext, document_context, load_document_contexts
from plugins.erp_base.source_entry_services import entry_for

from .models import VoucherGenerationLog
from .source_adapters import SOURCES, decimal_source, source_queryset, source_rows
from .configuration import effective


COMPLETION_STOCK = {
    'erp_warehouse.SourceDyeProdIn': ('erp_warehouse.SourceDyeProdStockBook', 11),
    'erp_warehouse.SourceDyeSemiIn': ('erp_warehouse.SourceDyeSemiStockBook', 0),
}


def cost_weight(net, gross, stock_net=None):
    if net is not None and stock_net is not None and net != stock_net:
        raise ValidationError('原单净重与实物流水不符。')
    actual = net if net is not None else stock_net
    if actual is None:
        actual = gross
    if not actual or actual <= 0 or (gross and gross > 0 and actual > gross):
        raise ValidationError('净重或实物重量异常，请核实。')
    return actual


def completion_fact(head, *, allocated=None, legacy=False):
    stock_model, book_kind = COMPLETION_STOCK[head._meta.label]
    if not head.old_sheet_date or head.old_stock_unit != 1:
        raise ValidationError('完工入库缺业务日期或明确的公斤计量单位。')
    if head.SOURCE_TABLE == 'ProdIn':
        if head.old_sheet_kind != 11:
            raise ValidationError('该入库不是正常完工入库。')
        lines = [(head.old_sheet_series, head)]
    else:
        if entry_for(head) != 'SemiIn' or head.old_supplier_id or head.old_gray_out_sheet_no:
            raise ValidationError('半成品采购、移库、退用和委外回货按各自业务来源处理。')
        detail = apps.get_model('erp_warehouse.SourceDyeSemiInDetail')
        lines = [(line.old_rece_sheet_no, line) for line in
                 source_queryset(detail, None).filter(source_parent_1=head).order_by('pk')]
    if not lines:
        raise ValidationError('完工入库缺实际入库明细。')
    values = []
    for detail_no, line in lines:
        valued = line.old_amount
        if allocated is not None:
            if len(lines) != 1 or (valued and valued != allocated):
                raise ValidationError('分配金额与原单已确认成本不符。')
            valued = allocated
        if not (line.old_yarn_category == '本厂采购' and line.old_job_sheet_no and line.old_prod_id
                and valued and valued > 0):
            raise ValidationError('完工入库缺本厂货权、工卡、入库量或原成本金额。')
        moves = list(source_queryset(apps.get_model(stock_model), None).filter(
            old_sheet_series=head.old_sheet_series, old_detail_no=detail_no, old_book_kind=book_kind,
        )[:2])
        if len(moves) != 1:
            raise ValidationError('完工入库明细没有唯一库存流水。')
        move = moves[0]
        if (move.old_in_weight_qty != line.old_weight_qty or move.old_ware_house_id != head.old_ware_house_id
                or move.old_prod_id != line.old_prod_id
                or move.old_in_money is not None and move.old_in_money != line.old_amount):
            raise ValidationError('完工实际库存流水与单据的物料、重量或成本金额不符。')
        values.append({'detail': detail_no, 'move': move.old_book_no, 'move_id': move.pk,
                       'material': line.old_prod_id, 'project': line.old_job_sheet_no,
                       'quantity': str(move.old_in_weight_qty if legacy else cost_weight(getattr(line, 'old_net_kg', None), move.old_in_weight_qty,
                                                   getattr(move, 'old_in_net_kg', None))), 'amount': str(valued)})
        if not legacy:
            values[-1]['weight_basis'] = 'net' if (getattr(line, 'old_net_kg', None) is not None
                or getattr(move, 'old_in_net_kg', None) is not None) else 'gross'
            values[-1]['original_amount'] = str(line.old_amount)
            if allocated is not None:
                values[-1]['allocated'] = True
    if not legacy and len({line['weight_basis'] for line in values}) != 1:
        raise ValidationError('同一完工来源不可混用净重和毛重。')
    projects = {line['project'] for line in values}
    if len(projects) != 1:
        raise ValidationError('一张完工单对应多个工卡，请按确认的成本归属办理。')
    return {'source_model': head._meta.label, 'source_pk': head.pk, 'source_values': {
        'completion': values, 'project': projects.pop(), 'date': head.old_sheet_date.isoformat(),
    }}


def closure_settlement(head):
    context = SourceDocumentContext.objects.filter(entity=head._meta.label, object_id=head.pk).first()
    closure = context.effects.get('outwork_closure', {}) if context else {}
    if closure.get('state') == 'closed' and closure.get('settlement'):
        value = {**closure['settlement'], 'confirmed_at': closure['closed_at']}
        receipts = [row['source'] for row in closure.get('reconciliation', {}).get('sources', [])
                    if row['direction'] == 'receipt']
        jobs = {(row.get('old_job_sheet_no') or '').strip() for row in receipts}
        if len(jobs) == 1 and '' not in jobs:
            value['job'] = jobs.pop()
        return value
    return None


def delivery_movement(head, line):
    if not line.old_detail_no:
        return None
    stock = list(source_queryset(apps.get_model(SOURCES['delivery'].stock), None).filter(
        old_sheet_series=head.old_sheet_series, old_detail_no=line.old_detail_no, old_book_kind=22,
    )[:2])
    return matching_movement(head,line,stock)


def matching_movement(head,line,stock):
    if len(stock) != 1:
        return None
    move = stock[0]
    if (move.old_customer_id != head.old_customer_id or move.old_prod_id != line.old_prod_id or
            move.old_ware_house_id != head.old_ware_house_id or
            (move.old_out_weight_qty, move.old_out_length_qty, move.old_out_rolls) !=
            (line.old_weight_qty, line.old_length_qty, line.old_rolls)):
        return None
    return move


def settle_from_order(head, line, movement, book=None, *, order_terms=None, policy=None):
    from plugins.erp_base.source_order_pricing import delivery_order, billing_quantity
    from .generation import cents
    from .book_scope import active_code
    from .models import AccountBook

    if not line.old_check_no or not head.old_sheet_date:
        return None
    head_context = document_context(head)
    effects = head_context.effects if head_context else {}
    signed = effects.get('delivery_confirmation', {})
    if policy is None:
        policy = effective(book or AccountBook.objects.get(code=active_code()), timezone.localdate(head.old_sheet_date)).get('sales', {})
    if signed.get('result') in ('refused', 'withdrawn'):
        return None
    if policy.get('confirm_on') == 'signed' and signed.get('result') == 'delivered':
        day = parse_datetime(signed['at'])
    elif policy.get('confirm_on') == 'outbound':
        day = head.old_sheet_date
    else:
        return None
    order,pricing=order_terms or delivery_order(line)
    if not pricing or pricing['status'] != 'priced' or not pricing.get('price'):
        return None
    yarn = pricing.get('yarn_category')
    if yarn not in ('本厂采购', '客户来纱') or (line.old_yarn_category and line.old_yarn_category != yarn):
        return None
    quantity = billing_quantity(line,pricing)
    if pricing.get('billing_basis')=='net' and movement.old_out_net_kg is not None and line.old_net_kg!=movement.old_out_net_kg:
        return None
    if not quantity or quantity <= 0 or pricing.get('price_basis') in ('MinAmount', 'FenTouPrice'):
        return None
    if not {'tax_rate', 'price_includes_tax', 'tax_at_delivery'} <= policy.keys():
        return None
    if line.source_batch_id and order.source_batch_id is None:
        return None
    rate = decimal_source(policy['tax_rate'])
    value = cents(quantity * decimal_source(pricing['price']))
    net = cents(value / (1 + rate)) if policy['price_includes_tax'] else value
    if net <= 0:
        return None
    tax = value - net if policy['price_includes_tax'] else cents(net * rate)
    return {'net': str(net), 'tax': str(tax), 'confirmed_at': day.isoformat(),
            'reference': order.source_parent_1.old_sheet_no or line.old_detail_no,
            'trade': 'own-sale' if yarn == '本厂采购' else 'processing',
            'billing_basis':pricing.get('billing_basis'), 'price_unit': pricing['price_unit'], 'quantity': str(quantity), 'order_line': order.pk,
            'tax_at_delivery': policy['tax_at_delivery']}


def delivery_settlement(head, line, book=None):
    context = document_context(line)
    value = context.effects.get('financial_settlement') if context else None
    move = delivery_movement(head, line)
    if move is None and value:
        raise ValidationError('交付结算所依据的实际出库流水已变化。')
    if move is None:
        return None
    value = value or settle_from_order(head, line, move, book)
    return {**value, 'stock_id': move.pk} if value else None


@transaction.atomic
def delivery_suggestions(book, lines):
    """待办按页读取。只预取本页引用的订单、出库、确认和期间政策。"""
    from collections import defaultdict
    from plugins.erp_base.source_order_pricing import model, current
    from plugins.erp_base.source_execution_state import active
    from .models import FinanceConfiguration
    if not lines:
        return {}
    heads = [line.source_parent_1 for line in lines if line.source_parent_1_id]
    load_document_contexts(type(lines[0]), lines)
    load_document_contexts(apps.get_model(SOURCES['delivery'].head), heads)
    orders = list(active(model('OrderColor').objects.filter(
        old_check_no__in={l.old_check_no for l in lines if l.old_check_no},
        old_prod_id__in={l.old_prod_id for l in lines if l.old_prod_id},
        source_parent_1__old_customer_id__in={h.old_customer_id for h in heads if h.old_customer_id}
    )).select_related('source_parent_1'))
    load_document_contexts(model('OrderColor'), orders)
    indexed, stock = defaultdict(list), defaultdict(list)
    for order in orders:
        indexed[order.old_check_no,order.old_prod_id,order.source_parent_1.old_customer_id].append(order)
    for move in source_queryset(apps.get_model(SOURCES['delivery'].stock),None).filter(old_book_kind=22,
            old_sheet_series__in={h.old_sheet_series for h in heads},
            old_detail_no__in={l.old_detail_no for l in lines if l.old_detail_no}):
        stock[move.old_sheet_series,move.old_detail_no].append(move)
    policies = list(FinanceConfiguration.objects.filter(book=book).order_by('-effective_date','-id')
                    .values_list('effective_date','values__sales'))
    result={}
    for line in lines:
        head = line.source_parent_1
        if not head or not head.old_sheet_date:
            result[line.pk] = {}, '缺少交付单或出库日期'
            continue
        rows=indexed[line.old_check_no,line.old_prod_id,head.old_customer_id]
        order=rows[0] if len(rows)==1 else None
        move=matching_movement(head,line,stock[head.old_sheet_series,line.old_detail_no])
        day=timezone.localdate(head.old_sheet_date)
        policy=next((v or {} for start,v in policies if start<=day),{})
        try:
            result[line.pk]=delivery_suggestion(book,line,move,order,current(order) or {} if order else {},policy)
        except ValidationError as exc:
            result[line.pk]={},' '.join(exc.messages)
    return result


def delivery_suggestion(book, line, move, order, terms, policy):
    from plugins.erp_base.source_order_pricing import billing_quantity
    head = line.source_parent_1
    if move is None:
        return {}, '未匹配唯一的实际出库流水，请核对仓库、数量及明细号'
    defaults = {'reference': (order.source_parent_1.old_sheet_no if order else None) or line.old_detail_no}
    context = document_context(line)
    value = context.effects.get('financial_settlement') if context else None
    value = value or settle_from_order(head, line, move, book, order_terms=(order, terms), policy=policy)
    if value:
        defaults.update({k:value[k] for k in ('reference','trade','net','tax')})
        defaults['confirmed'] = True
        return defaults, '已确认交付价税，请核对客户和期间'
    if not order:
        return defaults, '未唯一匹配订单，请核对客户、品种和订单颜色行'
    if terms.get('status')!='priced' or not terms.get('price'):
        return defaults, '订单尚未确认价格'
    qty = billing_quantity(line, terms)
    if terms.get('price_unit') in (1,2) and not terms.get('billing_basis'):
        defaults['choose_weight'] = True
    if not qty:
        return defaults, '请核对计费单位、毛净重约定及实际交付量'
    trade = {'本厂采购':'own-sale','客户来纱':'processing'}.get(terms.get('yarn_category'))
    if trade and (not line.old_yarn_category or line.old_yarn_category==terms['yarn_category']):
        defaults['trade'] = trade
    if policy.get('confirm_on') not in ('signed','outbound'):
        reason = '缺收入确认政策'
    elif not {'tax_rate','price_includes_tax','tax_at_delivery'} <= policy.keys():
        reason = '缺含税口径、税率或计税时点'
    else:
        reason = '请核对签收及交付价税依据'
    return defaults, f"计费量 {qty:f}，单价 {terms['price']}，{reason}"


def confirm_delivery(line, actor, *, net, tax, reference, confirmed_at, trade):
    from .automatic import confirmed_draft

    if not line.source_parent_1_id:
        raise ValidationError({'reference': '交付明细缺对应的出库单。'})
    head = locked(line.source_parent_1)
    line = locked(line)
    if VoucherGenerationLog.objects.filter(source_model=SOURCES['delivery'].head, source_line_pk=line.pk,
                                           is_active=True).exists():
        raise ValidationError({'reference': '该明细已有有效凭证，请先按财务流程办理更正。'})
    if (not head.old_sheet_date or confirmed_at < head.old_sheet_date
            or not source_rows('delivery', None).filter(pk=line.pk).exists()
            or delivery_movement(head, line) is None):
        raise ValidationError({'reference': '须先有匹配的实际交付出库，确认时间不能早于交付。'})
    context, _ = SourceDocumentContext.objects.get_or_create(
        entity=line._meta.label, object_id=line.pk, defaults={'entry_name': 'explicit_business_continuation'},
    )
    before = snapshot(context)
    context.effects['financial_settlement'] = {
        'net': str(net), 'tax': str(tax), 'reference': reference, 'confirmed_at': confirmed_at.isoformat(),
        'trade': trade,
    }
    persist(context, actor)
    record(context, 'delivery_settlement', before, actor, reference)
    return {**context.effects['financial_settlement'], 'voucher_message': confirmed_draft(head, actor, line=line)}


def settlement_input(book, code, head, rows):
    from .partners import resolve_partner

    evidence = [delivery_settlement(head, row, book) for row in rows] if code == 'delivery' else [closure_settlement(head)]
    confirmed = [(row, value) for row, value in zip(rows, evidence) if value is not None]
    if not confirmed:
        raise ValidationError('缺少可核实的结算金额、税额或有效的交付与验收依据。')
    by_date = {}
    for row, value in confirmed:
        day = timezone.localdate(parse_datetime(value['confirmed_at']))
        partner = resolve_partner(book, 'customer' if code == 'delivery' else 'supplier', row.fin_partner, day=day)
        item = {'source_id': row.pk, 'partner_item': partner.pk, 'reference': value['reference'],
                'net': decimal_source(value['net']), 'tax': decimal_source(value['tax'])}
        if code == 'delivery':
            item['trade'] = value['trade']
        by_date.setdefault(day, []).append(item)
    return by_date
