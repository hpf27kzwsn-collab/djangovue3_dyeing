from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied
from rest_framework import serializers
from rest_framework.views import APIView

from core.responses import Pagination, success
from plugins.erp_finance import generation, oa_adapter, employee_batch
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
        editable = engine.can_start(template, request.user)
        if instance_id:
            instance = get_object_or_404(api.visible(request.user), template=template, pk=instance_id)
            editable = editable and instance.initiator_id == request.user.pk and instance.status in ('draft', 'returned')
        elif not editable:
            raise PermissionDenied('该财务模板不可发起。')
        chosen = request.query_params.get('book')
        books = AccountBook.objects.all()
        result = {'books': book_choices(books)}
        supplier_payment = template.finance_kind == 'payment' and editable
        if supplier_payment and request.query_params.get('equipment_order'):
            from .equipment_payment import orders_for, options
            order = get_object_or_404(orders_for(request.user),pk=request.query_params['equipment_order'])
            result['equipment'] = dict(id=order.pk,number=order.instance.number,book=order.book_id,
                partner=order.supplier_id,targets=options(order),amount=order.instance.amount)
        if template.finance_kind == 'expense':
            result['trips'] = [finance.trip_summary(row) for row in finance.trips(request.user)]
        if chosen:
            book = get_object_or_404(books, pk=chosen)
            employee_loans = OaInstance.objects.filter(initiator=request.user, finance__book=book,
                                                        template__finance_kind='loan', pay_status='paid')
            result.update(
                expenses=list(expense_types(book).filter(enabled=True)),
                partners=list(AuxItem.objects.filter(category__book=book, category__code='supplier', enabled=True)
                              .order_by('code').values('id','code','name')) if supplier_payment else [],
                taxes=list(Account.objects.filter(book=book, code__in=('22210101','222105'), enabled=True,
                                                  children__isnull=True).values('id','code','name')),
                loans=[{'id': loan.pk, 'number': loan.number, 'balance': balance} for loan in employee_loans
                       if (balance := finance.balance(loan)) > 0] if template.finance_kind == 'expense' else [],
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


class BatchPayments(APIView):
    def post(self, request, confirm=False):
        return success(employee_batch.process(request.user, request.data, confirm=confirm))


def payment_row(payment, user):
    grant = finance.grant(user, payment.book)
    voucher = finance.voucher_summary(payment.voucher)
    can_undo = payment.status == 'paid' and (payment.voucher.status == Voucher.Status.DRAFT or voucher['reversed'])
    return {'id':payment.pk, 'date':payment.paid_date, 'amount':payment.paid_amount,
            'payer':str(payment.payer), 'status':payment.status, 'batch':payment.batch_no,
            'journal':payment.cash_journal_id, 'receipt':payment.cash_journal.document_no if payment.cash_journal_id else '',
            'can_undo':can_undo and oa_adapter.may_undo(payment, grant),
            'can_view':bool(grant and grant.allows('finance_vouchers:detail')),
            'voucher':voucher}


class Payments(APIView):
    def get(self, request):
        if not finance.cashier(request.user):
            raise PermissionDenied('需要 OA 出纳权限。')
        books = finance.authorized_books(request.user)
        query = OaInstance.objects.filter(finance__book__in=books, template__kind=OaTemplate.Kind.FINANCE)
        status = request.query_params.get('status','unpaid')
        if status == 'withdrawn':
            query = query.filter(payments__status='withdrawn').distinct()
        elif status == 'paid':
            query = query.filter(pay_status__in=('paid','settled'))
        else:
            query = query.filter(pay_status='unpaid')
        for field, key in (('book','finance__book_id'), ('kind','template__finance_kind')):
            if request.query_params.get(field):
                query = query.filter(**{key:request.query_params[field]})
        if request.query_params.get('search'):
            search = request.query_params['search']
            query = query.filter(Q(title__icontains=search) | Q(number__icontains=search) | Q(initiator__name__icontains=search) |
                                 Q(payments__batch_no__icontains=search) |
                                 Q(payments__cash_journal__document_no__icontains=search)).distinct()
        pager = Pagination()
        page = pager.paginate_queryset(query.select_related('template','initiator','version','finance__book').order_by('-pk'), request)
        rows = []
        for instance in page:
            payment = instance.payments.filter(status='withdrawn' if status=='withdrawn' else 'paid').order_by('-pk').first()
            rows.append(dict(api.instance_row(instance), book_id=instance.finance.book_id, book=instance.finance.book.name,
                             finance_kind=instance.template.finance_kind,
                             **finance.payment_amounts(instance.finance, instance.finance.offsets.aggregate(
                                 total=Sum('amount', default=finance.ZERO))['total']),
                             payment=payment_row(payment, request.user) if payment else None,
                             loan_balance=finance.balance(instance) if instance.template.finance_kind == 'loan' else None))
        return success({'rows':rows,'books':book_choices(books),'total':pager.page.paginator.count})


class PaymentOptions(APIView):
    def get(self, request, pk):
        instance = oa_adapter.open_request(pk, request.user)
        form = instance.finance
        grant = finance.grant(request.user, form.book)
        cash = CashBankAccount.objects.filter(book=form.book, account__enabled=True)
        if grant.cash_ids is not None:
            cash = cash.filter(pk__in=grant.cash_ids)
        targets = []
        plan_error = None
        if form.equipment_order_id:
            from .equipment_payment import plan_error as check_plan
            plan_error = check_plan(form)
        elif form.partner_id:
            sources = VoucherGenerationLog.objects.filter(voucher__book=form.book, partner=form.partner.code,
                voucher__voided_at__isnull=True, is_active=True, rule__code__in=PAYABLES)
            targets = [{'id':row.pk,'label':row.business_reference,'available':available}
                       for row in sources if (available:=generation.open_amount(row))>0]
        return success({'finance':finance.details(instance), 'accounts':list(cash.values('id','name')),
                        'words':list(VoucherWord.objects.filter(book=form.book).values('id','name')), 'targets':targets, 'plan_error':plan_error})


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
        if action == 'replan':
            oa_adapter.return_plan(pk, request.user)
            return success()
        if action == 'preview':
            return success(oa_adapter.preview(pk, request.user, request.data))
        if action == 'pay':
            return success(payment_row(oa_adapter.pay(pk, request.user, request.data), request.user))
        if action == 'withdraw':
            reason = finance.short_text(request.data.get('reason', ''), 255)
            return success(payment_row(oa_adapter.withdraw(pk, request.user, reason), request.user))
        if action == 'repay':
            return success(finance.voucher_summary(oa_adapter.repay(pk, request.user, request.data)))
        raise ValidationError('请选择有效的出纳操作。')
