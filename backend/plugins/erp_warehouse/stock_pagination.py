"""染化料流水深页先定位主键，再关联本页记录。"""
from django.core.paginator import Paginator
from django.db import connections
from django.db.models import Subquery

from core.responses import Pagination
from plugins.erp_base.source_api import SourceRecordViewSet


DEEP_OFFSET = 50_000


class StockPaginator(Paginator):
    def page(self, number):
        page = super().page(number)
        qs = self.object_list
        if page.start_index() - 1 < DEEP_OFFSET or connections[qs.db].vendor != 'postgresql':
            return page

        # 使用已应用权限的数据集。任何额外条件或排序均沿用原切片。
        query = qs.query
        if (query.where or query.distinct or query.group_by or query.combinator or query.annotations
                or query.extra or query.extra_order_by or query.is_sliced or not query.standard_ordering
                or query.order_by not in (('-id',), ('-pk',))):
            return page

        page_ids = page.object_list.values('pk')
        page.object_list = qs.filter(pk__in=Subquery(page_ids))
        return page


class StockPagination(Pagination):
    def paginate_queryset(self, queryset, request, view=None):
        if getattr(view, 'action', None) == 'list' and set(request.query_params) <= {'page', 'limit', '_fields'}:
            self.django_paginator_class = StockPaginator
        return super().paginate_queryset(queryset, request, view)


class StockBookViewSet(SourceRecordViewSet):
    pagination_class = StockPagination
