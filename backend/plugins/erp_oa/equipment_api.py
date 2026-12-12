from django.db.models import F, Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework.views import APIView

from core.responses import success, Pagination
from plugins.erp_finance.models import Account, AccountBook, AuxItem
from plugins.erp_finance.attachments import Original, original_response
from . import equipment
from system.models import FileList
from .equipment_models import EquipmentLine


class Options(APIView):
    def get(self, request):
        result = {'books': list(AccountBook.objects.values('id', 'name', 'currency'))}
        if chosen := request.query_params.get('book'):
            book = get_object_or_404(AccountBook, pk=chosen)
            if request.query_params.get('mode') != 'confirm':
                result['suppliers'] = list(AuxItem.objects.filter(category__book=book, enabled=True,
                    category__code='supplier').order_by('code').values('id','code','name'))
            elif equipment.can_confirm(request.user, book):
                result['accounts'] = list(Account.objects.filter(Q(code__startswith='1601') | Q(code__startswith='1604'),
                    enabled=True, book=book, children__isnull=True).values('id','code','name','aux_category_ids'))
                required = {pk for account in result['accounts'] for pk in account['aux_category_ids']}
                result['items'] = list(AuxItem.objects.filter(category__book=book, category_id__in=required, enabled=True)
                    .values('id','category_id','code','name','category__name'))
        return success(result)


class Queue(APIView):
    def get(self, request):
        query = equipment.available(request.user)
        stage = request.query_params.get('stage')
        if stage == 'submitted':
            query = query.filter(acceptances__status='submitted')
        if stage == 'remaining':
            lines = EquipmentLine.objects.annotate(taken=Sum('receipts__quantity', default=0,
                filter=Q(receipts__acceptance__status__in=['submitted','confirmed'])))
            query = query.filter(pk__in=lines.filter(quantity__gt=F('taken')).values('order_id'))
        if search := request.query_params.get('search'):
            query = query.filter(Q(instance__number__icontains=search) | Q(lines__name__icontains=search))
        pager = Pagination()
        rows = pager.paginate_queryset(query.distinct().order_by('-pk'), request)
        return success(dict(total=pager.page.paginator.count, rows=[equipment.details(row,request.user) for row in rows]))


class Actions(APIView):
    def post(self, request, pk, action):
        if action == 'receive':
            row = equipment.receive(pk,request.user,request.data)
        else:
            row = equipment.handle(pk,request.user,action,request.data)
        return success(equipment.details(row.order,request.user))


class File(APIView):
    def get(self, request, pk, file_id):
        order = get_object_or_404(equipment.available(request.user), pk=pk)
        file = get_object_or_404(FileList.objects.filter(
            oa_references__instance=order.instance, oa_references__field_key__startswith='EQ-').distinct(), pk=file_id)
        return original_response(request, Original('source',file.pk,file.name,'oa-file:'+file.url.name,file.size,file.mime_type))
