"""项目月收入台账的普通财务账号及跨业务月分次核销样本。"""
from datetime import date, datetime, time
import secrets
from zoneinfo import ZoneInfo

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services.receivables import allocate_receivable, confirm_receivable, record_receivable, reverse_receivable
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectVersion
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback


def seed_project_collection(admin, catalog):
    """九月到账五万元，先核入八月两万元，十月冲回五千；九月第二次核销由浏览器办理。"""
    august, september = date(2026, 8, 1), date(2026, 9, 1)
    zone = ZoneInfo("Asia/Shanghai")
    dept = Department.objects.create(code="FIN07-EDGE", name="回款核对部")
    client = Client.objects.create(client_code="FIN07-EDGE", code_month=august, sequence_no=9822,
        name="核销样本客户", create_request_key="fin07-client", create_request_fingerprint="c"*64)
    project = Project.objects.create(client=client, department=dept, project_code="FIN07-P9822", name="分次回款项目",
        code_month=august, sequence_no=9822, starts_on=august, create_request_key="fin07-project",
        create_request_fingerprint="d"*64)
    start = datetime.combine(august, time.min, zone)
    ProjectVersion.objects.create(project=project, revision_no=1, department=dept, department_name_snapshot=dept.name,
        project_name_snapshot=project.name, project_status_code=project.status_code, effective_from_at=start, recorded_at=start)

    def feedback(code, kind, on, **amounts):
        return confirm_settlement_feedback(record_settlement_feedback(project_id=project.pk, feedback_key=code,
            financial_record_key=code, business_period_month=on.replace(day=1), settlement_period_month=on.replace(day=1),
            feedback_kind_code=kind, occurred_at=datetime.combine(on, time.min, zone),
            source_record_key=code, source_version_key="1", **amounts).pk)

    def debt(code, period, amount, settlement):
        return confirm_receivable(record_receivable(project_id=project.pk, request_key=code, receivable_no=code,
            amount=amount, recognized_on=period, due_on=period.replace(day=28), source_record_key=code,
            business_period_month=period, settlement_feedback_id=settlement.pk).pk)

    aug = feedback("FIN07-SET-08","SETTLEMENT",august,recognized_income_amount="20000",settlement_amount="20000")
    sep = feedback("FIN07-SET-09","SETTLEMENT",september,recognized_income_amount="110000",settlement_amount="110000")
    earlier = debt("FIN07-AR-08",august,"20000",aug)
    debt("FIN07-AR-09A",september,"100000",sep)
    debt("FIN07-AR-09B",september,"10000",sep)
    paid = date(2026, 9, 12)
    receipt = feedback("FIN07-CASH-50000","COLLECTION",paid,collection_amount="50000")
    posted = allocate_receivable(earlier.pk, request_key="FIN07-FIRST", receipt_id=receipt.pk, effective_on=paid, amount="20000")
    reverse_receivable(earlier.pk, request_key="FIN07-REV", allocation_id=posted.pk,
                       effective_on=date(2026,10,5), amount="5000")
    password = secrets.token_urlsafe(24) + "Aa1!"
    rights = {"finance.project_income":"view","finance.income":"view","finance.receivable":"view allocate",
              "finance.receipt":"view","pm.project":"view","pm.month_metric":"view"}
    create_operator(admin=admin, catalog=catalog, username="browser_project_collection", password=password,
                    department=dept, department_ids=(dept.pk,), rights=rights, menus=set(rights))
    return {"MBOSS_E2E_PROJECT_COLLECTION_PASSWORD":password}
