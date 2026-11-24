"""普通财务账号在正式工作台逐笔核销，以同一张应收复核两个月的余额。"""
import secrets
from datetime import date, datetime
from zoneinfo import ZoneInfo

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services.receivables import confirm_receivable, record_receivable
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback


def seed_allocation_preview(admin, catalog, project):
    """到账及应收作为期初单据，浏览器负责实际核销、冲回和历史月复查。"""
    confirm_receivable(record_receivable(
        project_id=project.pk, request_key="fin06-browser-ar", receivable_no="FIN06-AR",
        amount="100000", recognized_on=date(2026, 9, 1), due_on=date(2026, 9, 30),
        source_record_key="FIN06-AR",
    ).pk)
    for month, amount in ((9, "50000"), (10, "20000")):
        key = f"FIN06-CASH-{month}"
        period = date(2026, month, 1)
        fields = dict(
            project_id=project.pk, feedback_key=key, business_period_month=period,
            settlement_period_month=period, feedback_kind_code="COLLECTION", financial_record_key=key,
            occurred_at=datetime(2026, month, 2, 9, tzinfo=ZoneInfo("Asia/Shanghai")),
            source_record_key=key,
        )
        receipt = confirm_settlement_feedback(record_settlement_feedback(**fields, source_version_key="1",
            collection_amount="45000" if month == 9 else amount).pk)
        # 九月旧版仍保留已确认状态，经办人只应选到将原额更正为五万元的有效版。
        if month == 9:
            confirm_settlement_feedback(record_settlement_feedback(**fields, source_version_key="2",
                supersedes_id=receipt.pk, correction_reason="按到账原单更正金额", collection_amount=amount).pk)
    password = secrets.token_urlsafe(24) + "Aa1!"
    rights = {"finance.receivable": "view allocate reverse", "finance.receipt": "view"}
    create_operator(admin=admin, catalog=catalog, username="browser_allocation_finance", password=password,
                    department=project.department, department_ids=(project.department_id,), menus=set(rights),
                    rights=rights)
    return {"MBOSS_E2E_ALLOCATION_FINANCE_PASSWORD": password}
