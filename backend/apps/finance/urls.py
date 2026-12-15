"""正式财务接口，同源 Session 与每个动作的资源策略同时生效。"""
from django.urls import include, path
from .bank_workbench import BankEntries, BankClaimView, VoidBankEntry
from .daily_workbench import Applications, Collections
from .treasury_workbench import CashDays, PaymentQueue
from .reconciliation_workbench import Reconciliation
from .analytics_workbench import FinanceAnalysis
from .cost_analysis import CostAnalysis
from .reimbursement_applicants import ReimbursementApplicants
from .project_income_workbench import InvoiceProjectBasis, ProjectIncomeLedger
from .project_labor import ProjectLaborReport
from .commission_settings import CommissionSettings
from .expense_mappings import ExpenseMappings
from .monthly_expenses import MonthlyExpenses
from .company_reports import CompanyReports
from .statement_api import Statements, StatementCommand, StatementFile
from .workbench import AllocationPreview, FinanceCommand, PendingApprovalCount, Receipts, Receivables, Reimbursements
from .invoice_workbench import InvoiceCommand, InvoiceRows, InvoiceSettlementOptions, Original, SPECS
from .workbench import ReimbursementPayableLines

urlpatterns = [
    path("invoice-applications/", Applications.as_view()),
    path("invoice-applications/projects/", Applications.as_view(projects=True,action_map={"get":"view"})),
    *(path("invoice-applications/<int:pk>/"+a+"/", Applications.as_view(action_map={"post":a}))
      for a in ("issue","return_request","deliver","resubmit")),
    path("collection-follow/", Collections.as_view()),
    *(path("collection-follow/<int:pk>/"+a+"/", Collections.as_view(action_map={"post":a})) for a in ("assign","follow")),
    path("payment-queue/", PaymentQueue.as_view()),
    path("payment-queue/<int:pk>/schedule/", PaymentQueue.as_view(action_map={"post":"schedule"})),
    path("payment-queue/<int:pk>/attach/", PaymentQueue.as_view(action_map={"post":"pay"})),
    path("cash-days/", CashDays.as_view()),
    *(path("cash-days/"+a+"/", CashDays.as_view(action_map={"post":a})) for a in ("reconcile","debit")),
    path("bank-entries/", BankEntries.as_view()),
    path("bank-entries/<int:pk>/", BankEntries.as_view(action_map={"get":"view"})),
    path("bank-entries/<int:pk>/claim/", BankClaimView.as_view()),
    path("bank-entries/<int:pk>/void_unclaimed/", VoidBankEntry.as_view()),
    path("financial-statements/", Statements.as_view()),
    path("financial-statements/<int:pk>/publish/", StatementCommand.as_view(action_map={"post":"publish"})),
    path("financial-statements/<int:pk>/withdraw/", StatementCommand.as_view(action_map={"post":"withdraw"})),
    path("financial-statements/<int:pk>/file/", StatementFile.as_view()),
    path("analytics/costs/", CostAnalysis.as_view()),
    path("analytics/costs/sources/", CostAnalysis.as_view(sources=True)),
    path("analytics/income-invoice/", FinanceAnalysis.as_view()),
    path("analytics/income-invoice/<int:pk>/", FinanceAnalysis.as_view()),
    path("analytics/overview/", FinanceAnalysis.as_view(kind="overview")),
    path("analytics/overview/<int:pk>/", FinanceAnalysis.as_view(kind="overview")),
    path("analytics/collections/", FinanceAnalysis.as_view(kind="collections")),
    path("analytics/collections/<int:pk>/", FinanceAnalysis.as_view(kind="collections")),
    path("company-reports/",CompanyReports.as_view()),
    path("operating-expenses/",MonthlyExpenses.as_view()),
    path("expense-mappings/",ExpenseMappings.as_view()),
    path("settings/commission-costs/", CommissionSettings.as_view(action_map={"get":"view"})),
    path("settings/commission-costs/<int:pk>/", CommissionSettings.as_view()),
    path("", include("apps.finance.manual_expenses")),
    path("reimbursements/pending-approval-count/", PendingApprovalCount.as_view()),
    path("reimbursements/applicants/", ReimbursementApplicants.as_view()),
    path("reimbursements/<int:pk>/payable-lines/", ReimbursementPayableLines.as_view()),
    path("receivables/<int:pk>/allocation-preview/", AllocationPreview.as_view()),
    path("project-income/", ProjectIncomeLedger.as_view()),
    path("project-labor/", ProjectLaborReport.as_view()),
    path("project-income/<int:pk>/", ProjectIncomeLedger.as_view()),
    path("project-income/<int:pk>/invoice-basis/", InvoiceProjectBasis.as_view()),
    path("", include("apps.finance.income_workbench")),
    path("reconciliation/", Reconciliation.as_view()),
    path("reconciliation/<int:pk>/", Reconciliation.as_view()),
    path("invoices/", InvoiceRows.as_view()),
    path("invoices/settlement-options/", InvoiceSettlementOptions.as_view()),
    path("invoices/<int:pk>/", InvoiceRows.as_view(action_map={"get":"view"})),
    path("invoices/<int:pk>/original/", Original.as_view()),
    *(path("invoices/<int:pk>/"+action+"/", InvoiceCommand.as_view(action_map={"post":action})) for action in SPECS),
]
for prefix, view in (("receivables", Receivables), ("receipts", Receipts), ("reimbursements", Reimbursements)):
    urlpatterns.extend((path(prefix + "/", view.as_view()), path(prefix + "/<int:pk>/", view.as_view(action_map={"get": "view"}))))
    for action in view.commands:
        urlpatterns.append(path(prefix + "/<int:pk>/" + action + "/", FinanceCommand.as_view(
            resource_code=view.resource_code, command=action, action_map={"post": action})))
