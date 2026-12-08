from django.urls import path
from .reports import BusinessReport,BusinessReportExport,REPORTS
from .scanning import Identify,SCANS
from . import process_swipe_api
from plugins.erp_warehouse import count_api

urlpatterns=[
    path('process-swipe/workstation/', process_swipe_api.Workstation.as_view()),
    path('process-swipe/history/', process_swipe_api.History.as_view()),
    path('process-swipe/submit/', process_swipe_api.Submit.as_view()),
    path('process-swipe/recover/', process_swipe_api.Recover.as_view()),
    path('process-swipe/attendance/', process_swipe_api.Attendance.as_view()),
    path('process-swipe/registration/', process_swipe_api.Registration.as_view()),
    path('process-swipe/label/', process_swipe_api.Label.as_view()),
    path('process-swipe/correction/', process_swipe_api.Correction.as_view()),
    path('process-swipe/withdrawal/', process_swipe_api.Withdrawal.as_view()),
    path('process-swipe/queries/', process_swipe_api.Queries.as_view()),
    path('process-swipe/field-options/', process_swipe_api.FieldOptions.as_view()),
    path('process-swipe/inspection/', process_swipe_api.Inspection.as_view()),
    path('process-swipe/shift-transfer/', process_swipe_api.ShiftTransfer.as_view()),
]
for report in REPORTS:
    urlpatterns += [path('reports/'+report+'/',BusinessReport.as_view(),{'report':report}),
        path('reports/'+report+'/export/',BusinessReportExport.as_view(),{'report':report})]
for kind in SCANS:urlpatterns.append(path('identify/'+kind+'/',Identify.as_view(),{'kind':kind}))
for kind in ('count', 'opening'):
    root = 'inventory/' + kind + '/'
    for suffix, view in (
        ('', count_api.Counts), ('balances/', count_api.Balances), ('<int:pk>/', count_api.CountDetail),
        ('<int:pk>/confirm/', count_api.Confirm), ('<int:pk>/excel/', count_api.CountExcel),
    ):
        urlpatterns.append(path(root + suffix, view.as_view(), {'kind': kind}))
