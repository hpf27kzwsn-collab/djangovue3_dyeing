"""采购参考价按整单刷新。只处理物料主档，不计算收发成本。"""
from contextlib import contextmanager
from contextvars import ContextVar

from django.core.exceptions import EmptyResultSet
from django.db import transaction
from django.db.models import F
from django.db.models.expressions import RawSQL
from django.db.models.functions import RTrim, Upper

from .business import persist, record, snapshot
from .models import BusinessAction
from .source_calculations import store_value
from .source_quality_reports import key, rows


def batches(codes):
    codes = sorted({key(code) for code in codes if code is not None})
    for start in range(0, len(codes), 500):
        yield codes[start:start + 500]


def latest_stuff_prices(codes, query=rows, positive=True, *, as_of=None):
    """返回以标准化物料码为键的候选价。业务码允许重复，不能只按已绑定的外键查找。"""
    prices = {}
    for chunk in batches(codes):
        details = query('StuffInDetail', 'erp_warehouse').order_by().annotate(
            material_code=Upper(RTrim('old_stuff_id')),
            receipt_code=Upper(RTrim('old_sheet_series')),
        ).filter(material_code__in=chunk)
        if positive:
            details = details.filter(old_price__gt=0)
        heads = query('StuffIn', 'erp_warehouse').order_by().filter(old_sheet_kind=13)
        if as_of is not None:
            heads = heads.filter(old_sheet_date__lte=as_of)
        # 两侧均保留传入查询的活动范围。以原业务码等值连接，在数据库内只选每料首行。
        # 仅拼接 ORM 编译的子查询，业务参数保持绑定。由外层 ORM 按原 DecimalField 读取价格。
        lines = details.values('material_code', 'receipt_code', detail_id=F('pk'))
        receipts = heads.values(receipt_code=Upper(RTrim('old_sheet_series')),
                                receipt_id=F('pk'), receipt_date=F('old_sheet_date'))
        try:
            lines_sql, lines_args = lines.query.get_compiler(using=details.db).as_sql()
            heads_sql, heads_args = receipts.query.get_compiler(using=details.db).as_sql()
        except EmptyResultSet:
            continue
        winners = RawSQL(f"""
            SELECT detail_id FROM (
                SELECT d.detail_id, ROW_NUMBER() OVER (
                    PARTITION BY d.material_code
                    ORDER BY h.receipt_date DESC NULLS LAST, h.receipt_id DESC, d.detail_id DESC
                ) AS price_rank
                FROM ({lines_sql}) d JOIN ({heads_sql}) h ON d.receipt_code = h.receipt_code
            ) ranked WHERE price_rank = 1
        """, (*lines_args, *heads_args))
        selected = details.model.objects.using(details.db).filter(pk__in=winners).order_by()
        prices.update(selected.values_list(Upper(RTrim('old_stuff_id')), 'old_price'))
    return prices


def latest_stuff_price(stuff, query=rows, positive=True):
    return latest_stuff_prices([stuff], query, positive).get(key(stuff))


def automatic_prices(materials):
    """仅在最近一次价格变动有自动回写凭据且现价仍一致时，允许回退或清理。"""
    actions = BusinessAction.objects.filter(
        entity=materials[0]._meta.label, object_id__in=[item.pk for item in materials],
    ).order_by('-pk').values_list('object_id', 'action', 'before__old_price', 'after__old_price')
    last = {}
    for pk, action, before, after in actions.iterator():
        if pk not in last and before != after:
            last[pk] = (action, after)
    return {item.pk for item in materials if item.pk in last
            and last[item.pk][0] in ('original_warehouse_trigger', 'purchase_reference_price')
            and last[item.pk][1] == snapshot(item)['old_price']}


@transaction.atomic
def refresh_prices(codes, actor, *, removed=(), explicit=False):
    current = {key(code) for code in codes if code is not None}
    removed = {key(code) for code in removed}
    for chunk in batches(current | removed):
        # 同一批物料先按主键顺序锁定，再读取采购价，避免并发保存用较旧结果覆盖新价。
        materials = list(rows('PStuff', 'erp_base').alias(
            price_code=Upper(RTrim('old_stuff_id'))).filter(
            price_code__in=chunk).select_for_update().order_by('pk'))
        if not materials:
            continue
        prices = latest_stuff_prices(chunk)
        # 仅撤销旧来源时，即使还有较早的采购记录，也不能覆盖后来人工维护的价格。
        reverting = [m for m in materials if m.old_price is not None and key(m.old_stuff_id) in removed
                     and (key(m.old_stuff_id) not in current or key(m.old_stuff_id) not in prices)]
        protected = {m.pk for m in reverting} - (automatic_prices(reverting) if reverting else set())
        for item in materials:
            price = prices.get(key(item.old_stuff_id))
            if item.pk in protected or (price is None and key(item.old_stuff_id) not in removed):
                continue
            field, value = store_value(item, 'Price', price)
            if getattr(item, field) == value:
                continue
            before = snapshot(item)
            setattr(item, field, value)
            persist(item, actor)
            record(item, 'purchase_reference_price' if explicit else 'original_warehouse_trigger',
                   before, actor, '采购参考价按有效入库刷新' if value is not None else '已无有效采购价，清除自动参考价')


_pending = ContextVar('pending_receipt_prices', default=None)


@contextmanager
def price_batch():
    """合并整单删除旧流水和重建新流水，仍在调用方的原事务内完成回写。"""
    if _pending.get() is not None:
        yield
        return
    token = _pending.set({})
    try:
        yield
        flush_prices()
    finally:
        _pending.reset(token)


def collect_prices(codes, actor, *, removed=False):
    codes = {code for code in codes if code is not None}
    if not codes:
        return
    pending = _pending.get()
    if pending is None:
        refresh_prices(() if removed else codes, actor, removed=codes if removed else ())
        return
    current, old = pending.setdefault(actor, (set(), set()))
    (old if removed else current).update(codes)


def flush_prices():
    pending = _pending.get()
    if pending:
        for actor, (codes, old) in pending.items():
            refresh_prices(codes, actor, removed=old)
        pending.clear()
