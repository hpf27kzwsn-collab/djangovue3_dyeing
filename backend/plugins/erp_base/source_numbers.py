"""明确翻译旧编号模式；原号及完整原键由历史导入保持。"""
import hashlib
import json
import re
from uuid import uuid4
from django.core.exceptions import ValidationError
from django.db.models import Max
from django.utils import timezone
from .business import persist, locked
from .source_sequences import SourceIdentitySequence


def sequence_namespace(model, key, scope):
    code = json.dumps(scope, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return model._meta.label + '.' + key + ':' + hashlib.sha256(code.encode()).hexdigest()[:32]


def reserve(item, key, scope, initial, actor):
    namespace = sequence_namespace(type(item), key, scope)
    sequence, created = SourceIdentitySequence.objects.get_or_create(namespace=namespace,
        defaults={'last_number': 0, 'creator': actor, 'modifier': actor})
    sequence = locked(sequence)
    if created:
        sequence.last_number = initial()
    sequence.last_number += 1
    persist(sequence, actor)
    return sequence.last_number


def integer(value, field):
    try:
        return int(str(value))
    except ValueError as error:
        raise ValidationError({field: '现有原号的数值部分不能按本编号规则递增，请明确录入新号。'}) from error


def numeric_tails(pool, key, prefix):
    for value in pool.exclude(**{key+'__isnull': True}).values_list(key, flat=True).iterator():
        tail = value[len(prefix):].strip()
        if re.fullmatch(r'[+-]?[0-9]+', tail):
            yield int(tail)


def sync_imported_autoadd(model, batch):
    from .source_entry_registry import ENTRY_RULES

    fields = {(model.SOURCE_FIELDS[old], rule['Prefix'] or '')
              for entry in ENTRY_RULES.get(model._meta.label, {}).values()
              for old, rule in entry['number_fields'].items() if rule['FieldKind'] == 'AutoAdd'}
    for key, prefix in fields:
        if model._meta.get_field(key).get_internal_type() != 'CharField':
            continue
        namespace = sequence_namespace(model, key, {'kind': 'AutoAdd', 'prefix': prefix})
        counter = SourceIdentitySequence.objects.filter(namespace=namespace)
        if counter.exists():
            pool = model.objects.filter(source_batch=batch, **{key+'__startswith': prefix})
            highest = max(numeric_tails(pool, key, prefix), default=None)
            if highest is not None:
                counter.filter(last_number__lt=highest).update(last_number=highest, update_datetime=timezone.now())


def owner_scope(item, key):
    return {item.SOURCE_FIELDS[old]: getattr(item, item.SOURCE_FIELDS[old]) for old in item.SOURCE_KEY
            if item.SOURCE_FIELDS[old] != key}


def generate(item, old, rule, actor, at):
    key = item.SOURCE_FIELDS[old]
    from .source_entry_registry import ENTRY_RULES
    from .numbering import generate_for_entry
    entry = next((name for name, definition in ENTRY_RULES.get(item._meta.label, {}).items()
                  if definition['number_fields'].get(old) is rule), None)
    number = generate_for_entry(item, key, entry)
    if number is not None:
        return number
    kind = rule['FieldKind']
    if kind == 'Guid':
        value = str(uuid4())
    elif kind == 'FollowSeries':
        series_key=next(field for name,field in item.SOURCE_FIELDS.items() if name.casefold()=='sheetseries')
        value = getattr(item,series_key)
    elif kind == 'AutoAdd_Time':
        clock = int(at.strftime('%Y%m%d%H%M%S') + f'{at.microsecond // 1000:03d}')
        value = reserve(item, key, {'kind': kind}, lambda: clock - 1, actor)
        namespace = sequence_namespace(type(item), key, {'kind':kind})
        sequence = locked(SourceIdentitySequence.objects.get(namespace=namespace))
        if value < clock:
            sequence.last_number = clock
            persist(sequence, actor)
            value = clock
        value = str(value)
    elif kind == 'DateCode':
        year_width = max(2, min(4, 4 if rule['YearCode'] is None else rule['YearCode']))
        prefix = '' if rule['Prefix'] is None else rule['Prefix']
        date_prefix = prefix + at.strftime('%Y')[-year_width:] + (rule['YearMonthSplit'] or '') + at.strftime('%m') + (rule['MonthDaySplit'] or '') + at.strftime('%d') + (rule['DayQueueSplit'] or '')
        width = 3 if rule['EndCode'] is None else 2 if rule['EndCode'] == '' else int(rule['EndCode'])
        def initial():
            suffixes = type(item).objects.filter(**{key + '__startswith': date_prefix}).values_list(key, flat=True)
            return max((integer(value[len(date_prefix):], key) for value in suffixes), default=0)
        number = reserve(item, key, {'kind': kind, 'prefix': date_prefix}, initial, actor)
        # 保留完整新序号，避免旧RIGHT截断后重复；该差异单独登记。
        value = date_prefix + str(number).zfill(width)
    elif kind in ['SeriesAndRowNo', 'SheetRowNo', 'RowNo', 'AutoAdd_Local', 'AutoAdd_LocalPlusPrev', 'AutoAdd_LocalPlusPrev_LEFT']:
        scope = owner_scope(item, key)
        width = 2 if not rule['FixedLength'] or rule['FixedLength'] <= 0 else rule['FixedLength']
        series = str(getattr(item,next(field for name,field in item.SOURCE_FIELDS.items() if name.casefold()=='sheetseries'))) if kind == 'SeriesAndRowNo' else ''
        prefix = (rule['Prefix'] or '') if kind in ['AutoAdd_LocalPlusPrev', 'AutoAdd_LocalPlusPrev_LEFT'] else ''
        def initial():
            query = type(item).objects.filter(**scope)
            if kind == 'SeriesAndRowNo':
                from .source_business_updates import matching
                series_old=next(name for name in item.SOURCE_FIELDS if name.casefold()=='sheetseries')
                query=matching(query,**{series_old:getattr(item,item.SOURCE_FIELDS[series_old])})
            if prefix:
                query = query.filter(**{key + '__startswith': prefix})
            values = query.values_list(key, flat=True)
            # 同父单的非数值原号仍报出，不能按编号字符串前缀筛掉异常行。
            def suffix(value):
                text=str(value)
                if kind == 'SeriesAndRowNo':return text[len(series)+1:] if text[:len(series)+1].upper()==(series+'-').upper() else text
                return text[len(prefix):]
            return max((integer(suffix(value), key)
                        for value in values if value not in [None, '']), default=0)
        number = reserve(item, key, {'kind': kind, 'scope': scope, 'series': series, 'prefix': prefix}, initial, actor)
        value = (series + '-' if kind == 'SeriesAndRowNo' else prefix) + str(number).zfill(width)
    elif kind == 'AutoAdd':
        prefix = rule['Prefix'] or ''
        width = max(6, rule['FixedLength'] or 2)
        def initial():
            pool = type(item).objects.filter(**{key + '__startswith': prefix})
            maximum = pool.aggregate(value=Max(key))['value']
            number = 0 if maximum in [None, ''] else integer(str(maximum)[len(prefix):], key)
            if item._meta.get_field(key).get_internal_type() == 'CharField':
                number = max(number, max(numeric_tails(pool, key, prefix), default=number))
            return number
        number = reserve(item, key, {'kind': kind, 'prefix': prefix}, initial, actor)
        value = prefix + str(number).zfill(width)
    else:
        raise ValidationError({key: '本字段的原编号模式尚未明确实现：' + str(kind)})
    return item._meta.get_field(key).to_python(value)
