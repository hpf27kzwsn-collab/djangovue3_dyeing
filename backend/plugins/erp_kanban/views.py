from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Min
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from core.permissions import ApiPermission
from core.responses import success
from plugins.erp_base.source_context import SourceDocumentContext
from plugins.erp_base.source_execution_state import active
from plugins.erp_base.source_work_archive import cutoff
from plugins.erp_production.source_models import SourceDyeWProcess

from .access import authorize_workshop
from .queries import dashboard, HISTORY_DAYS

LOCAL_ZONE = ZoneInfo('Asia/Shanghai')


def earliest_date(now):
    archives = SourceDocumentContext.objects.filter(
        entity='erp_production.SourceDyeWProcess', effects__work_archive__state='applied',
    ).values_list('effects__work_archive__report__cutoff', flat=True)
    dates = (parse_datetime(value) for value in archives if isinstance(value, str))
    archive_floor = max((item.astimezone(LOCAL_ZONE).date() for item in dates if item), default=None)
    first_work = active(SourceDyeWProcess.objects.filter(
        old_station_id='06', old_process_id='GX07',
    )).aggregate(first=Min('old_start_time'))['first']
    floor = min(first_work.astimezone(LOCAL_ZONE).date(), cutoff(now).date()) if first_work else cutoff(now).date()
    return max(floor, archive_floor) if archive_floor else floor


class Filters(serializers.Serializer):
    view = serializers.ChoiceField(choices=['exits', 'waiting'], required=False)
    as_of = serializers.DateTimeField(required=False)
    page = serializers.IntegerField(min_value=1, required=False)
    page_size = serializers.IntegerField(min_value=1, max_value=100, required=False)
    class_id = serializers.CharField(required=False, max_length=64)
    shift = serializers.CharField(required=False, max_length=64)
    card = serializers.CharField(required=False, max_length=100)
    result = serializers.ChoiceField(choices=['normal', 'abnormal', 'pause', 'review'], required=False)
    subset = serializers.ChoiceField(choices=['past', 'unassigned', 'uncertain'], required=False)
    slot = serializers.CharField(required=False, max_length=100)
    date = serializers.DateField(required=False)
    machine = serializers.CharField(required=False, max_length=64)


class Board(APIView):
    permission_classes = [ApiPermission]
    daily = False

    def get(self, request):
        authorize_workshop(request)
        filters = Filters(data=request.query_params)
        filters.is_valid(raise_exception=True)
        params = filters.validated_data
        view = params.get('view')
        if view and view != ('exits' if self.daily else 'waiting'):
            raise ValidationError({'view': '当前页面不支持此明细。'})
        if view != 'exits' and params.keys() & {'class_id', 'shift', 'card', 'result'}:
            raise ValidationError('请在出缸明细中筛选报工。')
        if view != 'waiting' and params.keys() & {'slot', 'subset'}:
            raise ValidationError('请在待开工清单中筛选排程。')
        now = timezone.now().astimezone(LOCAL_ZONE)
        today = now.date()
        minimum = earliest_date(now) if self.daily else cutoff(now).date()
        day = filters.validated_data.get('date', today)
        if not self.daily and day != today:
            raise ValidationError({'date': '实时看板仅显示当前日期。'})
        if not minimum <= day <= today:
            raise ValidationError({'date': f'超出可查范围（{minimum} 至 {today}）。'})
        start = datetime.combine(day, time.min, LOCAL_ZONE)
        read_at = params.get('as_of', now).astimezone(LOCAL_ZONE)
        if read_at > now or read_at.date() < day:
            raise ValidationError({'as_of': '读取时间超出查询范围。'})
        end = min(read_at, start + timedelta(days=1))
        result = dashboard(request.user, start, end, self.daily, params.get('machine'), params)
        return success({
            **result, 'date': day, 'today': today, 'earliest': minimum,
            'read_at': read_at, 'history_days': HISTORY_DAYS, 'current': day == today,
        })


class Daily(Board):
    daily = True
