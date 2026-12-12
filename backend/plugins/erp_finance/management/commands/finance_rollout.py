"""Check the active book without posting, regenerating or rewriting historical vouchers."""
import json
from datetime import datetime

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Exists, OuterRef

from ...book_scope import active_code
from ...initialize import load
from ...models import (AccountBook, MaterialPolicy, PartnerBinding, ReceiptDecision, VoucherGenerationLog)
from ...source_adapters import SOURCES, source_queryset


class Command(BaseCommand):
    help = '检查业务账套、科目、历史往来及待确认入库。默认只读。'

    def add_arguments(self, parser):
        parser.add_argument('--month', required=True, help='待检查的月份，YYYY-MM')
        parser.add_argument('--install', action='store_true', help='执行现有财务初始化，补充菜单、规则和科目')
        parser.add_argument('--book')
        parser.add_argument('--database-name')

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            start = datetime.strptime(options['month'], '%Y-%m').date()
        except ValueError as exc:
            raise CommandError('月份格式应为 YYYY-MM。') from exc
        db = str(connection.settings_dict['NAME'])
        code = active_code()
        if options['book'] and options['book'] != code:
            raise CommandError('目标账套与 ERP_FINANCE_BOOK 不一致。')
        if options['database_name'] and options['database_name'] != db:
            raise CommandError('目标数据库名称与运行环境不一致。')
        book = AccountBook.objects.filter(code=code).first()
        if book is None:
            raise CommandError('未找到已配置业务账套，禁止自动新建。')
        if options['install']:
            if (options['book'], options['database_name']) != (code, db):
                raise CommandError('安装时必须同时指定 --book 和 --database-name。')
            load()
        expected = {'140301', '140302', '140303', '1405', '1406', '220201', '220202',
                    '2204', '222106', '500101', '600101', '600102', '640101', '640102'}
        available = set(book.account_set.filter(enabled=True, children__isnull=True).values_list('code', flat=True))
        missing = sorted(expected - available)
        if options['install'] and missing:
            raise CommandError(f'未能建齐可用末级科目，已回滚初始化，请核实历史占用和科目结构 {missing}')
        source = SOURCES['stuff-in'].head
        receipts = source_queryset(apps.get_model(source), None).filter(
            old_sheet_kind__in=[11, 13], old_sheet_date__year=start.year, old_sheet_date__month=start.month)
        logs = VoucherGenerationLog.objects.filter(voucher__book=book, is_active=True)
        pending = receipts.exclude(Exists(ReceiptDecision.objects.filter(book=book, head=OuterRef('pk')))).exclude(
            Exists(logs.filter(source_model=source, source_pk=OuterRef('pk'), rule__code='stuff-in')))
        result = {
            '数据库': db, '账套': code, '月份': start.strftime('%Y-%m'), '已执行初始化': options['install'],
            '启用日期': book.opening_date, '自动制证': book.auto_voucher, '缺少或不可用末级科目': missing,
            '历史往来缺主键': logs.filter(partner__gt='', partner_item=None).count(),
            '往来映射记录': PartnerBinding.objects.filter(item__category__book=book).count(),
            '已配置计价物料': MaterialPolicy.objects.filter(material__category__book=book,
                start__lte=start).values('material_id').distinct().count(),
            '未判定旧11类入库单': pending.filter(old_sheet_kind=11, source_batch__isnull=False).count(),
            '未判定13类入库单': pending.filter(old_sheet_kind=13).count(),
        }
        self.stdout.write(json.dumps(result, ensure_ascii=False, default=str, indent=2))
