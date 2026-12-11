"""Read receipt lots through existing, unambiguous business references."""
from django.apps import apps
from django.db.models import Q

from .source_business_updates import matching
from .source_context import SourceDocumentContext
from .source_execution_state import active
from .source_package_operations import explicit_gray_source


RECEIPT_TABLES = ('GrayInDetail', 'SemiInDetail')
LOT_RECEIPT_TABLES = {
    'GrayOutDetail': ('GrayInDetail',),
    'SemiOutDetail': ('SemiInDetail',),
    'CarryMaterialDetail': RECEIPT_TABLES,
}


def can_read_supplier_lot(names, detail):
    return names.allowed(detail, 'old_rece_sheet_no') and any(
        names.can_read_source(apps.get_model('erp_warehouse.SourceDye' + table),
                              ('old_rece_sheet_no', 'supplier_lot_no'))
        for table in LOT_RECEIPT_TABLES.get(detail.SOURCE_TABLE, ())
    )


def receipt_for_reference(names, batch, number, tables=RECEIPT_TABLES):
    if not (number or '').strip():
        return None
    # When a new movement references an imported receipt, its own import batch is empty.
    scopes = [{'source_batch_id': batch}]
    if batch is None:
        scopes.append({})
    for scope in scopes:
        candidates = []
        for table in tables:
            model = apps.get_model('erp_warehouse.SourceDye' + table)
            query = active(model.objects.filter(**scope))
            candidates.extend((model._meta.label, pk)
                              for pk in matching(query, ReceSheetNo=number).values_list('pk', flat=True)[:2])
            if len(candidates) > 1:
                return None
        if candidates:
            label, pk = candidates[0]
            return names.source(label, ('old_rece_sheet_no',)).filter(pk=pk).first()
    return None


def visible_field(names, item, field):
    return getattr(item, field) if item is not None and names.allowed(type(item), field) else None


def returned_receipt_origin(names, receipt):
    if receipt.source_parent_1_id is None:
        return None
    head = receipt._meta.get_field('source_parent_1').related_model
    table = 'GrayOutDetail' if receipt.SOURCE_TABLE == 'GrayInDetail' else 'SemiOutDetail'
    label = 'erp_warehouse.SourceDye' + table
    issue_id = SourceDocumentContext.objects.filter(
        entity=head._meta.label, object_id=receipt.source_parent_1_id,
        effects__material_return_origin__detail_id=receipt.pk,
        effects__material_return_origin__entity=label,
    ).values_list('effects__material_return_origin__source__id', flat=True).first()
    if issue_id is None:
        return None
    issue = active(names.source(label, ('old_rece_sheet_no',))).filter(pk=issue_id).first()
    if issue is not None:
        return receipt_for_reference(names, issue.source_batch_id, issue.old_rece_sheet_no, LOT_RECEIPT_TABLES[table])
    return None


def supplier_lot(names, receipt):
    visited = set()
    while receipt is not None:
        key = (receipt._meta.label, receipt.pk)
        if key in visited or not names.allowed(type(receipt), 'supplier_lot_no'):
            return None
        visited.add(key)
        if receipt.supplier_lot_no:
            return receipt.supplier_lot_no
        if not names.allowed(type(receipt), 'old_ori_rece_sheet_no'):
            return None
        if receipt.old_ori_rece_sheet_no:
            receipt = receipt_for_reference(names, receipt.source_batch_id, receipt.old_ori_rece_sheet_no)
        else:
            receipt = returned_receipt_origin(names, receipt)
    return None


def receipt_values(names, receipt):
    if receipt is None:
        return {}
    head = None
    if receipt.source_parent_1_id:
        model = receipt._meta.get_field('source_parent_1').related_model
        head = names.source(model._meta.label, ('old_supplier_id',)).filter(pk=receipt.source_parent_1_id).first()
    values = {
        'receipt_number': visible_field(names, receipt, 'old_rece_sheet_no'),
        'lot_no': visible_field(names, receipt, 'old_lot_no'),
        'supplier_lot_no': supplier_lot(names, receipt),
        'supplier': visible_field(names, head, 'old_supplier_id'),
    }
    return {key: value for key, value in values.items() if value}


def package_receipt(names, package):
    source = explicit_gray_source(package)
    if source is None:
        return {}
    identity = source['source']['id']
    material = names.source('erp_production.SourceDyeJobGrayRecord', ('old_rece_sheet_no',)).filter(pk=identity).first()
    if material is None:
        return {}
    return receipt_values(names, receipt_for_reference(names, material.source_batch_id, material.old_rece_sheet_no))


def job_material_lots(names, package):
    number = visible_field(names, package, 'old_job_sheet_no')
    if not (number or '').strip():
        return []
    job_label = 'erp_production.SourceDyeJobSheet'
    jobs = active(apps.get_model(job_label).objects.all())
    if package.source_parent_1_id:
        job_id = package.source_parent_1_id
    else:
        candidates = matching(jobs, SheetNo=number)
        if package.source_batch_id is not None:
            candidates = candidates.filter(source_batch_id=package.source_batch_id)
        ids = list(candidates.values_list('pk', flat=True)[:2])
        if len(ids) != 1:
            return []
        job_id = ids[0]
    job = active(names.source(job_label, ('old_sheet_no',))).filter(pk=job_id).first()
    if job is None:
        return []
    peers = matching(jobs, SheetNo=job.old_sheet_no).exclude(pk=job.pk)
    if job.source_batch_id is not None:
        peers = peers.filter(source_batch_id=job.source_batch_id)
    can_match_number = not peers.exists()

    lots = []
    for family in ('Gray', 'Semi'):
        label = 'erp_warehouse.SourceDye' + family + 'OutDetail'
        rows = active(names.source(label, ('old_job_sheet_no',)))
        links = SourceDocumentContext.objects.filter(entity=label)
        linked = links.filter(effects__execution_source__job_id=job.pk).values('object_id')
        condition = Q(pk__in=linked)
        if can_match_number:
            bound = links.filter(effects__execution_source__job_id__isnull=False).values('object_id')
            original = matching(rows.filter(source_batch_id=job.source_batch_id), JobSheetNo=job.old_sheet_no)
            condition |= Q(pk__in=original.exclude(pk__in=bound).values('pk'))
        for line in rows.filter(condition).order_by('pk'):
            reference = visible_field(names, line, 'old_rece_sheet_no')
            receipt = receipt_for_reference(names, line.source_batch_id, reference, (family + 'InDetail',))
            values = receipt_values(names, receipt)
            if lot_no := visible_field(names, line, 'old_lot_no'):
                values['lot_no'] = lot_no
            if values and values not in lots:
                lots.append(values)
    return lots
