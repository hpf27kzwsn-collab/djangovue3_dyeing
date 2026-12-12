from django.urls import path

from . import api
from . import erp_api, equipment_api
from . import finance_api

urlpatterns = [
    path('equipment/', equipment_api.Queue.as_view()),
    path('equipment/options/', equipment_api.Options.as_view()),
    path('equipment/<int:pk>/files/<int:file_id>/', equipment_api.File.as_view()),
    path('equipment/<int:pk>/<slug:action>/', equipment_api.Actions.as_view()),
    path('finance/voucher-access/', finance_api.VoucherAccess.as_view()),
    path('finance/options/', finance_api.FinanceFields.as_view()),
    path('settings/finance/', finance_api.FinanceSettings.as_view()),
    path('payments/batch/preview/', finance_api.BatchPayments.as_view()),
    path('payments/batch/confirm/', finance_api.BatchPayments.as_view(), {'confirm': True}),
    path('payments/', finance_api.Payments.as_view()),
    path('payments/<int:pk>/options/', finance_api.PaymentOptions.as_view()),
    path('payments/<int:pk>/<slug:action>/', finance_api.PaymentActions.as_view()),
    path('bindings/', erp_api.Bindings.as_view()),
    path('erp/status/', erp_api.Status.as_view()),
    path('erp/submit/', erp_api.Submit.as_view()),
    path('instances/<int:pk>/original/', erp_api.Original.as_view()),
    path('templates/', api.Templates.as_view()),
    path('templates/available/', api.Templates.as_view(available=True)),
    path('templates/<int:pk>/', api.Template.as_view()),
    path('templates/<int:pk>/versions/', api.TemplateActions.as_view()),
    path('templates/<int:pk>/<slug:action>/', api.TemplateActions.as_view()),
    path('lookup/', api.Lookup.as_view()),
    path('settings/dept-leaders/', api.DeptLeaders.as_view()),
    path('attachments/', api.AttachmentUpload.as_view()),
    path('instances/<int:pk>/attachments/<int:file_id>/', api.InstanceAttachment.as_view()),
    path('instances/', api.Instances.as_view()),
    path('instances/preview/', api.Preview.as_view()),
    path('instances/<int:pk>/', api.Instance.as_view()),
    path('instances/<int:pk>/<slug:action>/', api.InstanceActions.as_view()),
    path('tasks/<int:pk>/<slug:action>/', api.TaskActions.as_view()),
]
