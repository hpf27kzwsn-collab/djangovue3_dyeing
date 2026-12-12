from system.views import ResourceViewSet
from .book_scope import active_code

from .access import FinancePermission
from .models import AuxItem


class FinanceMasterViewSet(ResourceViewSet):
    permission_classes = [FinancePermission]
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        FinancePermission().has_permission(self.request, self)
        rows = self.queryset.all()
        if rows.model is AuxItem:
            return rows.filter(category__book__code=active_code())
        return rows.filter(book__code=active_code())

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        return self.get_paginated_response(self.page_data(page))
