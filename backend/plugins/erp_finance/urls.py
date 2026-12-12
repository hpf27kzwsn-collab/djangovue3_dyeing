from django.urls import path

from .archive import PeriodArchive
from .attachments import VoucherAttachmentFile, VoucherAttachments, VoucherSourceAttachment
from .bank_api import BankAdjustment, BankCandidates, BankMatch, BankRegisterJournal, BankStatements, BankTemplate
from .cash_api import CashAccountDetail, CashAccounts, CashEntries, CashEntry, CashEntryPdf, CashImport, CashPrepayment, CashTargets, CashVoucher
from .cash_flow_api import CashFlowCheck, CashFlowConfirm, CashFlowReport, CashFlowScope
from .configuration_api import AccountSettings, Configurations, ItemSettings
from .cost_api import BindingView, ValuationView, DispatchView
from .generation_api import Generate, GeneratedLinks, Pending, Withdraw
from .invoice_api import InvoiceConfirm, Invoices, InvoiceVoid
from .phase4_api import OpeningTemplate, PeriodAction, PeriodDifferences, PeriodIssues, PeriodStatus
from .reports import REPORTS
from .permissions_api import Members, Roles, Settings
from .views import AuxItemView, Ledger, PeriodView, ReferenceView, VoucherAction, VoucherCollection, VoucherCorrection, VoucherDetail
from .voucher_pdf import VoucherBatchPdf, VoucherPdf


from .inventory_api import InventoryView

urlpatterns = [
    path('reference/', ReferenceView.as_view()),
    path('settings/', Settings.as_view()),
    path('configuration/', Configurations.as_view()),
    path('configuration/bindings/', BindingView.as_view()),
    path('period-end/dispatch/', DispatchView.as_view()),
    path('period-end/valuation/', ValuationView.as_view()),
    path('configuration/accounts/', AccountSettings.as_view(http_method_names=['post', 'options'])),
    path('configuration/accounts/<int:pk>/', AccountSettings.as_view(http_method_names=['put', 'delete', 'options'])),
    path('configuration/items/', ItemSettings.as_view(http_method_names=['post', 'options'])),
    path('configuration/items/<int:pk>/', ItemSettings.as_view(http_method_names=['put', 'delete', 'options'])),
    path('permissions/', Roles.as_view(http_method_names=['get', 'head', 'options'])),
    path('roles/', Roles.as_view(http_method_names=['get', 'post', 'head', 'options'])),
    path('roles/<slug:code>/', Roles.as_view(http_method_names=['put', 'delete', 'options'])),
    path('members/', Members.as_view(http_method_names=['get', 'head', 'options'])),
    path('members/<int:pk>/', Members.as_view(http_method_names=['put', 'options'])),
    path('cash-accounts/', CashAccounts.as_view()),
    path('cash-accounts/<int:pk>/', CashAccountDetail.as_view()),
    path('cash-journals/', CashEntries.as_view()),
    path('cash-journals/<int:pk>/', CashEntry.as_view()),
    path('cash-journals/<int:pk>/pdf/', CashEntryPdf.as_view()),
    path('cash-journals/<int:pk>/generate/', CashVoucher.as_view()),
    path('cash-journals/<int:pk>/targets/', CashTargets.as_view()),
    path('cash-journals/<int:pk>/prepay/', CashPrepayment.as_view()),
    path('cash-journals/<int:pk>/withdraw/', CashVoucher.as_view(withdraw=True)),
    path('cash-journals/import/', CashImport.as_view()),
    path('bank-statements/', BankStatements.as_view()),
    path('bank-statements/template/', BankTemplate.as_view()),
    path('bank-statement-lines/<int:pk>/candidates/', BankCandidates.as_view()),
    path('bank-statement-lines/<int:pk>/match/', BankMatch.as_view()),
    path('bank-statement-lines/<int:pk>/register-journal/', BankRegisterJournal.as_view()),
    path('bank-statement-lines/<int:pk>/unmatch/', BankMatch.as_view(cancel=True)),
    path('bank-adjustment/', BankAdjustment.as_view()),
    path('bank-adjustment/export/', BankAdjustment.as_view(export=True)),
    path('cash-flow/', CashFlowReport.as_view()),
    path('cash-flow/export/', CashFlowReport.as_view(export=True)),
    path('cash-flow/check/', CashFlowCheck.as_view()),
    path('cash-flow/lines/<int:pk>/', CashFlowConfirm.as_view()),
    path('cash-flow/scope/', CashFlowScope.as_view()),
    path('pending-documents/', Pending.as_view()),
    path('generate-vouchers/', Generate.as_view()),
    path('generate-vouchers/preview/', Generate.as_view(preview=True)),
    path('generation-links/', GeneratedLinks.as_view()),
    path('invoices/', Invoices.as_view()),
    path('invoices/<int:pk>/confirm/', InvoiceConfirm.as_view()),
    path('invoices/<int:pk>/void/', InvoiceVoid.as_view()),
    path('vouchers/<int:pk>/withdraw-generation/', Withdraw.as_view()),
    path('vouchers/<int:pk>/release-reversed-source/', Withdraw.as_view(after_red=True)),
    path('periods/', PeriodView.as_view()),
    path('period-end/status/', PeriodStatus.as_view()),
    path('period-end/differences/', PeriodDifferences.as_view()),
    path('period-end/issues/', PeriodIssues.as_view()),
    path('period-end/opening-template/', OpeningTemplate.as_view()),
    path('period-end/archive/', PeriodArchive.as_view()),
    path('aux-items/', AuxItemView.as_view()),
    path('vouchers/', VoucherCollection.as_view()),
    path('vouchers/pdf/', VoucherBatchPdf.as_view()),
    path('vouchers/<int:pk>/', VoucherDetail.as_view()),
    path('vouchers/<int:pk>/corrections/', VoucherCorrection.as_view()),
    path('vouchers/<int:pk>/attachments/', VoucherAttachments.as_view()),
    path('vouchers/<int:pk>/attachments/<int:file_id>/', VoucherAttachmentFile.as_view()),
    path('vouchers/<int:pk>/source-attachments/<int:file_id>/', VoucherSourceAttachment.as_view()),
    path('vouchers/<int:pk>/pdf/preview/', VoucherPdf.as_view(preview=True)),
    path('vouchers/<int:pk>/pdf/', VoucherPdf.as_view()),
]

for action in InventoryView.actions:
    urlpatterns.append(path(f'period-end/{action}/', InventoryView.as_view(action=action)))

for action in PeriodAction.services:
    urlpatterns.append(path(f'period-end/{action}/', PeriodAction.as_view(action=action)))

for action in ('audit', 'unaudit', 'post', 'unpost', 'void'):
    urlpatterns.append(path(f'vouchers/<int:pk>/{action}/', VoucherAction.as_view(action=action)))
    if action != 'void':
        urlpatterns.append(path(f'vouchers/batch/{action}/', VoucherAction.as_view(action=action)))

for name in REPORTS:
    urlpatterns += [
        path(f'reports/{name}/', Ledger.as_view(report=name)),
        path(f'reports/{name}/export/', Ledger.as_view(report=name, export=True)),
    ]
