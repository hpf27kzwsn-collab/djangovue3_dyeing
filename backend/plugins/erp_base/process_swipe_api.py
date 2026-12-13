from decimal import Decimal
from types import SimpleNamespace

from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from core.permissions import ApiPermission
from core.responses import success
from . import process_swipe, process_swipe_field, process_swipe_labels, process_swipe_operations, process_swipe_queries
from .process_swipe_menu import API_ROOT


class StationInput(serializers.Serializer):
    station = serializers.ChoiceField(choices=tuple(process_swipe.STATION_PROCESSES))


class HistoryInput(StationInput):
    job = serializers.IntegerField(min_value=1, required=False)
    shift = serializers.IntegerField(min_value=1, required=False)
    start = serializers.DateTimeField(required=False)
    end = serializers.DateTimeField(required=False)

    def validate(self, attrs):
        if ('start' in attrs) != ('end' in attrs) or ('start' in attrs and attrs['start'] >= attrs['end']):
            raise serializers.ValidationError({'end': '请填写有效的起止时间。'})
        return attrs


class LookupInput(StationInput):
    station = serializers.ChoiceField(choices=tuple(process_swipe.STATION_PROCESSES), required=False)
    lookup = serializers.ChoiceField(choices=('stations', 'employee', 'team', 'card', 'machines'))
    mode = serializers.ChoiceField(choices=('card', 'code'), default='card')
    value = serializers.CharField(max_length=100, required=False, trim_whitespace=False)
    employee = serializers.IntegerField(min_value=1, required=False)
    shift = serializers.IntegerField(min_value=1, required=False)
    job = serializers.IntegerField(min_value=1, required=False)
    process = serializers.IntegerField(min_value=1, required=False)

    def validate(self, attrs):
        lookup = attrs['lookup']
        required = {
            'stations': (), 'employee': ('station', 'value'), 'team': ('station', 'employee', 'shift'),
            'card': ('station', 'employee', 'shift', 'job' if 'job' in attrs else 'value'),
            'machines': ('station', 'employee', 'shift', 'job', 'process'),
        }[lookup]
        errors = {field: '请先填写或选择。' for field in required if field not in attrs}
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class VatMember(serializers.Serializer):
    job = serializers.IntegerField(min_value=1)
    process = serializers.IntegerField(min_value=1)
    weight = serializers.DecimalField(max_digits=10,decimal_places=3,min_value=Decimal(0),allow_null=True,default=None)


class SubmitInput(StationInput):
    request_id = serializers.UUIDField()
    employee = serializers.IntegerField(min_value=1)
    shift = serializers.IntegerField(min_value=1)
    job = serializers.IntegerField(min_value=1)
    process = serializers.IntegerField(min_value=1)
    action = serializers.ChoiceField(choices=process_swipe.SWIPE_ACTIONS)
    companions = VatMember(many=True,required=False)
    total_weight = serializers.DecimalField(max_digits=10,decimal_places=3,min_value=Decimal(0),required=False)
    machine = serializers.CharField(max_length=20, allow_null=True, default=None)
    rolls = serializers.DecimalField(max_digits=8, decimal_places=3, min_value=Decimal(0), allow_null=True, default=None)
    weight = serializers.DecimalField(max_digits=10, decimal_places=3, min_value=Decimal(0), allow_null=True, default=None)
    members = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False, required=False)


class Workstation(APIView):
    permission_classes = [ApiPermission]

    def post(self, request):
        # Card identifiers belong in the body, outside browser URLs and access logs.
        form = LookupInput(data=request.data)
        form.is_valid(raise_exception=True)
        return success(process_swipe.configure(request, form.validated_data))


class History(APIView):
    permission_classes = [ApiPermission]

    def get(self, request):
        form = HistoryInput(data=request.query_params)
        form.is_valid(raise_exception=True)
        actions = {action: ApiPermission().has_permission(SimpleNamespace(
            user=request.user, path=API_ROOT + action + '/', method='POST'), self)
            for action in ('correction', 'withdrawal', 'inspection', 'shift-transfer')}
        return success({**process_swipe.history(request, form.validated_data), 'actions': actions})


class Submit(APIView):
    permission_classes = [ApiPermission]

    def post(self, request):
        form = SubmitInput(data=request.data)
        form.is_valid(raise_exception=True)
        result = process_swipe.submit(request, form.validated_data)
        return success(result, '已返回原提交结果' if result['replayed'] else '已保存工序报工')


class LocationInput(StationInput):
    employee = serializers.IntegerField(min_value=1)
    shift = serializers.IntegerField(min_value=1)


class AttendanceInput(LocationInput):
    shift = serializers.IntegerField(min_value=1, required=False)


class ClockInput(AttendanceInput):
    request_id = serializers.UUIDField()
    direction = serializers.ChoiceField(choices=('in', 'out'))

    def validate(self, attrs):
        if attrs['direction'] == 'in' and 'shift' not in attrs:
            raise serializers.ValidationError({'shift': '签到前请确认有效班组。'})
        return attrs


class RegistrationInput(LocationInput):
    request_id = serializers.UUIDField()
    job = serializers.IntegerField(min_value=1)
    rolls = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal(0), allow_null=True, default=None)
    weight = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal(0), allow_null=True, default=None)
    remarks = serializers.CharField(max_length=512, allow_blank=True, default='')


class LabelInput(LocationInput):
    job = serializers.IntegerField(min_value=1)
    template = serializers.ChoiceField(choices=process_swipe_labels.LABELS, default='H121')
    grade = serializers.CharField(max_length=20, allow_blank=True, default='')


class IssueLabelInput(LabelInput):
    request_id = serializers.UUIDField()
    copies = serializers.IntegerField(min_value=1, max_value=500)


class LabelPdfInput(LabelInput):
    download = serializers.BooleanField(default=False)
    copies = serializers.IntegerField(min_value=1, max_value=500, required=False)


class IssuedLabelPdfInput(serializers.Serializer):
    request_id = serializers.UUIDField()
    download = serializers.BooleanField(default=False)


class WithdrawalInput(StationInput):
    request_id = serializers.UUIDField()
    work = serializers.IntegerField(min_value=1)
    revision = serializers.DateTimeField()
    reason = serializers.CharField(max_length=500)


class CorrectionInput(WithdrawalInput):
    rolls = serializers.DecimalField(max_digits=8, decimal_places=3, min_value=Decimal(0), allow_null=True)
    weight = serializers.DecimalField(max_digits=10, decimal_places=3, min_value=Decimal(0), allow_null=True)

    def validate(self, attrs):
        if attrs['rolls'] is None and attrs['weight'] is None:
            raise serializers.ValidationError({'quantity': '请填写更正后的粒数或重量。'})
        return attrs


def validated(serializer, data):
    form = serializer(data=data)
    form.is_valid(raise_exception=True)
    return form.validated_data


class WorkstationOperation(APIView):
    permission_classes = [ApiPermission]
    input_class = None
    operation = None
    perform = None

    def post(self, request):
        data = validated(self.input_class, request.data)
        return success(process_swipe.once(request, data, self.perform, self.operation))


class Attendance(WorkstationOperation):
    input_class = ClockInput
    operation = 'attendance'
    perform = staticmethod(process_swipe_operations.clock)

    def get(self, request):
        return success(process_swipe_operations.attendance_status(request, validated(AttendanceInput, request.query_params)))


class Registration(WorkstationOperation):
    input_class = RegistrationInput
    operation = 'registration'
    perform = staticmethod(process_swipe_operations.dye_registration)


class Label(WorkstationOperation):
    input_class = IssueLabelInput
    operation = 'label'
    perform = staticmethod(process_swipe_labels.issue)

    def post(self, request):
        data = validated(IssueLabelInput, request.data)
        return success({**process_swipe.once(request, data, self.perform, self.operation),
                        'request_id': str(data['request_id'])})

    def get(self, request):
        if request.query_params.get('pdf') == 'true':
            schema = IssuedLabelPdfInput if 'request_id' in request.query_params else LabelPdfInput
            return process_swipe_labels.pdf(request, validated(schema, request.query_params))
        return success(process_swipe_labels.preview(request, validated(LabelInput, request.query_params)))


class Correction(WorkstationOperation):
    input_class = CorrectionInput
    operation = 'correction'
    perform = staticmethod(process_swipe_operations.correct)


class Withdrawal(WorkstationOperation):
    input_class = WithdrawalInput
    operation = 'withdrawal'
    perform = staticmethod(process_swipe_operations.withdraw)


class QueryInput(StationInput):
    kind = serializers.ChoiceField(choices=('plan', 'batch', 'vehicle'))
    mode = serializers.ChoiceField(choices=('process', 'card', 'main'), default='process')
    job = serializers.IntegerField(min_value=1, required=False)
    order = serializers.CharField(max_length=20, required=False)
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)
    process = serializers.CharField(max_length=10, required=False)
    machine = serializers.CharField(max_length=20, required=False)
    vehicle = serializers.CharField(max_length=100, required=False)
    place = serializers.CharField(max_length=100, required=False)

    def validate(self, attrs):
        if ('start' in attrs) != ('end' in attrs) or ('start' in attrs and attrs['start'] > attrs['end']):
            raise serializers.ValidationError({'end': '请填写有效的起止日期。'})
        if attrs['kind'] == 'batch' and not ('job' in attrs or 'order' in attrs):
            raise serializers.ValidationError({'order': '请输入订单号或扫描工卡再查同批。'})
        if attrs['kind'] == 'vehicle' and not (attrs.get('vehicle') or attrs.get('place')):
            raise serializers.ValidationError({'vehicle': '请填写车号或区号。'})
        return attrs


class FieldOptionsInput(StationInput):
    kind = serializers.ChoiceField(choices=('inspection', 'shift'))
    work = serializers.IntegerField(min_value=1)
    shift = serializers.IntegerField(min_value=1, required=False)


class InspectionInput(StationInput):
    request_id = serializers.UUIDField()
    work = serializers.IntegerField(min_value=1)
    revision = serializers.DateTimeField()
    inspection = serializers.IntegerField(min_value=1, required=False)
    inspection_revision = serializers.DateTimeField(required=False)
    mode = serializers.ChoiceField(choices=('自检', '互检'), required=False)
    issue = serializers.CharField(max_length=100, required=False)
    description = serializers.CharField(max_length=80, required=False)
    result = serializers.CharField(max_length=200, allow_blank=True, default='')
    rolls = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal(0), allow_null=True, default=None)
    weight = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal(0), allow_null=True, default=None)

    def validate(self, attrs):
        fields = ('inspection_revision', 'result') if 'inspection' in attrs else ('mode', 'issue', 'description')
        errors = {field: '请填写该项。' for field in fields if not attrs.get(field)}
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class ShiftTransferInput(WithdrawalInput):
    shift = serializers.IntegerField(min_value=1)
    employee = serializers.IntegerField(min_value=1)


class Queries(APIView):
    permission_classes = [ApiPermission]

    def get(self, request):
        return success(process_swipe_queries.search(request, validated(QueryInput, request.query_params)))


class FieldOptions(APIView):
    permission_classes = [ApiPermission]

    def get(self, request):
        data = validated(FieldOptionsInput, request.query_params)
        action = 'inspection' if data['kind'] == 'inspection' else 'shift-transfer'
        if not ApiPermission().has_permission(SimpleNamespace(
                user=request.user, path=API_ROOT + action + '/', method='POST'), self):
            self.permission_denied(request)
        return success(process_swipe_field.options(request, data))


class Inspection(WorkstationOperation):
    input_class = InspectionInput
    operation = 'inspection'
    perform = staticmethod(process_swipe_field.inspect_work)


class ShiftTransfer(WorkstationOperation):
    input_class = ShiftTransferInput
    operation = 'shift-transfer'
    perform = staticmethod(process_swipe_field.transfer_shift)


class RecoveryInput(serializers.Serializer):
    request_id = serializers.UUIDField()
    operation = serializers.ChoiceField(choices=('submit', Attendance.operation, Registration.operation,
        Label.operation, Correction.operation, Withdrawal.operation, Inspection.operation, ShiftTransfer.operation))


class Recover(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        data = validated(RecoveryInput, request.query_params)
        original = SimpleNamespace(user=request.user, path=API_ROOT + data['operation'] + '/', method='POST')
        if not ApiPermission().has_permission(original, self):
            self.permission_denied(request)
        return success(process_swipe.recover(request, data))
