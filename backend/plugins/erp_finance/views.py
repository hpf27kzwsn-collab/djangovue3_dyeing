from tempfile import TemporaryFile

from django.core.exceptions import ValidationError as ModelValidationError
from django.db import connection
from django.db.models import Q, Prefetch, prefetch_related_objects
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from core.responses import MAX_PAGE_SIZE, Pagination, success, validate_report_page
from system.models import Dept

from . import cash_reports, multi_column, posting, reports, statements
from .access import FinanceDenied, FinancePermission
from .actions import VOUCHER_DETAIL
from .material_items import RULE_ARCHIVES
from .models import Account, AccountBook, AccountingPeriod, AuxCategory, AuxItem, CashBankAccount, Voucher, VoucherLine, VoucherWord
from .serializers import (
    ActionInput, AuxItemInput, BatchInput, CorrectionInput, DraftInput, PeriodInput,
    ReportFilter, VoucherFilter, VoucherList, VoucherOutput,
)


MISSING = (AccountingPeriod.DoesNotExist, Voucher.DoesNotExist, VoucherWord.DoesNotExist)


def validated(serializer, data):
    form = serializer(data=data)
    form.is_valid(raise_exception=True)
    return form.validated_data


def voucher_data(voucher):
    prefetch_related_objects([voucher], Prefetch('lines', queryset=VoucherLine.objects.select_related('account').prefetch_related('aux_links')))
    return VoucherOutput(voucher).data


class FinanceView(APIView):
    permission_classes = [FinancePermission]
    book_scope = False

    def book(self):
        if self.book_scope and self.request.query_params.get('book'):
            key = self.request.query_params['book']
            if not key.isdecimal():
                raise ValidationError('请选择有效的账套。')
            return get_object_or_404(AccountBook, pk=key)
        from .book_scope import active_code
        return get_object_or_404(AccountBook, code=active_code())

    def initial(self, request, *args, **kwargs):
        if request.method in ('POST', 'PUT'):
            request._request.audit_data = request.data
        return super().initial(request, *args, **kwargs)


def period_options(book):
    return list(book.accountingperiod_set.order_by('-year', '-month').values('id', 'year', 'month', 'is_closed'))


def company_name(book):
    return Dept.objects.filter(key='company', parent__isnull=True).values_list('name', flat=True).first() or book.name


def item_page(items, params, request=None):
    from rest_framework import serializers
    def integer(key):
        return serializers.IntegerField(min_value=1).run_validation(params[key])
    if params.get('category'):
        items = items.filter(category_id=integer('category'))
    if params.get('family'):
        items = items.filter(category__code__in=params['family'].split(','))
    if params.get('state') in ('true','false'):
        items = items.filter(enabled=params['state']=='true')
    if archive := params.get('item_archive'):
        if archive == 'unbound':
            items = items.filter(source_archive='')
        else:
            items = items.filter(Q(source_archive=archive) | Q(source_archive='')) if params.get('legacy') else items.filter(source_archive=archive)
    mode = params.get('mode')
    extra = []
    if request and mode in ('quick','dialog'):
        from .partners import with_names
        items,extra = with_names(items,params,request)
    if term := params.get('search','').strip():
        match = Q(code__icontains=term)|Q(name__icontains=term)
        for key in extra:
            match |= Q(**{key+'__icontains':term})
        items = items.filter(match)
    if params.get('ids'):
        ids=serializers.ListField(child=serializers.IntegerField(min_value=1)).run_validation(params['ids'].split(','))
        items=items.filter(pk__in=ids)
    size = (20 if mode=='quick' else serializers.IntegerField(min_value=1,max_value=50).run_validation(
        params.get('limit',50)) if mode=='dialog' else 50)
    offset = (integer('page')-1)*size if params.get('page') else 0
    order = params.get('sort')
    rows=items.order_by(order if order in ('name','-name','-code') else 'code','id').values(
        'id','code','name','category_id','source_archive','enabled',*extra)
    if params.get('ids'):
        return {'items':list(rows)}
    if mode=='dialog':
        return {'items':list(rows[offset:offset+size]), 'total':rows.count()}
    page=list(rows[offset:offset+size+1])
    return {'items':page[:size], 'more':len(page)>size}


def reference(book, grant, *, cash_only=False, used_items=False, params=None, request=None):
    accounts = Account.objects.filter(book=book)
    items = AuxItem.objects.filter(category__book=book)
    if not used_items and not (params and params.get("aux") and params.get("ids")):
        items = items.filter(enabled=True)
    categories = AuxCategory.objects.filter(book=book)
    full_choices = not cash_only and (not grant.cash_only() or grant.allows('finance_cashbook:generate'))
    if not full_choices:
        cash = CashBankAccount.objects.filter(book=book)
        if grant.cash_ids is not None:
            cash = cash.filter(pk__in=grant.cash_ids)
        accounts = accounts.filter(pk__in=cash.values('account_id'))
        items = items.filter(pk__in=cash.values('bank_item_id'))
        categories = categories.filter(pk__in=items.values('category_id'))
    if params and params.get('aux'):
        return item_page(items, params, request)
    return {
        'book': {'name': book.name, 'currency': book.currency, 'opening_date': book.opening_date},
        'periods': period_options(book),
        'auto_voucher': book.auto_voucher,
        'words': list(VoucherWord.objects.filter(book=book).order_by('id').values('id', 'name')) if full_choices else [],
        'accounts': list(accounts.values(
            'id', 'code', 'name', 'parent_id', 'direction', 'enabled', 'is_quantity', 'is_cash', 'is_bank', 'unit', 'aux_category_ids',
        )),
        'categories': list(categories.values('id', 'name', 'code')),
        'items': [],
        'material_archives_by_rule': RULE_ARCHIVES,
        'reports': {key: name for key, name in reports.REPORTS.items() if grant.allows(f'finance_{key}:query')},
    }


class ReferenceView(FinanceView):
    book_scope = True

    def get(self, request):
        book = self.book()
        data = reference(book, request.finance_grant, params=request.query_params, request=request)
        if request.query_params.get('aux'):
            return success(data)
        if period_id := request.query_params.get('period'):
            from .configuration import effective
            period = get_object_or_404(AccountingPeriod, book=book, pk=period_id)
            all_dimensions = effective(book, period.starts).get('dimensions', {})
            data['dimensions'] = {str(item['id']): all_dimensions[str(item['id'])]
                                  for item in data['accounts'] if str(item['id']) in all_dimensions}
        return success(data)


class PeriodView(FinanceView):
    book_scope = True

    def post(self, request):
        data = validated(PeriodInput, request.data)
        period, _ = AccountingPeriod.objects.get_or_create(book=self.book(), **data)
        return success({'id': period.pk})


class AuxItemView(FinanceView):
    book_scope = True

    def post(self, request):
        data = validated(AuxItemInput, request.data)
        category = get_object_or_404(AuxCategory, book=self.book(), pk=data['category'])
        if category.code == 'material':
            raise ValidationError('请在会计设置的核算项目中选择所属物料档案。')
        item, created = AuxItem.objects.get_or_create(
            category=category, code=data['code'], source_archive='',
            defaults={'name': data['name'], 'creator': request.user, 'dept_belong_id': request.user.dept_id},
        )
        if not created and item.name != data['name']:
            raise ValidationError('此类别中已有相同编码。')
        return success({'id': item.pk})


class VoucherCollection(FinanceView):
    book_scope = True

    def get(self, request):
        filters = validated(VoucherFilter, request.query_params)
        search = filters.pop('search', None)
        rows = Voucher.objects.filter(book=self.book(), **filters).select_related('voucher_word')
        if search:
            rows = rows.filter(summary__icontains=search)
        rows = rows.order_by('-voucher_date', '-pk')
        page = Pagination()
        result = page.paginate_queryset(rows, request, view=self)
        return page.get_paginated_response(VoucherList(result, many=True).data)

    def post(self, request):
        data = validated(DraftInput, request.data)
        try:
            voucher = posting.save_draft(self.book().pk, request.user, data)
        except MISSING as exc:
            raise ValidationError('账套中找不到会计期间或凭证字。') from exc
        return success(voucher_data(voucher))


class VoucherDetail(FinanceView):
    book_scope = True

    def get(self, request, pk):
        voucher = get_object_or_404(
            Voucher.objects.select_related('voucher_word'),
            pk=pk, book=self.book(),
        )
        return success(voucher_data(voucher))

    def put(self, request, pk):
        book = self.book()
        get_object_or_404(Voucher, book=book, pk=pk)
        data = validated(DraftInput, request.data)
        try:
            voucher = posting.save_draft(book.pk, request.user, data, pk)
        except MISSING as exc:
            raise ValidationError('账套中找不到会计期间或凭证字。') from exc
        return success(voucher_data(voucher))


class VoucherAction(FinanceView):
    book_scope = True
    action = None

    def post(self, request, pk=None):
        book_id = self.book().pk
        if pk is not None:
            data = validated(ActionInput, request.data)
            try:
                voucher = posting.transition(book_id, pk, self.action, request.user, data['reason'])
            except Voucher.DoesNotExist as exc:
                from django.http import Http404
                raise Http404 from exc
            return success(VoucherList(voucher).data)
        data = validated(BatchInput, request.data)
        result = []
        for voucher_id in dict.fromkeys(data['ids']):
            try:
                posting.transition(book_id, voucher_id, self.action, request.user, data['reason'])
            except ModelValidationError as exc:
                result.append({'id': voucher_id, 'success': False, 'message': '；'.join(exc.messages)})
            except Voucher.DoesNotExist:
                result.append({'id': voucher_id, 'success': False, 'message': '凭证不存在。'})
            else:
                result.append({'id': voucher_id, 'success': True})
        return success(result)


class VoucherCorrection(FinanceView):
    book_scope = True

    def post(self, request, pk):
        book = self.book()
        get_object_or_404(Voucher, book=book, pk=pk)
        data = validated(CorrectionInput, request.data)
        try:
            voucher = posting.create_correction(book.pk, pk, request.user, data)
        except MISSING as exc:
            raise ValidationError('找不到会计期间、凭证字或原凭证。') from exc
        return success(voucher_data(voucher))


class Ledger(FinanceView):
    report = None
    export = False

    def get(self, request):
        book = self.book()
        grant = request.finance_grant
        if not self.export and request.query_params.get('options') == '1':
            if self.report in statements.STATEMENTS or self.report == 'trial-balance':
                return success({'periods': period_options(book)})
            is_cash = self.report in cash_reports.CASH_REPORTS
            options = reference(book, grant, cash_only=is_cash and not grant.allows(VOUCHER_DETAIL), used_items=True, params=request.query_params, request=request)
            if is_cash:
                cash = CashBankAccount.objects.filter(book=book)
                if grant.cash_ids is not None:
                    cash = cash.filter(pk__in=grant.cash_ids)
                options['cash_accounts'] = list(cash.order_by('code').values('id', 'code', 'name', 'account__is_bank'))
            return success({key: value for key, value in options.items() if key not in ('words', 'reports')})
        pdf = self.export and request.query_params.get('file') == 'pdf'
        result = self.produce(book, grant, request.query_params, pdf=pdf)
        if pdf:
            return result
        if self.export:
            return FileResponse(result, as_attachment=True, filename=f'{reports.REPORTS[self.report]}.xlsx')
        return result

    def produce(self, book, grant, query, *, pdf=False):
        params = validated(ReportFilter, query)
        cash_report = self.report in cash_reports.CASH_REPORTS
        show_voucher = not cash_report or grant.allows(VOUCHER_DETAIL)
        if cash_report:
            params['cash_scope'] = grant.cash_ids
            if params.get('cash_account'):
                grant.check_cash(params['cash_account'])
            if not show_voucher and (aux_item := params.get('aux_item')):
                cash = CashBankAccount.objects.filter(book=book, bank_item_id=aux_item)
                if grant.cash_ids is not None:
                    cash = cash.filter(pk__in=grant.cash_ids)
                if not cash.exists():
                    raise FinanceDenied('没有该资金核算项目的权限。', 'FIN_SCOPE_DENIED')
        if self.report in reports.AUX_REPORTS:
            if params.get('split_aux'):
                params['aux_columns'] = list(AuxCategory.objects.filter(book=book).order_by('id').values_list('id', 'name'))
        else:
            params['split_aux'] = False
        if not cash_report and params.get('descendants') and 'account' in params:
            account = get_object_or_404(Account, book=book, pk=params.pop('account'))
            params['account_ids'] = reports.descendant_ids(book, account.pk)
        if self.report in ('general-ledger', 'account-balances', 'aux-balances') and 'account_level' in params:
            params['account_groups'] = reports.parents_at_level(book, params['account_level'])
        validate_report_page(params)
        period = get_object_or_404(AccountingPeriod, book=book, pk=params['period'])
        start, end = params.get('start', period.starts), params.get('end', period.ends)
        if not period.starts <= start <= end <= period.ends:
            raise ValidationError('查询日期须在所选会计期间内，且开始日期不得晚于结束日期。')
        whole_period = {'general-ledger', 'account-balances', 'aux-balances', 'quantity-ledger', 'trial-balance', *statements.STATEMENTS}
        if self.report in whole_period and (start != period.starts or end != period.ends):
            raise ValidationError('汇总账簿及报表按整个会计期间查询。')
        provisional = posting.earlier_reopening(book, period)
        if provisional and self.export:
            raise ValidationError('前期仍处于反月结状态，请重新月结后再导出。')
        metadata = {'provisional_opening': provisional}
        size = params['size']
        offset = (params['current'] - 1) * size
        if self.report in statements.STATEMENTS:
            preview = params['include_unposted']
            if preview and self.export:
                raise ValidationError('含未过账凭证的试算请在网页查看。')
            if self.report == 'balance-sheet-2019':
                keys, rows, details = statements.balance_sheet(book, period, include_unposted=preview)
            else:
                keys, rows, details = statements.income_statement(
                    book, period, params.get('comparison_period'), params['span'], include_unposted=preview,
                )
            warnings = details['warnings']
            if preview:
                warnings.append('试算包含未过账凭证，比较期间仍取已过账金额。')
            if details.get('is_balanced') is False:
                warnings.append('期末资产与负债和所有者权益合计有差额。')
            if details.get('comparison_balanced') is False:
                warnings.append('上年年末资产与负债和所有者权益合计有差额。')
            if details.get('unmapped_accounts'):
                warnings.append('存在未映射会计科目：' + '、'.join(details['unmapped_accounts']))
            if not details.get('comparison_available') and self.report == 'balance-sheet-2019':
                warnings.append('缺少上年年末数据，比较金额留空。')
            return self.fixed_rows(keys, rows, {**metadata, **details, 'company': company_name(book),
                                   'include_unposted': preview,
                                   'amount_unit': '元' if book.currency == 'CNY' else book.currency}, offset, size, pdf=pdf)
        if self.report == 'cash-reconcile':
            cols = reports.columns_for(self.report)
            rows = cash_reports.reconcile(book, params, period)
            return self.fixed_rows([(col['key'], col['title']) for col in cols], rows, metadata, offset, size, pdf=pdf)
        if self.report == 'multi-column':
            sql, values, keys = multi_column.query(book, period, params)
            columns = [{'key': key, 'title': title} for key, title in keys]
        else:
            sql, values = reports.query(book.pk, params, period, self.report)
            columns = reports.columns_for(self.report, params)
        if not show_voucher:
            columns = [column for column in columns if column['key'] not in reports.CASH_VOUCHER_FIELDS]
        if self.export:
            return self.export_rows(columns, self.batches(sql, values, show_voucher, params['split_aux']), pdf=pdf)
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT COUNT(*) FROM ({sql}) ledger_count', values)
            total = cursor.fetchone()[0]
        rows = reports.fetch(sql, values, self.report, size, offset, show_voucher=show_voucher, split_aux=params['split_aux'])
        return self.result(columns, rows, total, **metadata)

    def fixed_rows(self, keys, rows, metadata, offset, size, *, pdf=False):
        columns = [{'key': key, 'title': title} for key, title in keys]
        if self.export:
            heading = []
            if self.report in statements.STATEMENTS:
                heading = [
                    [reports.REPORTS[self.report]],
                    ['编制单位', metadata['company'], '金额单位', metadata['amount_unit']],
                    ['本期', metadata['period_label'], '比较期间', metadata['comparison_label']],
                    *[['待核对', warning] for warning in metadata['warnings']],
                ]
            return self.export_rows(columns, rows, heading, pdf=pdf)
        return self.result(columns, rows[offset:offset + size], len(rows), **metadata)

    def export_rows(self, columns, rows, heading=(), *, pdf=False):
        if not pdf:
            return self.workbook(columns, rows, heading)
        from itertools import islice
        from plugins.erp_base.pdf_layout import pdf_response
        from plugins.erp_base.pdf_output import ROW_LIMIT

        selected = list(islice(rows, ROW_LIMIT + 1))
        if len(selected) > ROW_LIMIT:
            raise ValidationError(f'结果超过 {ROW_LIMIT} 行，请缩小筛选范围。')
        fields = [(column['key'], column['title']) for column in columns]
        header = [(line[0], '　'.join(str(value) for value in line[1:])) for line in heading[1:]]
        return pdf_response(reports.REPORTS[self.report], fields, [reports.format_row(row) for row in selected],
                            header=header, download=True)

    def result(self, columns, rows, count, **metadata):
        return success({'title': reports.REPORTS[self.report], 'columns': columns,
                        'rows': [reports.format_row(row) for row in rows], 'count': count, **metadata})

    def batches(self, sql, values, show_voucher, split_aux):
        offset = 0
        while rows := reports.fetch(sql, values, self.report, MAX_PAGE_SIZE, offset, show_voucher=show_voucher, split_aux=split_aux):
            yield from rows
            offset += len(rows)

    def workbook(self, columns, rows, heading=()):
        title = reports.REPORTS[self.report]
        book = Workbook(write_only=True)
        sheet = book.create_sheet(title)
        sheet.freeze_panes = f'A{len(heading) + 2}'
        header = []
        for number, column in enumerate(columns, 1):
            key, label = column['key'], column['title']
            if key in ('asset', 'liability', 'item'):
                width = 58 if key == 'item' else 33
            elif key in ('summary', 'auxiliary', 'counterpart'):
                width = 28
            elif label == '行次':
                width = 8
            else:
                width = max(16, len(label) * 2 + 2)
            sheet.column_dimensions[get_column_letter(number)].width = width
            cell = WriteOnlyCell(sheet, value=label)
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='284766')
            cell.alignment = Alignment(wrap_text=True)
            header.append(cell)
        for row in heading:
            cells = [WriteOnlyCell(sheet, value=value) for value in row]
            for cell in cells:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
            sheet.append(cells)
        sheet.append(header)
        for row in rows:
            cells = []
            for column in columns:
                key = column['key']
                value = row.get(key)
                cell = WriteOnlyCell(sheet, value=value)
                if isinstance(value, str):
                    cell.data_type = 's'
                if reports.is_money(key):
                    cell.number_format = '0.00'
                cells.append(cell)
            sheet.append(cells)
        output = TemporaryFile()
        try:
            book.save(output)
            output.seek(0)
        except Exception:
            output.close()
            raise
        return output
