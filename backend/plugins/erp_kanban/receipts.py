"""回执只证明动作和同缸关系。重量和机台以仍然有效的报工为准。"""
import json
from decimal import Decimal, InvalidOperation

from django.db import connection
from django.db.models import BooleanField
from django.db.models.expressions import RawSQL

from plugins.erp_base.models import ProcessSwipeReceipt
from plugins.erp_base.source_context import SourceDocumentContext
from plugins.erp_production.source_models import SourceDyeWProcess

from .rounds import code


def receipts(ids, actions):
    if not ids:
        return ()
    # Match either the lead or another member, without pulling unrelated receipts into Python.
    if connection.vendor == 'postgresql':
        keys = list(map(str, ids))
        sql = """result->'work'->>'id' IN (SELECT unnest(%s::text[]))
                 OR EXISTS (SELECT FROM jsonb_array_elements(result->'vat') AS member
                            WHERE member->>'id' IN (SELECT unnest(%s::text[])))"""
    else:
        keys = json.dumps(list(ids))
        sql = """json_extract(result, '$.work.id') IN (SELECT value FROM json_each(%s))
                 OR EXISTS (SELECT 1 FROM json_each(result, '$.vat') AS member
                            WHERE json_extract(member.value, '$.id') IN (SELECT value FROM json_each(%s)))"""
    return ProcessSwipeReceipt.objects.filter(
        RawSQL(sql, (keys, keys), output_field=BooleanField()), result__action__in=actions,
    ).values_list('request_id', 'result')


def members(result):
    lead = result.get('work') or {}
    return {item['id']: item for item in [lead, *(result.get('vat') or [])] if item.get('id')}


def matches(item, number, job, sequence):
    return (code(item.get('number')) == code(number) and code(item.get('job')) == code(job)
            and item.get('sequence') == sequence and code(item.get('process')) == 'GX07'
            and code(item.get('station')) == '06')


def pair_starts(records):
    paired = set()
    for request, result in receipts(records, ['start']):
        group = members(result)
        for pk in group.keys() & records.keys():
            row = records[pk]
            if not matches(group[pk], row['old_wprocess_no'], row['old_job_sheet_no'], row['old_process_no']):
                continue
            if pk in paired:
                row['issue'] = '开工回执关联冲突'
            paired.add(pk)
            if len(group) > 1:
                row.update(vat=str(request), members=frozenset(group))
    return paired


def finish_evidence(completed):
    partial = set(SourceDocumentContext.objects.filter(
        entity=SourceDyeWProcess._meta.label, object_id__in=completed,
        effects__work_plan_progress__keep_plan_open=True,
    ).values_list('object_id', flat=True))
    shared = {}
    for request, result in receipts(completed, ['finish', 'partial']):
        group = members(result)
        for pk in group.keys() & completed.keys():
            event = completed[pk]
            if not matches(group[pk], event.number, event.card, event.process_no):
                continue
            if result['action'] == 'partial':
                partial.add(pk)
            elif len(group) > 1:
                shared[pk] = None if pk in shared else (request, group, result)
    return partial, shared


def vat_weight(exits, shared):
    """Require an exact set of verified completion rows before disclosing a total."""
    proofs = [shared[e.id] for e in exits if e.id in shared]
    if not proofs:
        return {}, ''
    if (len(proofs) != len(exits) or not all(proofs) or len({p[0] for p in proofs}) != 1
            or set(proofs[0][1]) != {e.id for e in exits}):
        return {}, '合缸完工关联待核对'
    _, group, result = proofs[0]
    if result.get('total_weight') is None:
        return {}, ''
    try:
        total = Decimal(result['total_weight'])
        allocated = None if any(e.weight is None for e in exits) else sum(e.weight for e in exits)
        remaining = None if allocated is None else total - allocated
        changed = (remaining is None or remaining != Decimal(result['remaining'])
                   or any(Decimal(group[e.id]['weight'] or '0') != e.weight for e in exits))
    except (InvalidOperation, KeyError, TypeError):
        return {}, '合缸回执重量待核对'
    return {'total': total, 'allocated': allocated, 'remaining': remaining}, '分卡重量已变更，待核对' if changed else ''
