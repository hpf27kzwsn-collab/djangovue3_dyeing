"""Read-only F5 views for planning, order batches and vehicle work."""
from datetime import date, datetime, time, timedelta

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q, Value
from django.db.models.functions import Coalesce, NullIf, RTrim, Upper
from django.utils import timezone

from .process_swipe import jobs, one, rows, stations, zero_time
from .reports import Reader
from .source_business_updates import matching


LIMIT = 200


def result(query, serialize, **context):
    return {'rows': [serialize(item) for item in query[:LIMIT]], 'total': query.count(), **context}


def date_window(data):
    now = timezone.localdate()
    start, end = data.get('start') or now, data.get('end') or now
    cutoff = datetime.max if end == date.max else datetime.combine(end + timedelta(days=1), time.min)
    return timezone.make_aware(datetime.combine(start, time.min)), timezone.make_aware(cutoff)


def open_jobs(reader, *extra_fields):
    return jobs(reader, *extra_fields).filter(Q(old_sheet_status__in=(0, 1)) | Q(old_sheet_status__isnull=True))


def order_rows(reader):
    model = apps.get_model('erp_sales', 'SourceDyeOrderMain')
    return reader.source(model, ('old_sheet_no', 'old_sheet_date', 'old_customer_id', 'old_first_dlv_date'))


def order_scope(reader):
    return order_rows(reader).annotate(order_key=Upper(RTrim('old_sheet_no'))).values('order_key')


def main_plans(reader, start, end, data):
    batches = rows(reader, 'PlanMain', ('old_sheet_no', 'old_sheet_series', 'old_sheet_date')).exclude(old_sheet_status=9)
    plans = rows(reader, 'PlanDetail', ('old_sheet_series', 'old_sequence_no', 'old_order_sheet_no',
        'old_start_date', 'old_finish_date', 'old_rolls', 'old_qty', 'old_status')).alias(
        order_key=Upper(RTrim('old_order_sheet_no'))).filter(order_key__in=order_scope(reader),
            old_sheet_series__in=batches.values('old_sheet_series'), old_start_date__gte=start, old_start_date__lt=end)
    if 'job' in data:
        job = one(jobs(reader, 'old_order_sheet_no').filter(pk=data['job']), 'job', '找不到可查询的工卡。')
        plans = matching(plans, OrderSheetNo=job.old_order_sheet_no)
    plans = plans.order_by('old_start_date', 'old_sequence_no', 'pk')
    selected = list(plans[:LIMIT])
    batch_names = dict(batches.filter(old_sheet_series__in={row.old_sheet_series for row in selected})
                      .order_by('pk').values_list('old_sheet_series', 'old_sheet_no'))
    return {'rows': [{'id': row.pk, 'plan': batch_names.get(row.old_sheet_series),
        'order': row.old_order_sheet_no, 'sequence': row.old_sequence_no, 'start': row.old_start_date,
        'finish': row.old_finish_date, 'rolls': row.old_rolls, 'weight': row.old_qty, 'status': row.old_status}
        for row in selected], 'total': plans.count()}


def production_plans(reader, station, data):
    start, end = date_window(data)
    mode = data['mode']
    if mode == 'main':
        return main_plans(reader, start, end, data)
    lines = rows(reader, 'JobProcess', ('old_sheet_series', 'old_process_no', 'old_process_id', 'old_station_id',
                                      'old_wprocess_no'))
    cards = open_jobs(reader, 'old_curr_process_id')
    if 'job' in data:
        cards = cards.filter(pk=data['job'])
    if mode == 'card':
        cards = cards.filter(old_sheet_series__in=lines.filter(old_station_id=station).values('old_sheet_series'))
    names = cards.annotate(job_key=Upper(RTrim('old_sheet_no'))).values('job_key')
    model = 'ProcessSchedule' if mode == 'process' else 'JobSheetSchedule'
    fields = ('old_job_sheet_no', 'old_plan_date', 'old_start_time', 'old_finish_time', 'old_sequence_no',
              'old_status', 'old_shift_id')
    if mode == 'process':
        fields += ('old_process_id', 'old_machine_id', 'old_plan_rolls', 'old_plan_weight_qty')
    plans = rows(reader, model, fields).alias(job_key=Upper(RTrim('old_job_sheet_no')),
        event=Coalesce(NullIf('old_start_time', Value(zero_time())), 'old_plan_date')).filter(
            job_key__in=names, event__gte=start, event__lt=end)
    if mode == 'process':
        plans = plans.alias(process_key=Upper(RTrim('old_process_id')))
        matching_cards = cards.alias(job_key=Upper(RTrim('old_sheet_no'))).filter(
            job_key=OuterRef(OuterRef('job_key')))
        pending = lines.alias(report_key=RTrim('old_wprocess_no'), process_key=Upper(RTrim('old_process_id'))).filter(
            old_station_id=station, old_sheet_series__in=matching_cards.values('old_sheet_series'),
            old_process_no=OuterRef('old_process_no'), process_key=OuterRef('process_key')).filter(
                Q(report_key__isnull=True) | Q(report_key=''))
        plans = plans.filter(Exists(pending))
        if 'process' in data:
            plans = matching(plans, ProcessID=data['process'])
        if 'machine' in data:
            plans = matching(plans, MachineID=data['machine'])
    plans = plans.order_by('event', 'old_sequence_no', 'pk')
    selected = list(plans[:LIMIT])
    numbers = {row.old_job_sheet_no.rstrip().upper() for row in selected if row.old_job_sheet_no}
    details = {card.old_sheet_no.rstrip().upper(): card for card in cards.alias(
        job_key=Upper(RTrim('old_sheet_no'))).filter(job_key__in=numbers).order_by('pk')}

    def serialize(plan):
        card = details.get(plan.old_job_sheet_no.rstrip().upper())
        return {'id': plan.pk, 'job': plan.old_job_sheet_no, 'sequence': plan.old_sequence_no,
                'start': plan.old_plan_date if plan.old_start_time in (None, zero_time()) else plan.old_start_time,
                'finish': plan.old_finish_time if plan.old_finish_time != zero_time() else None,
                'shift': plan.old_shift_id, 'status': plan.old_status, 'job_id': card.pk if card else None,
                'process': plan.old_process_id if mode == 'process' else card.old_curr_process_id if card else None,
                'machine': plan.old_machine_id if mode == 'process' else None,
                'rolls': plan.old_plan_rolls if mode == 'process' else None,
                'weight': plan.old_plan_weight_qty if mode == 'process' else None,
                'color': card.old_color_num if card else None}

    return {'rows': [serialize(plan) for plan in selected], 'total': plans.count()}


def same_batch(reader, data):
    scoped_cards = jobs(reader, 'old_order_sheet_no', 'old_lot_no', 'old_prod_id')
    source = None
    order = data.get('order')
    if not order:
        source = one(scoped_cards.filter(pk=data['job']), 'job', '找不到可查询的工卡。')
        order = (source.old_order_sheet_no or '').strip()
    if not order:
        raise ValidationError({'job': '该工卡未关联订单，无法查询同批。'})
    sale = matching(order_rows(reader), SheetNo=order).order_by('pk').first()
    cards = matching(scoped_cards.exclude(old_sheet_status=9), OrderSheetNo=order).order_by('old_sheet_no', 'pk')
    return result(cards, lambda card: {'id': card.pk, 'job': card.old_sheet_no, 'lot': card.old_lot_no,
        'product': card.old_prod_id, 'color': card.old_color_num, 'rolls': card.old_pre_rolls,
        'weight': card.old_pre_vat_qty, 'status': card.old_sheet_status},
        order=order, customer=sale.old_customer_id if sale else source.old_customer_id if source else None)


def vehicles(reader, station, data):
    start, end = date_window(data)
    cards = jobs(reader).exclude(old_sheet_status=9)
    query = rows(reader, 'JobProcess', ('old_sheet_series', 'old_vehicle_no', 'old_place', 'old_station_id',
            'old_process_id', 'old_process_no', 'old_machine_id', 'old_start_time', 'old_end_time', 'old_status')).alias(
        active_until=Coalesce(NullIf('old_end_time', Value(zero_time())), Value(timezone.now()))).filter(
        old_station_id=station, old_sheet_series__in=cards.values('old_sheet_series'),
        old_start_time__gt=zero_time(), old_start_time__lt=end, active_until__gte=start)
    for field, source in (('vehicle', 'VehicleNo'), ('place', 'Place')):
        if field in data:
            query = matching(query, **{source: data[field]})
    query = query.order_by('-old_start_time', 'pk')
    selected = list(query[:LIMIT])
    series = {line.old_sheet_series for line in selected}
    headers = {row.old_sheet_series: row for row in cards.filter(old_sheet_series__in=series).order_by('pk')}
    return {'rows': [{'id': line.pk, 'job': headers[line.old_sheet_series].old_sheet_no,
        'job_id': headers[line.old_sheet_series].pk, 'process': line.old_process_id, 'sequence': line.old_process_no,
        'vehicle': line.old_vehicle_no, 'place': line.old_place, 'machine': line.old_machine_id,
        'start': line.old_start_time, 'finish': line.old_end_time if line.old_end_time != zero_time() else None,
        'status': line.old_status} for line in selected if line.old_sheet_series in headers], 'total': query.count()}


def search(request, data):
    reader = Reader(request)
    station = one(stations(reader, timezone.now()).filter(old_code=data['station']), 'station', '请选择启用的站别。')
    if data['kind'] == 'batch':
        return same_batch(reader, data)
    if data['kind'] == 'vehicle':
        return vehicles(reader, station.old_code, data)
    return production_plans(reader, station.old_code, data)
