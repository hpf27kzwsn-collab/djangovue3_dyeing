"""业务日期路由。无配置的账套保留现行流程。"""
from datetime import date, datetime
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from .book_scope import active_code
from .models import InventoryMode


def day_of(value):
    if isinstance(value, str):
        try:
            value = parse_datetime(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        return timezone.localdate(value) if timezone.is_aware(value) else value.date()
    return value if isinstance(value, date) else None


def modes(book=None):
    scope = {'book': book} if book is not None else {'book__code': active_code()}
    return list(InventoryMode.objects.filter(**scope).order_by('-start'))


def choose(rules, value):
    day = day_of(value)
    rule = next((m for m in rules if not day or m.start <= day), None)
    return rule if rule and rule.enabled else None


def resolve_mode(book, day):
    return choose(modes(book), day)


def legacy_only(period):
    if resolve_mode(period.book, period.starts):
        raise ValidationError('本期库存业务请通过月末计价工作台办理。')


def loose(rules, value):
    mode = choose(rules, value)
    return mode and mode.control_level != 'strict'


def pending_reason(table, values):
    from plugins.erp_base.source_inventory_queries import FAMILIES
    from plugins.erp_warehouse.counting import LEDGER_FAMILIES
    family = LEDGER_FAMILIES.get(table)
    if not family:
        return ''
    for name, title in [('BookDate', '日期'), ('WareHouseID', '仓库'), (FAMILIES[family][2], '物料')]:
        if not str(values.get(name) or '').strip():
            return f'待补{title}'
    if not any(values.get(direction + field) for direction in ['In', 'Out']
               for field, _ in FAMILIES[family][3] if field != 'Money'):
        return '待核实实收发数量'
    return ''


class PendingRevision(ValidationError):
    def __init__(self, pending):
        self.pending = pending
        super().__init__('修改内容不完整，原生效数量保留，请通过整单补录。')


def protect_matched(table, keys):
    from .models import StockSource, DispatchEvent
    from django.db.models import Q
    if not keys:
        return
    sources = StockSource.objects.filter(period__book__code=active_code(),ledger=table,ledger_pk__in=keys,active=True)
    if sources.filter(Q(allocations__invoice__status='confirmed')|Q(events__active=True)).exists() or (
            table in ('ProdStockBook','SemiStockBook') and DispatchEvent.objects.filter(
                active=True,period__book__code=active_code(),
                evidence__return_source__in=[str(k) for k in sources.values_list('pk',flat=True)]).exists()):
        raise ValidationError('收发已关联发票或签收，请先解除匹配后再改单。')


def prepare_stock(item, context, rows):
    """保留原始业务表及待补原因。已有流水的改单不能静默丢失原数量。"""
    rules = modes()
    if not any(choose(rules,row.get('BookDate')) for _,row in rows):
        return rows
    good, pending = [], []
    for index, (table, row) in enumerate(rows):
        reason = pending_reason(table, row) if choose(rules, row.get('BookDate')) else ''
        if reason:
            pending.append({'line': str(row.get('DetailNo') or index + 1), 'reason': reason})
        else:
            good.append((table, row))
    if pending and item.SOURCE_TABLE == 'StuffAllot':
        good = []
    context.effects = {**context.effects, 'pending_stock': pending}
    context.effects.pop('pending_revision',None)
    return good
