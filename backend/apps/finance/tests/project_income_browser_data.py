"""给隔离 Edge 工作台准备跨月结款与部分核销样本，账号仅能查看本部门。"""
import secrets
from datetime import date, datetime
from zoneinfo import ZoneInfo

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services.receivables import allocate_receivable, confirm_receivable, record_receivable
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectVersion
from apps.pm.services.finance_inputs import (
    confirm_monthly_finance_input, confirm_settlement_feedback, record_monthly_finance_input,
    record_settlement_feedback,
)
from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric
from apps.pm.services.project_lifecycle import confirm_monthly_target, record_monthly_target, revise_project_terms


def seed_income_project(admin, catalog):
    """同一部门的财务经办人核对九月结算，用实际结款作十月开票参考。"""
    month, next_month = date(2026, 9, 1), date(2026, 10, 1)
    zone = ZoneInfo("Asia/Shanghai")
    starts = datetime(2026, 9, 1, tzinfo=zone)
    dept = Department.objects.create(code="FIN02-EDGE", name="品牌财务一部")
    client = Client.objects.create(client_code="FIN02-EDGE", code_month=month, sequence_no=9821,
        name="月台账客户", create_request_key="fin02-client", create_request_fingerprint="a" * 64)
    project = Project.objects.create(client=client, department=dept, project_code="FIN02-P9821", name="青禾品牌",
        code_month=month, sequence_no=9821, starts_on=month,
        create_request_key="fin02-project", create_request_fingerprint="b" * 64)
    version = ProjectVersion.objects.create(project=project, revision_no=1, department=dept,
        department_name_snapshot=dept.name, project_name_snapshot=project.name, project_status_code=project.status_code,
        effective_from_at=starts, recorded_at=starts)
    confirm_monthly_target(record_monthly_target(project_id=project.pk, period_month=month,
        request_key="FIN02-TARGET", target_gsv="10000", target_settlement="8000").pk)
    for day, fee, rate in ((1,"1000.00","0.05"), (16,"1200.00","0.0625")):
        revise_project_terms(project_id=project.pk, effective_on=month.replace(day=day),
            terms_reference=f"合成收费约定九月{day}日起", base_service_fee=fee, commission_kind_code="RATE",
            commission_rate=rate)
    confirm_monthly_metric(record_monthly_metric(project_id=project.pk, project_version_id=version.pk,
        period_month=month, source_system_code="MANUAL", source_record_key="FIN02-GSV", source_version_key="1",
        source_line_key="ROOT", live_duration_seconds=3600, total_gmv="100000", final_gsv="80000",
        gsv_confirmation_note="品牌初版对账单", input_manifest={}).pk)
    confirm_monthly_metric(record_monthly_metric(project_id=project.pk, project_version_id=version.pk,
        period_month=month, source_system_code="MANUAL", source_record_key="FIN02-GSV", source_version_key="2",
        source_line_key="ROOT", live_duration_seconds=3600, total_gmv="12345.123456", final_gsv="9250.125",
        gsv_confirmation_note="合成品牌月账单核对", input_manifest={}).pk)
    # 用相邻月的已确认零成交核对 GMV 查询；结算及收入仍取各自的原单。
    confirm_monthly_metric(record_monthly_metric(project_id=project.pk, project_version_id=version.pk,
        period_month=next_month, source_system_code="MANUAL", source_record_key="FIN02-GMV-10", source_version_key="1",
        source_line_key="ROOT", live_duration_seconds=0, total_gmv="0", input_manifest={}).pk)
    for period, amount in ((month, "60.50"), (next_month, "0")):
        confirm_monthly_finance_input(record_monthly_finance_input(project_id=project.pk, period_month=period,
            source_record_key=f"FIN02-PEN-{period.month}", source_version_key="1", project_penalty=amount).pk)

    def feedback(key, kind, on, **amounts):
        return confirm_settlement_feedback(record_settlement_feedback(project_id=project.pk, feedback_key=key,
            business_period_month=month, settlement_period_month=on.date().replace(day=1), feedback_kind_code=kind,
            financial_record_key=key, occurred_at=on, source_record_key=key, source_version_key="1", **amounts).pk)

    settlement = feedback("FIN02-SET-09", "SETTLEMENT", datetime(2026, 9, 20, 10, tzinfo=zone),
                          recognized_income_amount="6800", settlement_amount="7100")
    receivable = confirm_receivable(record_receivable(project_id=project.pk, request_key="fin02-ar",
        receivable_no="FIN02-AR-09", amount="6800", recognized_on=date(2026, 9, 20), due_on=date(2026, 9, 28),
        source_record_key="FIN02-AR-09", settlement_feedback_id=settlement.pk, business_period_month=month).pk)
    # 十月经办的第二次核销不会改变九月底的剩余 5,000 元。
    for on, amount in ((date(2026, 9, 25), "1800"), (date(2026, 10, 5), "500")):
        document = f"FIN02-CASH-{on.month}"
        receipt = feedback(document, "COLLECTION", datetime.combine(on, datetime.min.time(), zone),
                           collection_amount=amount)
        allocate_receivable(receivable.pk, request_key=document, receipt_id=receipt.pk, effective_on=on, amount=amount)

    password = secrets.token_urlsafe(24) + "Aa1!"
    rights = {resource: "view" for resource in (
        "finance.project_income", "finance.income", "finance.receivable", "finance.receipt", "finance.reconciliation",
        "pm.project", "pm.month_metric", "pm.revenue_board")}
    rights["finance.invoice"] = "view create update confirm"
    rights["pm.close_review"] = "view register_cost"
    create_operator(admin=admin, catalog=catalog, username="browser_income_finance", password=password,
                    department=dept, department_ids=(dept.pk,), rights=rights,
                    menus={"finance.project_income", "finance.income", "finance.invoice", "finance.reconciliation",
                           "pm.project", "pm.month_metric", "pm.revenue_board", "pm.close_review"})
    manager_password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username="browser_revenue_manager", password=manager_password,
                    department=dept, department_ids=(dept.pk,), menus={"pm.revenue_board"},
                    rights={code: "view" for code in ("pm.revenue_board", "pm.project", "finance.income")})
    return {"MBOSS_E2E_INCOME_FINANCE_PASSWORD": password, "MBOSS_E2E_REVENUE_MANAGER_PASSWORD": manager_password}
