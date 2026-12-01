from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from core.permissions import ApiPermission
from core.responses import success
from plugins.erp_base.source_context import SourceDocumentContext
from plugins.erp_base.source_work_archive import cutoff

from .access import authorize_workshop
from .queries import dashboard, HISTORY_DAYS

LOCAL_ZONE = ZoneInfo('Asia/Shanghai')


def earliest_date(now):
    own_floor = cutoff(now).date()
    archives = SourceDocumentContext.objects.filter(
        entity='erp_production.SourceDyeWProcess', effects__work_archive__state='applied',
    ).values_list('effects__work_archive__report__cutoff', flat=True)
    dates = (parse_datetime(value) for value in archives if isinstance(value, str))
    return max(own_floor, max((item.astimezone(LOCAL_ZONE).date() for item in dates if item), default=own_floor))


class Filters(serializers.Serializer):
    date = serializers.DateField(required=False)
    machine = serializers.CharField(required=False, max_length=64)


class Board(APIView):
    permission_classes = [ApiPermission]
    daily = False

    def get(self, request):
        authorize_workshop(request)
        filters = Filters(data=request.query_params)
        filters.is_valid(raise_exception=True)
        now = timezone.now().astimezone(LOCAL_ZONE)
        today = now.date()
        minimum = earliest_date(now) if self.daily else cutoff(now).date()
        day = filters.validated_data.get('date', today)
        if not self.daily and day != today:
            raise ValidationError({'date': '实时看板仅显示当前日期。'})
        if not minimum <= day <= today:
            raise ValidationError({'date': f'超出可查范围（{minimum} 至 {today}）。'})
        start = datetime.combine(day, time.min, LOCAL_ZONE)
        end = now if day == today else start + timedelta(days=1)
        result = dashboard(request.user, start, end, self.daily, filters.validated_data.get('machine'))
        return success({
            **result, 'date': day, 'today': today, 'earliest': minimum,
            'read_at': now, 'history_days': HISTORY_DAYS, 'current': day == today,
        })


class Daily(Board):
    daily = True
