"""Cost sources, reservations and monthly calculations. Call under the book lock."""
from collections import defaultdict
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q

from . import configuration, stock_measure
from .generation import cents, match_log
from .models import (CostLot, LotMovement, MaterialPolicy, ValuationRun, ValuationShare,
                     Voucher, VoucherGenerationLog, VoucherLine)
from .posting import ZERO
from .source_adapters import issue_stock, period_sources, source_rows


def policy_for(material, day):
    return MaterialPolicy.objects.filter(material=material, start__lte=day).order_by('-start').first()


def active_lots(book, day):
    """A monthly pool absorbs the old origins even after switching back to lot pricing."""
    absorbed = MaterialPolicy.objects.filter(material_id=OuterRef('material_id'), method='monthly',
                                             start__gte=OuterRef('day'), start__lte=day)
    return CostLot.objects.filter(book=book, day__lte=day).exclude(Exists(absorbed))


def register_receipts(voucher, actor):
    """Attach a stable cost origin only after posting. A missing location needs finance confirmation."""
    from django.apps import apps
    from .source_adapters import SOURCES
    for row in voucher.generation_rows.filter(is_active=True, rule__code__in=['fabric-in', 'article-in', 'stuff-in'],
                                               material__isnull=False).select_related('rule', 'material'):
        policy = policy_for(row.material, voucher.voucher_date)
        if not policy or policy.method != 'lot' or not row.source_line_pk:
            continue
        head = apps.get_model(SOURCES[row.rule.code].head).objects.get(pk=row.source_pk)
        location = (head.old_ware_house_id or '').strip()
        if not location:
            continue
        origin = f'{row.source_model}:{row.source_line_pk}'
        lot, _ = CostLot.objects.get_or_create(book=voucher.book, source=origin, defaults={
            'receipt': row, 'day': voucher.voucher_date, 'material': row.material, 'location': location,
            'quantity': row.allocated_quantity, 'amount': row.allocated_amount, 'creator': actor,
            'evidence': row.source_number or row.business_reference})
        if lot.receipt_id != row.pk:
            if lot.receipt.is_active or lot.material_id != row.material_id or (
                    lot.quantity, lot.amount, lot.location) != (row.allocated_quantity, row.allocated_amount, location):
                raise ValidationError('原始入库行已有不同财务批次，须先处理原来源。')
            lot.receipt = row
            lot.save(update_fields=['receipt', 'update_datetime'])


def locations(lot, moves):
    balances = defaultdict(lambda: [ZERO, ZERO])
    balances[lot.location] = [lot.quantity, lot.amount]
    for move in moves:
        for key, sign in [(move.origin, -1), (move.destination, 1)]:
            if key:
                balances[key][0] += move.quantity * sign
                balances[key][1] += move.amount * sign
    if any(qty < 0 or cost < 0 or bool(qty) != bool(cost) for qty, cost in balances.values()):
        raise ValidationError('批次仓位存在负结存或量额不符，请核实。')
    return balances


def position(lot, location=None):
    balances = locations(lot, lot.moves.filter(Q(generation=None) | Q(generation__is_active=True)))
    if location is not None:
        return tuple(balances[location])
    return sum((q for q, _ in balances.values()), ZERO), sum((v for _, v in balances.values()), ZERO)


def take(lot, day, origin, quantity):
    if lot.moves.filter(generation__is_active=True).exclude(generation__voucher__status='posted').exists():
        raise ValidationError('请先处理原批次尚未过账的凭证。')
    if lot.day > day or lot.moves.filter(day__gt=day).filter(
            Q(generation=None) | Q(generation__is_active=True)).exists():
        raise ValidationError('批次流转须按实际日期顺序处理。')
    if lot.receipt_id:
        match_log(lot.book, lot.receipt_id, {'fabric-in', 'article-in', 'stuff-in'})
    available, amount = position(lot, origin)
    if quantity <= 0 or quantity > available:
        raise ValidationError('取用量超过该批次在指定仓位的可用量。')
    value = amount if quantity == available else cents(amount * quantity / available)
    if value <= 0:
        raise ValidationError('本次取用金额为零，请核实单价或合并处理。')
    return value


def relocate(lot, day, actor, data):
    origin, target = data['origin'], data['destination']
    if not origin or not target or origin == target:
        raise ValidationError('请指定不同的转出和转入仓位或匹号。')
    key = 'move:' + data['reference']
    previous = lot.moves.filter(operation=key).first()
    if previous:
        if (previous.day, previous.origin, previous.destination, previous.quantity) != (
                day, origin, target, data['quantity']):
            raise ValidationError('流转行编号已占用。')
        return previous
    amount = take(lot, day, origin, data['quantity'])
    return lot.moves.create(day=day, creator=actor, origin=origin, destination=target, operation=key,
                            quantity=data['quantity'], amount=amount, evidence=data['evidence'])


def reverse_move(lot, day, actor, data):
    row = lot.moves.filter(operation='move:' + data['reference']).first()
    if row and hasattr(row, 'lotmovement'):
        return row.lotmovement
    if not row or day < row.day or lot.moves.filter(
            pk__gt=row.pk, reversal__isnull=True, lotmovement__isnull=True,
    ).filter(Q(generation=None) | Q(generation__is_active=True)).exists():
        raise ValidationError('请先逆序撤销下游流转。')
    return lot.moves.create(day=day, creator=actor, operation=f'undo:{row.pk}', reversal=row,
                            origin=row.destination, destination=row.origin, quantity=row.quantity,
                            amount=row.amount, evidence=data['evidence'])


def direct_origin(book, code, fact, material, quantity, day):
    receipt = stock_measure.issue_receipt(book, code, fact, material)
    origin = fact['partner']
    if not receipt or receipt.voucher.status != 'posted' or receipt.voucher.is_history_reference:
        raise ValidationError('批次待核，未找到同仓且唯一的已过账原入库明细。')
    if code == 'fabric-cost' and receipt.source_values.get('fabric_purchase', {}).get('ownership') != '本厂采购':
        raise ValidationError('坯布原单货权待确认，请核实本厂采购及批次流转依据。')
    lot = active_lots(book, day).filter(
        receipt=receipt, material=material, location=origin).first()
    if not lot:
        raise ValidationError('原入库行缺可核实的财务批次。')
    return [{'lot': lot.pk, 'origin': origin, 'quantity': quantity, 'evidence': lot.source}]


def mixed_origin(material, quantity, data, pending, day):
    """Use only an explicitly approved destination with multiple transferred financial origins."""
    origin = data.get('mixed_location')
    evidence = data.get('mixed_evidence')
    if not origin or not evidence or data.get('lots'):
        raise ValidationError('比例领用须单独指定合匹号及批准依据，不可同时填写各批次实领量。')
    lots = active_lots(material.category.book, day).filter(material=material).filter(
        Q(location=origin) | Q(moves__destination=origin)).filter(
        Q(receipt=None) | Q(receipt__is_active=True)).distinct().order_by('pk')
    balances = []
    for lot in lots:
        qty, _ = position(lot, origin)
        qty -= sum((m.quantity for m in pending if m.lot_id == lot.pk and m.origin == origin), ZERO)
        if not qty:
            continue
        if lot.location == origin or qty < 0:
            raise ValidationError('请指定经流转登记的独立合匹号，不可将整仓视为混合批次。')
        balances.append((lot.pk, qty))
    total = sum((q for _, q in balances), ZERO)
    if len(balances) < 2 or quantity > total:
        raise ValidationError('合匹来源不足两批或剩余数量不足。')
    selections = []
    assigned = cumulative = ZERO
    for pk, qty in balances:
        cumulative += qty
        part = (quantity * cumulative / total).quantize(stock_measure.PRECISION) - assigned
        if part <= 0 or part > qty:
            raise ValidationError('比例分配超出计量精度，请核实实际取用数量。')
        assigned += part
        selections.append({'lot': pk, 'origin': origin, 'quantity': part, 'evidence': '合匹比例分配 ' + evidence})
    return selections


def lot_cost(material, day, actor, quantity, selections, pending):
    if sum((part['quantity'] for part in selections), ZERO) != quantity:
        raise ValidationError('批次待核，指定的各来源取用量合计必须等于实发基本数量。')
    result = []
    for part in selections:
        lot = active_lots(material.category.book, day).filter(pk=part['lot'], material=material).first()
        if not lot or not part['origin']:
            raise ValidationError('请确认本账套自购批次和取用仓位。')
        qty = part['quantity']
        key = (lot.pk, part['origin'])
        if any((move.lot_id, move.origin) == key for move in result):
            raise ValidationError('同一来源行重复选择相同批次仓位。')
        prior = [m for m in pending if (m.lot_id, m.origin) == key]
        reserved = sum((m.quantity for m in prior), ZERO)
        cost = take(lot, day, part['origin'], qty + reserved) - sum((m.amount for m in prior), ZERO)
        if cost <= 0:
            raise ValidationError('批次领用金额不足一分，请复核取用量。')
        move = LotMovement(lot=lot, creator=actor, day=day, origin=part['origin'], quantity=qty,
                           amount=cost, evidence=part['evidence'])
        pending.append(move)
        result.append(move)
    return result


def return_cost(moves, quantity, selections, returns, reference):
    history = LotMovement.objects.filter(generation__in=returns)
    prior = defaultdict(lambda: [ZERO, ZERO])
    for lot, location, qty, amount in history.values_list('lot_id', 'destination', 'quantity', 'amount'):
        prior[lot, location][0] += qty
        prior[lot, location][1] += amount
    available = {(m.lot_id, m.origin): m for m in moves}
    if not selections:
        remaining = [(key, m.quantity - prior[key][0]) for key, m in available.items() if m.quantity > prior[key][0]]
        if len(remaining) != 1 and sum((qty for _, qty in remaining), ZERO) != quantity:
            raise ValidationError('多来源部分退料须指定各批次实退量及依据。')
        selections = [{'lot': key[0], 'origin': key[1], 'quantity': min(qty, quantity),
                       'evidence': reference} for key, qty in remaining]
    if sum((part['quantity'] for part in selections), ZERO) != quantity:
        raise ValidationError('各来源实退数量合计与退料数量不一致。')
    result = []
    for part in selections:
        key = part['lot'], part['origin']
        move = available.pop(key, None)
        already, cost = prior[key]
        qty = part['quantity']
        if not move or qty <= 0 or qty + already > move.quantity:
            raise ValidationError('所选批次不属于原领用、批次重复或实退量超过可退余量。')
        amount = cents(move.amount * (qty + already) / move.quantity) - cost
        if amount <= 0:
            raise ValidationError('批次退料分配金额不足一分。')
        result.append((move, qty, amount, part['evidence']))
    return result


def monthly_inputs(book, period, policy, exclude=None, pairs=None):
    from .phase4 import movement_key
    from .source_adapters import issue_source_fact
    material = policy.material
    if policy.method != 'monthly' or policy_for(material, period.starts) != policy:
        raise ValidationError('该物料未启用月末加权计价。')
    code = {'article': 'article-cost', 'stuff': 'stuff-cost'}.get(material.source_archive)
    if not code:
        raise ValidationError('请先关联染化料或机物料档案。')
    account = configuration.stock_account(book, configuration.effective(book, period.starts), code, material)
    lines = VoucherLine.objects.filter(account=account, aux_links__item=material, voucher__voided_at=None,
                                       voucher__voucher_date__lte=period.ends, voucher__is_history_reference=False)
    if exclude:
        lines = lines.exclude(voucher_id__in=exclude)
    if lines.exclude(voucher__status='posted').exists():
        raise ValidationError('请先处理影响该物料的未过账凭证。')
    qty = amount = ZERO
    digest = sha256()
    for pk, debit, credit, quantity in lines.order_by('pk').values_list('pk', 'debit', 'credit', 'quantity').iterator():
        qty += quantity if debit else -quantity
        amount += debit - credit
        digest.update(f'{pk}:{debit}:{credit}:{quantity};'.encode())
    if qty <= 0 or amount <= 0:
        raise ValidationError('期初及本期有效入库数量或成本不足。')
    raw_unit = stock_measure.stock_unit(code, material.code)
    sources, seen = [], set()
    for kind in (['stuff-cost', 'dye-cost'] if code == 'stuff-cost' else [code]):
        rows = period_sources(source_rows(kind, None), kind, period.starts, period.ends)
        rows = rows.filter(**{('old_article_id' if code == 'article-cost' else 'old_stuff_id'): material.code})
        rows = list(rows.order_by('fin_day', 'pk'))
        stocks = issue_stock(kind, rows, reprice=True)
        for row in rows:
            fact = issue_source_fact(kind, row, stocks[row.pk])
            key = movement_key(book, kind, fact)
            if key in seen:
                raise ValidationError('同一实发流水重复关联，请先核实称料和实际出库。')
            seen.add(key)
            q = stock_measure.movement_quantity(fact['quantity'], raw_unit, account.unit)
            sources.append((key, kind, row.pk, q, fact['source_values']))
    # Reduce only actual returns linked to a specific same-month issue.
    linked = defaultdict(list)
    return_kind = 'article-return' if code == 'article-cost' else 'stuff-return'
    returns = period_sources(source_rows(return_kind, None), return_kind, period.starts, period.ends)
    returns = returns.filter(**{('old_article_id' if code == 'article-cost' else 'old_stuff_id'): material.code})
    returns = list(returns.order_by('fin_day', 'pk'))
    stocks = issue_stock(return_kind, returns, reprice=True)
    mapped = {p['return_id']: p for p in (pairs or [])}
    if len(mapped) != len(pairs or []):
        raise ValidationError('同一退料明细不能重复分配。')
    by_source = {(kind, pk): (key, values) for key, kind, pk, _, values in sources}
    for row in returns:
        fact = issue_source_fact(return_kind, row, stocks[row.pk])
        key = movement_key(book, return_kind, fact)
        processed = VoucherGenerationLog.objects.filter(idempotency_key=key, is_active=True)
        if exclude:
            processed = processed.exclude(voucher_id__in=exclude)
        if processed.exists():
            continue
        pair = mapped.pop(row.pk, None)
        source = by_source.get((pair['kind'], pair['issue_id'])) if pair else None
        if not source or key in seen:
            raise ValidationError(f'退料明细 {row.pk} 缺唯一原领用，请配对或先办理跨期退料。')
        issue_key, values = source
        returned = fact['source_values']
        if (returned['date'] < values['date'] or returned.get('project_code') != values.get('project_code')):
            raise ValidationError('退料工卡不符或早于领用。')
        seen.add(key)
        q = stock_measure.movement_quantity(-fact['quantity'], raw_unit, account.unit)
        linked[issue_key].append((key, row.pk, q, returned))
    if mapped:
        raise ValidationError('退料行已占用或不属于当前物料及期间。')
    if not sources:
        raise ValidationError('本月没有可计价的实发流水。')
    used = VoucherGenerationLog.objects.filter(is_active=True, idempotency_key__in=seen)
    if exclude:
        used = used.exclude(voucher_id__in=exclude)
    if used.exists():
        raise ValidationError('实发流水已经占用，请先核对旧凭证。')
    cumulative = allocated = ZERO
    shares = []
    for key, kind, pk, quantity, values in sources:
        net_qty = quantity - sum((item[2] for item in linked[key]), ZERO)
        cumulative += net_qty
        if net_qty < 0 or quantity <= 0 or cumulative > qty:
            raise ValidationError('本期领用超过可用量，请核实期初、入库和退料。')
        value = cents(amount * cumulative / qty) - allocated
        allocated += value
        for return_key, return_id, returned_qty, returned in linked[key]:
            refund = cents(amount * returned_qty / qty)
            if refund <= 0:
                raise ValidationError('退料金额为零，请核实精度。')
            value += refund
            return_source = {'kind': return_kind, 'id': return_id, 'issue': key}
            digest.update(json.dumps([return_key, return_source, returned, str(returned_qty)], sort_keys=True).encode())
            shares.append(ValuationShare(movement=return_key, source=return_source,
                                          quantity=-returned_qty, amount=-refund))
        source = {'kind': kind, 'id': pk}
        digest.update(json.dumps([key, source, values, str(quantity)], sort_keys=True).encode())
        shares.append(ValuationShare(movement=key, source=source, quantity=quantity, amount=value))
    if not any(s.amount > 0 for s in shares):
        raise ValidationError('本物料整月发出金额不足一分，请核实精度及成本依据。')
    snapshot = {'account': account.pk, 'unit': account.unit, 'available': str(qty), 'cost': str(amount),
                'unit_price': str(stock_measure.unit_price(amount, qty)), 'quantity': str(cumulative),
                'amount': str(allocated), 'remaining': str(qty - cumulative), 'balance': str(amount - allocated),
                'count': len(shares), 'rounding_rows': sum(not s.amount for s in shares), 'pairs': pairs or []}
    digest.update(json.dumps(snapshot, sort_keys=True).encode())
    return snapshot, digest.hexdigest(), shares


def trial(book, period, policy, actor, pairs=None):
    snapshot, fingerprint, shares = monthly_inputs(book, period, policy, pairs=pairs)
    run = ValuationRun.objects.create(period=period, policy=policy, creator=actor, snapshot=snapshot,
                                      fingerprint=fingerprint)
    for share in shares:
        share.run = run
    ValuationShare.objects.bulk_create(shares, batch_size=500)
    return run


def verify_run(run):
    vouchers = list(run.vouchers.values_list('pk', flat=True)) if run.confirmed else []
    snapshot, fingerprint, shares = monthly_inputs(
        run.period.book, run.period, run.policy, vouchers, run.snapshot.get('pairs'))
    expected = {s.movement: (s.source, s.quantity, s.amount) for s in shares}
    actual = {s.movement: (s.source, s.quantity, s.amount) for s in run.shares.all()}
    if snapshot != run.snapshot or fingerprint != run.fingerprint or actual != expected:
        raise ValidationError('库存、凭证或计价依据已变化，请撤销草稿后重新试算。')
    if run.confirmed:
        rows = VoucherGenerationLog.objects.filter(voucher_id__in=vouchers, is_active=True).values_list(
            'idempotency_key', 'rule__code', 'source_line_pk', 'allocated_quantity',
            'allocated_amount', 'matched__idempotency_key', 'material_id')
        if rows.count() != len(expected):
            raise ValidationError('计价分配行与有效制证行数不一致。')
        for key, rule, line, quantity, amount, origin, material in rows.iterator():
            source, qty, value = expected.get(key, ({}, ZERO, ZERO))
            if (rule, line, quantity, amount, origin, material) != (
                    source.get('kind'), source.get('id'), abs(qty), abs(value), source.get('issue'), run.policy.material_id):
                raise ValidationError('原始流水与制证分配量额不符。')


MAX_MOVEMENTS = 100


def batches(shares):
    """An issue and its same-month returns must share one voucher and one posting lifecycle."""
    batch, group = [], []
    for share in shares:
        group.append(share)
        if 'issue' in share.source:
            continue
        if any(row.source['issue'] != share.movement for row in group[:-1]):
            raise ValidationError('试算领退顺序不一致。')
        if share.amount and len(batch) + len(group) > MAX_MOVEMENTS and any(s.amount > 0 for s in batch):
            yield batch
            batch = []
        batch.extend(group)
        group = []
    if group:
        raise ValidationError('退料缺原领用。')
    if batch:
        yield batch


def confirm(book, period, policy, actor, data):
    if not period.inventory_closed:
        raise ValidationError('请先库存关账，确认后再生成材料领用凭证。')
    from .phase4 import issue_cost
    run = ValuationRun.objects.select_for_update().filter(period=period, policy=policy, pk=data['run']).first()
    if not run or run.vouchers.exists() or ValuationRun.objects.filter(period=period, policy=policy, confirmed=True).exists():
        raise ValidationError('请选择未确认且属于当前物料期间的试算。')
    verify_run(run)
    for shares in batches(run.shares.order_by('pk').iterator()):
        voucher = issue_cost(book.pk, actor, {**data, 'sources': [s.source for s in shares if 'issue' not in s.source],
                             'material_item': policy.material_id}, None, valuation={s.movement: s for s in shares})
        voucher.valuation_run = run
        voucher.save(update_fields=['valuation_run'])
    run.confirmed = True
    run.save(update_fields=['confirmed'])
    return run
