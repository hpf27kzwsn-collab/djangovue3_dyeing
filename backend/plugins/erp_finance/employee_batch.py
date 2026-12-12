from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework import serializers

from plugins.erp_oa import finance_bridge as oa
from plugins.erp_oa.models import OaInstance
from . import oa_adapter as adapter
from .models import Account, CashBankJournal


class Selection(serializers.Serializer):
    id = serializers.IntegerField(min_value=1)
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0))
    receipt = serializers.CharField(max_length=80, allow_blank=True, default='')


class BatchInput(serializers.Serializer):
    mode = serializers.ChoiceField(choices=['aggregate', 'individual', 'offset'])
    batch_no = serializers.CharField(max_length=80, allow_blank=True, default='')
    summary = serializers.CharField(max_length=255, default='员工批量付款')
    items = Selection(many=True, allow_empty=False)


@transaction.atomic
def process(actor, payload, *, confirm):
    serializer = BatchInput(data=payload)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    mode, batch = data['mode'], data['batch_no']
    items = {row['id']: row for row in data['items']}
    if len(items) != len(data['items']):
        raise ValidationError('申请单不能重复选择。')
    first = adapter.open_request(min(items), actor, lock=True)
    book = first.finance.book
    loans = oa.OaLoanOffset.objects.filter(claim__instance_id__in=items).values_list('loan_id', flat=True)
    locked = OaInstance.objects.select_for_update().filter(pk__in=set(items).union(loans)).order_by('pk')
    instances = {row.pk: row for row in locked}
    used = defaultdict(Decimal)
    groups = defaultdict(list)
    for pk, row in items.items():
        obj = instances.get(pk)
        if not obj or obj.template.finance_kind not in ('loan', 'expense') or obj.finance.book_id != book.pk:
            raise ValidationError('只能选择同账套的员工借款和费用报销。')
        form, permission, day, word, period, cash, actual, lines, _, _ = adapter.payment_plan(obj, actor, payload)
        if actual != row['amount'] or (not actual) != (mode == 'offset'):
            raise ValidationError(f'{obj.number} 实付额或办理方式不符，请重新核对。')
        for offset in form.offsets.all():
            used[offset.loan_id] += offset.amount
        receipt = batch if mode == 'aggregate' else row['receipt'] if actual else obj.number
        if not receipt:
            raise ValidationError('请填写银行批次号或扣款流水号。')
        groups[receipt].append((obj, actual, lines[1:] if actual else lines))
    for pk, amount in used.items():
        if amount > oa.balance(instances[pk]):
            raise ValidationError(f'{instances[pk].number} 本批合计冲抵超过可用余额。')
    if cash and CashBankJournal.objects.filter(cash_account=cash, document_no__in=groups).exists():
        raise ValidationError('该资金账户已登记相同银行回单。')
    result = []
    for receipt, members in groups.items():
        if mode == 'individual' and len({obj.initiator_id for obj, _, _ in members}) > 1:
            raise ValidationError('逐笔扣款时不同员工不能共用一个流水号。')
        first = members[0][0]
        total = sum(value for _, value, _ in members)
        summary = data['summary'] if total else first.title
        lines = [adapter.cash_line(cash, 'credit', total)] if cash else []
        indexes = {}
        for obj, value, details in members:
            if obj.template.finance_kind == 'loan':
                indexes[obj.pk] = len(lines) + 1
            for line in details:
                line['summary'] = f"{obj.number} {obj.initiator} {line.get('summary') or obj.title}"[:255]
                lines.append(line)
        accounts = Account.objects.in_bulk({line['account'] for line in lines})
        result.append(dict(receipt=receipt, total=total,
            members=[dict(number=obj.number, name=str(obj.initiator), amount=amount) for obj, amount, _ in members],
            lines=[dict(row, code=accounts[row['account']].code, name=accounts[row['account']].name) for row in lines]))
        if confirm:
            entry = adapter.journal(first, actor, cash, day, total, 'credit', permission,
                                    receipt=receipt, summary=summary) if cash else None
            voucher = adapter.make_draft(first, actor, period, word, day, lines, entry, summary=summary,
                                          attachments=sum(obj.attachments.count() for obj, _, _ in members))
            by_number = {line.line_no: line for line in voucher.lines.all()}
            for obj, value, _ in members:
                adapter.record_payment(obj, actor, voucher, entry, value, day,
                                       loan_line=by_number.get(indexes.get(obj.pk)), batch_no=batch or receipt)
            result[-1]['voucher'] = voucher.pk
    return result
