from django.urls import path
from .reports import BusinessReport,BusinessReportExport,REPORTS
from .scanning import Identify,SCANS
from plugins.erp_warehouse import count_api

urlpatterns=[]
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
