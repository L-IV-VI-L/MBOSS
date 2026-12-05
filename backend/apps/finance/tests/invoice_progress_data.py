"""为普通财务的开票进度联验建立专用项目。历史原票在首次确认时使用模拟办理日。"""
import secrets
from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.db import transaction
from django.utils import timezone

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.manual_expense_models import ManualExpense
from apps.finance.services import invoices, manual_expenses
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectVersion
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback


def seed_invoice_progress(admin, catalog, *, code="INV-PROGRESS", dept=None, client=None, sequence=9817):
    month = date(2026, 10, 1)
    start = timezone.make_aware(datetime(2026, 10, 1))
    with transaction.atomic():
        if dept is None:
            dept = Department.objects.create(code=code, name="开票核对联验部")
        if client is None:
            client = Client.objects.create(client_code=code, code_month=month, sequence_no=sequence,
                name="开票核对测试客户", create_request_key=code, create_request_fingerprint="a"*64)
        project = Project.objects.create(client=client, department=dept, project_code=code, name="开票核对·"+code,
            code_month=month, sequence_no=sequence, starts_on=month, create_request_key=code, create_request_fingerprint="b"*64)
        ProjectVersion.objects.create(project=project, department=dept, revision_no=1, project_name_snapshot=project.name,
            department_name_snapshot=dept.name, project_status_code=project.status_code, effective_from_at=start, recorded_at=start)
        number = code+"-SET"
        source = confirm_settlement_feedback(record_settlement_feedback(project_id=project.pk, feedback_key=number,
            business_period_month=month, settlement_period_month=month, occurred_at=start+timedelta(days=10),
            feedback_kind_code="SETTLEMENT", financial_record_key=number, recognized_income_amount="1000",
            settlement_amount="1000", source_record_key=number, source_version_key="1").pk)
        stamp = timezone.now()-timedelta(days=35)
        row = invoices.draft(project, dict(project_id=project.pk, business_period_month=month,
            settlement_period_month=month, issued_on=timezone.localdate(stamp), invoice_no=code+"-FIRST",
            source_record_key=code+"-FIRST", gross_amount="600", settlement_feedback_id=source.pk,
            initial_adjustment_reason="原单分两次开具", subject_code=code, issuer_name="合成销方", invoice_type="电子普票"),
            admin, code+"-first")
        with patch("apps.finance.services.invoices.now", return_value=stamp):
            invoices.apply_command(row, "confirm", {}, admin, code+"-confirm", row.action_version)
        doc = ManualExpense.objects.create(entity_name=code, voucher_no=code+"-AD", voucher_line=1, period_month=month,
            bearer_code="PROJECT", expense_subject="DOUYIN_ADS", amount="38.25", project=project, department=dept,
            project_name=project.name, department_name=dept.name, source_reference="合成千川充值原单", created_by=admin)
        manual_expenses.confirm(doc, admin)
    password = secrets.token_urlsafe(24)+"Aa1!"
    username = "fin_"+code.lower().replace("-","_")
    rights = {key:"view" for key in ("pm.project", "finance.project_income", "finance.receivable", "finance.income",
                                     "finance.manual_expense")}
    rights["finance.invoice"] = "view create confirm credit reissue"
    create_operator(admin=admin, catalog=catalog, username=username, password=password, department=dept,
                    department_ids=(dept.pk,), rights=rights,
                    menus={"finance.invoice", "finance.income", "finance.project_income"})
    return {"MBOSS_E2E_INVOICE_PROGRESS_USER": username, "MBOSS_E2E_INVOICE_PROGRESS_PASSWORD": password,
            "MBOSS_E2E_INVOICE_PROGRESS_CODE": code}
