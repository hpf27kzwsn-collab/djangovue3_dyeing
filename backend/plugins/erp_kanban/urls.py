from django.urls import path

from .views import Board, Daily

urlpatterns = [
    path('board/', Board.as_view(), name='erp_kanban_board'),
    path('daily/', Daily.as_view(), name='erp_kanban_daily'),
]
