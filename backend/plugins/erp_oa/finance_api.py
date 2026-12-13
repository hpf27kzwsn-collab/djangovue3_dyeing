from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied
from rest_framework import serializers
from rest_framework.views import APIView

from core.responses import Pagination, success
from plugins.erp_finance import generation, oa_adapter, selection, allocation_history
from plugins.erp_finance.views import item_page
from django.db.models.functions import Right
from plugins.erp_finance.integration_models import VoucherGenerationLog
from plugins.erp_finance.models import Account, AccountBook, AuxCategory, AuxItem, CashBankAccount, Voucher, VoucherWord
from plugins.erp_finance.voucher_rules import PAYABLES
from system.models import Dept, Users

from . import api, engine, finance_bridge as finance
from .finance_models import OaBookConfig, OaDeptFinanceMap, OaEmployeeFinanceMap, OaExpenseType, OaPayment
from .models import OaInstance, OaTemplate


def book_choices(query):
    return list(query.order_by('code').values('id','code','name'))


def expense_types(book):
    return OaExpenseType.objects.filter(book=book).values('id','code','name','account_id','require_dept','enabled')


class FinanceFields(APIView):
    def get(self, request):
        template = get_object_or_404(OaTemplate, pk=request.query_params.get('template'), kind=OaTemplate.Kind.FINANCE)
        instance_id = request.query_params.get('instance')
        if instance_id:
            get_object_or_404(api.visible(request.user), template=template, pk=instance_id)
        elif not engine.can_start(template, request.user):
            raise PermissionDenied('该财务模板不可发起。')
        chosen = request.query_params.get('book')
        books = AccountBook.objects.all()
        result = {'books': book_choices(books)}
        if chosen:
            book = get_object_or_404(books, pk=chosen)
            employee_loans = OaInstance.objects.filter(initiator=request.user, finance__book=book,
                                                        template__finance_kind='loan', pay_status='paid')
            part = request.query_params.get('part')
            suppliers=AuxItem.objects.filter(category__book=book,category__code='supplier',enabled=True)
            if part=='partners':
                if template.finance_kind!='payment':
                    raise PermissionDenied('当前申请不选择供应商。')
                return success(item_page(suppliers,request.query_params,request))
            loans=finance.loan_balances(employee_loans).filter(remaining__gt=0)
            if part=='loans':
                if template.finance_kind!='expense':
                    raise PermissionDenied('当前申请不办理冲借款。')
                if term:=request.query_params.get('search'):
                    loans=loans.filter(Q(number__icontains=term)|Q(title__icontains=term))
                loans=selection.dates(loans,request.query_params,'paid_on')
                page=Pagination()
                return page.get_paginated_response([{'id':r.pk,'number':r.number,'title':r.title,
                    'voucher_date':r.paid_on,'balance':str(r.remaining)}
                    for r in page.paginate_queryset(loans.order_by('-pk'),request)])
            result.update(
                expenses=list(expense_types(book).filter(enabled=True)),
                partners=[] if part=='form' else list(suppliers.order_by('code').values('id','code','name')),
                taxes=list(Account.objects.filter(book=book, code__in=('22210101','222105'), enabled=True,
                                                  children__isnull=True).values('id','code','name')),
                loans=[{'id':loan.pk,'number':loan.number,'balance':loan.remaining}
                       for loan in loans] if template.finance_kind=='expense' and part!='form' else [],
            )
        return success(result)


class FinanceSettings(APIView):
    def get(self, request):
        api.require_admin(request.user)
        books = finance.authorized_books(request.user)
        result = {'books': book_choices(books)}
        if request.query_params.get('book'):
            book = get_object_or_404(books, pk=request.query_params['book'])
            accounts = Account.objects.filter(book=book, enabled=True, children__isnull=True, is_bank=False, is_cash=False)
            result.update(
                accounts=list(accounts.values('id','code','name','aux_category_ids')),
                expenses=list(expense_types(book)),
                items=list(AuxItem.objects.filter(category__book=book, category__code__in=('employee','department'),
                                                  enabled=True).values('id','code','name','category__code')),
                employees=list(OaEmployeeFinanceMap.objects.filter(book=book).values('user_id','aux_item_id')),
                departments=list(OaDeptFinanceMap.objects.filter(book=book).values('dept_id','aux_item_id')),
                loan_account=OaBookConfig.objects.filter(book=book).values_list('loan_account_id', flat=True).first(),
            )
        return success(result)

    @transaction.atomic
    def put(self, request):
        api.require_admin(request.user)
        data = request.data
        book = get_object_or_404(finance.authorized_books(request.user), pk=data.get('book'))
        action = data.get('section')
        if action in ('expenses','loan'):
            account = get_object_or_404(Account, pk=data.get('account'), book=book, enabled=True, children__isnull=True,
                                        is_cash=False, is_bank=False)
            if action == 'loan':
                employee, _ = AuxCategory.objects.get_or_create(book=book, code='employee', defaults={'name':'职员'})
                if employee.pk not in account.aux_category_ids:
                    raise ValidationError('请在财务科目配置中选用启用职员核算的明细科目。')
                OaBookConfig.objects.update_or_create(book=book, defaults={'loan_account': account})
            else:
                code = serializers.SlugField(max_length=32).run_validation(data.get('code'))
                name = finance.short_text(data.get('name', ''))
                if not name:
                    raise ValidationError('请填写费用类型名称。')
                current = OaExpenseType.objects.filter(pk=data.get('id'), book=book).first()
                if current and current.code != code:
                    raise ValidationError('请保留费用类型编码。')
                OaExpenseType.objects.update_or_create(book=book, code=code, defaults={
                    'name':name, 'account':account, 'require_dept':data.get('require_dept',False),
                    'enabled':data.get('enabled',True),
                })
        elif action == 'employees':
            user = get_object_or_404(Users, pk=data.get('user'), is_active=True)
            if data.get('aux_item'):
                item = get_object_or_404(AuxItem, pk=data['aux_item'], category__book=book, category__code='employee', enabled=True)
            else:
                category, _ = AuxCategory.objects.get_or_create(book=book, code='employee', defaults={'name':'职员'})
                item, _ = AuxItem.objects.get_or_create(category=category, code=f'OA-{user.pk}', defaults={'name':user.name})
            if OaEmployeeFinanceMap.objects.filter(book=book, aux_item=item).exclude(user=user).exists():
                raise ValidationError('该核算项目已对应其他职员。')
            OaEmployeeFinanceMap.objects.update_or_create(book=book, user=user, defaults={'aux_item':item})
        elif action == 'departments':
            dept = get_object_or_404(Dept, pk=data.get('dept'))
            item = get_object_or_404(AuxItem, pk=data.get('aux_item'), category__book=book,
                                     category__code='department', enabled=True)
            OaDeptFinanceMap.objects.update_or_create(book=book, dept=dept, defaults={'aux_item':item})
        else:
            raise ValidationError('无效的 OA 财务设置。')
        return success()


def payment_row(payment):
    return {'id':payment.pk, 'date':payment.paid_date, 'amount':payment.paid_amount,
            'payer':str(payment.payer), 'status':payment.status, 'voucher':finance.voucher_summary(payment.voucher)}


def visible_payments(user, books):
    # 申请、凭证和原账户须属于同一账套。筛选与历史展开共享同一授权范围。
    scope = Q(pk__in=[])
    for book in books:
        grant = finance.grant(user, book)
        if not grant:
            continue
        cash = Q(cash_account__book_id=book.pk)
        if grant.cash_ids is not None:
            cash &= Q(cash_account_id__in=grant.cash_ids)
        if any(grant.allows(code) for code in oa_adapter.FIN_ZERO):
            cash |= Q(cash_account__isnull=True, paid_amount=0)
        scope |= Q(book_id=book.pk) & cash
    return OaPayment.objects.filter(scope, book_id=F('voucher__book_id'), book_id__exact=F('instance__finance__book_id'))


class Payments(APIView):
    def get(self, request):
        if not finance.cashier(request.user):
            raise PermissionDenied('需要 OA 出纳权限。')
        books = finance.authorized_books(request.user)
        accessible = visible_payments(request.user, books)
        if request.query_params.get('history'):
            payment=get_object_or_404(accessible.select_related('book','instance__finance'),
                pk=serializers.IntegerField(min_value=1).run_validation(request.query_params['history']))
            grant=finance.grant(request.user,payment.book)
            return success(allocation_history.history(payment.book,payment=payment,cash_ids=grant.cash_ids))
        query = OaInstance.objects.filter(finance__book__in=books, template__kind=OaTemplate.Kind.FINANCE)
        status = request.query_params.get('status','unpaid')
        accessible = accessible.filter(status='withdrawn' if status=='withdrawn' else 'paid')
        if status == 'withdrawn':
            query = query.filter(pk__in=accessible.values('instance_id'))
        elif status == 'paid':
            query = query.filter(pay_status__in=('paid','settled'),pk__in=accessible.values('instance_id'))
        else:
            query = query.filter(pay_status='unpaid')
        for field, key in (('book','finance__book_id'), ('kind','template__finance_kind')):
            if request.query_params.get(field):
                query = query.filter(**{key:request.query_params[field]})
        if request.query_params.get('search'):
            search = request.query_params['search']
            query = query.filter(Q(title__icontains=search) | Q(number__icontains=search) | Q(initiator__name__icontains=search))
        pager = Pagination()
        page = pager.paginate_queryset(query.select_related('template','initiator','version','finance__book').order_by('-pk'), request)
        rows = []
        payments={}
        if status in ('paid','withdrawn'):
            for payment in accessible.filter(instance_id__in=[i.pk for i in page]).select_related(
                    'book','payer','voucher__voucher_word').order_by('-pk'):
                payments.setdefault(payment.instance_id,[]).append(payment)
        loan_ids=[i.pk for i in page if i.template.finance_kind=='loan']
        balances=dict(finance.loan_balances(OaInstance.objects.filter(pk__in=loan_ids)).values_list('pk','remaining'))
        from .finance_models import OaLoanOffset, OaExpenseLine
        form_ids=[i.finance.pk for i in page]
        offsets=dict(OaLoanOffset.objects.filter(claim_id__in=form_ids).order_by().values_list(
            'claim_id').annotate(total=Sum('amount')))
        approved=dict(OaExpenseLine.objects.filter(request_id__in=form_ids).order_by().values_list(
            'request_id').annotate(total=Sum('approved_amount')))
        for instance in page:
            form=instance.finance
            amount=form.amount if form.amount is not None else approved.get(form.pk) or finance.ZERO
            offset=offsets.get(form.pk) or finance.ZERO
            history=payments.get(instance.pk,[])
            payment = history[0] if history else None
            rows.append(dict(api.instance_row(instance), book=instance.finance.book.name,
                             finance_kind=instance.template.finance_kind,
                             approved_amount=amount,offset_total=offset,payable_amount=amount-offset,
                             payment=payment_row(payment) if payment else None,
                             history=[{'id':p.pk,'date':p.paid_date,'amount':p.paid_amount} for p in history],
                             loan_balance=balances.get(instance.pk)))
        return success({'rows':rows,'books':book_choices(books),'total':pager.page.paginator.count})


class PaymentOptions(APIView):
    def get(self, request, pk):
        instance = oa_adapter.open_request(pk, request.user)
        form = instance.finance
        grant = finance.grant(request.user, form.book)
        cash = CashBankAccount.objects.filter(book=form.book, account__enabled=True)
        if grant.cash_ids is not None:
            cash = cash.filter(pk__in=grant.cash_ids)
        part = request.query_params.get('part')
        if part not in (None,'form','targets'):
            raise ValidationError('不支持的付款选项类型。')
        if part=='form':
            repayment = instance.template.finance_kind=='loan' and instance.pay_status=='paid'
            if repayment:
                if finance.balance(instance)<=0 or not visible_payments(request.user,[form.book]).filter(
                        instance=instance,status='paid').exists():
                    raise PermissionDenied('没有可办理的借款余额。')
            elif instance.status!='approved' or instance.pay_status!='unpaid':
                raise PermissionDenied('当前申请不可办理付款。')
            offsets = form.offsets.aggregate(total=Sum('amount'))['total'] or finance.ZERO
            if repayment or finance.approved_amount(form)>offsets:
                if not (grant.allows(oa_adapter.CASH_ADD) and grant.allows(oa_adapter.CASH_GENERATE) and cash.exists()):
                    raise PermissionDenied('缺少登账、制证权限或可用资金账户。')
            else:
                if not any(grant.allows(code) for code in oa_adapter.FIN_ZERO):
                    raise PermissionDenied('没有此账套制证权限。')
                cash=cash.none()
        targets = []
        if part=='targets' or (not part and form.partner_id):
            allowed=(form.partner_id and instance.status=='approved' and instance.pay_status=='unpaid'
                     and grant.allows(oa_adapter.CASH_ADD) and grant.allows(oa_adapter.CASH_GENERATE))
            account=request.query_params.get('cash_account')
            if account:
                cash=cash.filter(pk=serializers.IntegerField(min_value=1).run_validation(account))
            if not allowed or not cash.exists():
                if part:
                    raise PermissionDenied('当前申请不可付款或没有可办理的资金账户。')
            else:
                from plugins.erp_finance.models import VoucherRule
                rules=list(VoucherRule.objects.filter(book=form.book,code__in=PAYABLES).values_list('pk',flat=True))
                sources=VoucherGenerationLog.objects.filter(voucher__book=form.book,partner_item_id=form.partner_id,
                    rule_id__in=rules,voucher__status__in=['draft','audited','posted']).select_related('rule','voucher','inventory_line')
                if part:
                    sources=selection.source_query(sources,request,form.book,'payable',request.query_params)
                    pager=Pagination()
                    rows=pager.paginate_queryset(sources,request)
                    numbers=selection.invoice_numbers(form.book,rows)
                    return success({'targets':[dict(selection.summary(row,numbers),id=row.pk,rule=row.rule.name,
                        source=row.source_number,reference=row.business_reference,status=row.voucher.status,
                        voucher_date=row.voucher.voucher_date) for row in rows],'targets_total':pager.page.paginator.count})
                sources=list(selection.valid_sources(sources).order_by('-pk'))
                balances=generation.open_amounts(sources)
                targets=[{'id':row.pk,'label':' · '.join(filter(None,(row.source_number,row.business_reference,
                         row.voucher.voucher_date.isoformat()))),'available':balances[row.pk]} for row in sources if balances[row.pk]>0]
        details=finance.details(instance)
        details['partner_name']=form.partner.name if form.partner_id else ''
        return success({'finance':details,'accounts':list(cash.annotate(tail=Right('bank_account_number',4)).values(
            'id','code','name','tail')),'words':list(VoucherWord.objects.filter(book=form.book).values('id','name')),
            'targets':targets})


class VoucherAccess(APIView):
    def get(self, request):
        from plugins.erp_finance.actions import codes
        books = finance.authorized_books(request.user)
        key = request.query_params.get('book')
        if not key:
            voucher = get_object_or_404(Voucher.objects.select_related('book').distinct(), pk=request.query_params.get('voucher'),
                                        book__in=books, generation_rows__source_model=finance.SOURCE)
            key = voucher.book_id
        book = get_object_or_404(books, pk=key)
        grant = finance.grant(request.user, book)
        actions = [key.partition(':')[2] for key in codes() if key.startswith('finance_vouchers:') and grant.allows(key)]
        if not ('detail' in actions or 'list' in actions):
            raise PermissionDenied('没有该账套的凭证查看权限。')
        return success({'id':book.pk,'name':book.name,'actions':actions})


class PaymentActions(APIView):
    def post(self, request, pk, action):
        if action == 'preview':
            return success(oa_adapter.preview(pk, request.user, request.data))
        if action == 'pay':
            return success(payment_row(oa_adapter.pay(pk, request.user, request.data)))
        if action == 'withdraw':
            reason = finance.short_text(request.data.get('reason', ''), 255)
            return success(payment_row(oa_adapter.withdraw(pk, request.user, reason)))
        if action == 'repay':
            return success(finance.voucher_summary(oa_adapter.repay(pk, request.user, request.data)))
        raise ValidationError('请选择有效的出纳操作。')
