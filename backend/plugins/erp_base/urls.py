from django.urls import path
from .reports import BusinessReport,BusinessReportExport,REPORTS
from .pdf_output import DOCUMENTS, REPORT_OUTPUTS, DocumentPdf, ReportPdf
from .pdf_forms import PUBLIC_FIELDS
from .pdf_sharing import DocumentSharing, EmployeeDocument, PublicDocument
from .scanning import Identify,SCANS
from plugins.erp_warehouse import count_api

urlpatterns=[]
urlpatterns += [path(f'pdf/documents/{entry}/<int:pk>/', DocumentPdf.as_view(), {'entry': entry})
                for entry in DOCUMENTS]
urlpatterns += [path(f'pdf/read/{entry}/<int:pk>/', EmployeeDocument.as_view(), {'entry': entry})
                for entry in DOCUMENTS]
urlpatterns += [path(f'pdf/share/{entry}/<int:pk>/', DocumentSharing.as_view(), {'entry': entry})
                for entry in PUBLIC_FIELDS]
urlpatterns.append(path('pdf/shared/', PublicDocument.as_view()))
urlpatterns += [path(f'pdf/reports/{report}/', ReportPdf.as_view(), {'report': report})
                for report in REPORT_OUTPUTS]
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
