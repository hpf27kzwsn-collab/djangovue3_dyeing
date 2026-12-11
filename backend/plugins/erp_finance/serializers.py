from rest_framework import serializers

from .models import MONEY, QUANTITY, Voucher, VoucherLine, VoucherLineAux


class LineInput(serializers.Serializer):
    account = serializers.IntegerField(min_value=1)
    summary = serializers.CharField(max_length=255, allow_blank=True, default='')
    debit = serializers.DecimalField(**MONEY, required=False)
    credit = serializers.DecimalField(**MONEY, required=False)
    currency = serializers.RegexField(r'^[A-Z]{3}$', required=False)
    original_amount = serializers.DecimalField(**MONEY, required=False)
    exchange_rate = serializers.DecimalField(**QUANTITY, required=False)
    quantity = serializers.DecimalField(**QUANTITY, required=False)
    unit_price = serializers.DecimalField(**QUANTITY, allow_null=True, required=False)
    aux_items = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=16, default=list)


class DraftInput(serializers.Serializer):
    period = serializers.IntegerField(min_value=1)
    voucher_word = serializers.IntegerField(min_value=1)
    voucher_date = serializers.DateField()
    summary = serializers.CharField(max_length=255)
    attachment_count = serializers.IntegerField(min_value=0, default=0)
    lines = LineInput(many=True, max_length=200, required=True)


class CorrectionInput(DraftInput):
    correction = serializers.ChoiceField(choices=Voucher.Correction.choices)
    lines = LineInput(many=True, max_length=200, default=list)

    def validate(self, attrs):
        if attrs['correction'] == Voucher.Correction.RED and attrs['lines']:
            raise serializers.ValidationError('红字分录由原凭证生成。')
        return attrs


class ActionInput(serializers.Serializer):
    reason = serializers.CharField(max_length=255, allow_blank=True, default='')


class BatchInput(ActionInput):
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False, max_length=200)


class PeriodInput(serializers.Serializer):
    year = serializers.IntegerField(min_value=1, max_value=9999)
    month = serializers.IntegerField(min_value=1, max_value=12)


class AuxItemInput(serializers.Serializer):
    category = serializers.IntegerField(min_value=1)
    code = serializers.CharField(max_length=40)
    name = serializers.CharField(max_length=100)


class AuxOutput(serializers.ModelSerializer):
    class Meta:
        model = VoucherLineAux
        fields = ['category', 'item', 'code', 'name']


class LineOutput(serializers.ModelSerializer):
    aux_links = AuxOutput(many=True, read_only=True)
    account_code = serializers.CharField(source='account.code', read_only=True)
    account_name = serializers.CharField(source='account.name', read_only=True)

    class Meta:
        model = VoucherLine
        fields = ['id', 'line_no', 'account', 'account_code', 'account_name', 'summary', 'debit', 'credit', 'currency', 'original_amount',
                  'exchange_rate', 'quantity', 'unit', 'unit_price', 'aux_links']


class VoucherList(serializers.ModelSerializer):
    word = serializers.CharField(source='voucher_word.name')

    class Meta:
        model = Voucher
        fields = ['id', 'period', 'voucher_word', 'word', 'draft_no', 'voucher_no', 'voucher_date', 'summary',
                  'attachment_count', 'status', 'voided_at', 'creator', 'auditor', 'poster',
                  'audited_at', 'posted_at', 'is_readonly_source', 'is_closing_pnl', 'is_opening',
                  'is_history_reference', 'correction', 'reversed_from']


class VoucherOutput(VoucherList):
    lines = LineOutput(many=True, read_only=True)

    class Meta(VoucherList.Meta):
        fields = [*VoucherList.Meta.fields, 'lines']


class VoucherFilter(serializers.Serializer):
    period = serializers.IntegerField(min_value=1, required=False)
    status = serializers.ChoiceField(choices=Voucher.Status.choices, required=False)
    search = serializers.CharField(max_length=255, required=False)


class ReportFilter(serializers.Serializer):
    period = serializers.IntegerField(min_value=1)
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)
    account = serializers.IntegerField(min_value=1, required=False)
    aux_item = serializers.IntegerField(min_value=1, required=False)
    currency = serializers.RegexField(r'^[A-Z]{3}$', required=False)
    status = serializers.ChoiceField(choices=Voucher.Status.choices, required=False)
    cash_account = serializers.IntegerField(min_value=1, required=False)
    comparison_period = serializers.IntegerField(min_value=1, required=False)
    include_unposted = serializers.BooleanField(default=False)
    span = serializers.ChoiceField(choices=('month', 'quarter', 'ytd', 'year'), default='month')
    account_level = serializers.IntegerField(min_value=1, required=False)
    descendants = serializers.BooleanField(default=False)
    aux_category = serializers.IntegerField(min_value=1, required=False)
    aux_key = serializers.RegexField(r'^\d+(\|\d+)*$', max_length=200, allow_blank=True, required=False)
    split_aux = serializers.BooleanField(default=False)
    expand_aux = serializers.BooleanField(default=False)
    axis = serializers.ChoiceField(choices=('account', 'aux'), default='account')
    axis_category = serializers.IntegerField(min_value=1, required=False)
    current = serializers.IntegerField(default=1)
    size = serializers.IntegerField(default=50)
