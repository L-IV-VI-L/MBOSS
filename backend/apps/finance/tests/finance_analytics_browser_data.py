"""两个月、两家虚构品牌的经营及资金原单，所有浏览器写入前均已完成。"""

import secrets
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services import invoices, receivables
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectVersion
from apps.pm.services.finance_inputs import (
    confirm_settlement_feedback,
    record_settlement_feedback,
)


def _next_month(day):
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


@transaction.atomic
def _documents(admin, first, second, code):
    """预先确认收入、应收、票据、到账及核销。半年后的应收回查仍取当日有效的冲回。"""
    z = ZoneInfo("Asia/Shanghai")
    start = (first - timedelta(days=1)).replace(day=1)
    end = _next_month(second) - timedelta(days=1)
    dept = Department.objects.create(code=code, name="财务看板验收·" + code)
    serial = secrets.randbits(40)
    client = Client.objects.create(
        client_code=code,
        name="经营分析验收客户",
        code_month=start,
        sequence_no=serial,
        create_request_key=code,
        create_request_fingerprint="a" * 64,
    )
    for i, (brand, period, income, payment, allocation) in enumerate(
        (
            ("青岚", first, "1200", "900", "700"),
            ("云舟", second, "800", "300", "200"),
        )
    ):
        prefix = f"{code}-{i + 1}"
        day = period.replace(day=8)
        project = Project.objects.create(
            department=dept,
            client=client,
            name=brand + "·" + code,
            code_month=start,
            sequence_no=serial + i,
            project_code=prefix,
            starts_on=start,
            ends_on=end,
            create_request_key=prefix,
            create_request_fingerprint="b" * 64,
        )
        at = datetime.combine(start, time.min, z)
        ProjectVersion.objects.create(
            project=project,
            revision_no=1,
            department=dept,
            department_name_snapshot=dept.name,
            project_name_snapshot=project.name,
            project_status_code="ONGOING",
            effective_from_at=at,
            recorded_at=at,
        )

        def feedback(kind, suffix, on, **amounts):
            key = prefix + "-" + suffix
            return confirm_settlement_feedback(
                record_settlement_feedback(
                    project_id=project.pk,
                    feedback_kind_code=kind,
                    feedback_key=key,
                    financial_record_key=key,
                    business_period_month=start,
                    settlement_period_month=on.replace(day=1),
                    occurred_at=datetime.combine(on, time.min, z),
                    source_record_key=key,
                    source_version_key="1",
                    **amounts,
                ).pk
            )

        settlement = feedback(
            "SETTLEMENT",
            "SET",
            day,
            recognized_income_amount=income,
            settlement_amount=income,
        )
        debt = receivables.confirm_receivable(
            receivables.record_receivable(
                project_id=project.pk,
                request_key=prefix + "-AR",
                receivable_no=prefix + "-AR",
                amount=income,
                recognized_on=day,
                due_on=period.replace(day=28),
                source_record_key=prefix + "-AR",
                business_period_month=start,
                settlement_feedback_id=settlement.pk,
            ).pk
        )
        cash = feedback("COLLECTION", "BANK", day, collection_amount=payment)
        movement = receivables.allocate_receivable(
            debt.pk,
            request_key=prefix + "-ALLOC",
            receipt_id=cash.pk,
            effective_on=day,
            amount=allocation,
        )
        if i == 0:
            refund_day = second.replace(day=12)
            refund = feedback(
                "REFUND",
                "REF",
                refund_day,
                collection_amount="-100",
                related_financial_record_key=cash.financial_record_key,
            )
            receivables.reverse_receivable(
                debt.pk,
                request_key=prefix + "-REV",
                allocation_id=movement.pk,
                refund_id=refund.pk,
                effective_on=refund_day,
                amount="100",
            )
        for index, (issued, amount) in enumerate(
            ((day, "700"), (second.replace(day=15), "500"))
            if i == 0
            else ((day, "400"),)
        ):
            no = prefix + f"-INV{index + 1}"
            invoice = invoices.draft(
                project,
                dict(
                    project_id=project.pk,
                    invoice_no=no,
                    gross_amount=amount,
                    subject_code="QA",
                    issuer_name="验收模拟主体",
                    invoice_type="电子普票",
                    source_record_key=no,
                    business_period_month=start,
                    settlement_period_month=period,
                    issued_on=issued,
                    settlement_feedback_id=settlement.pk,
                    initial_adjustment_reason="验收分次开票",
                ),
                admin,
                no + "-D",
            )
            invoices.apply_command(
                invoice, "confirm", {}, admin, no + "-C", invoice.action_version
            )
    return dept


def seed_finance_analytics(admin, catalog, *, month=date(2023, 3, 1), code=None):
    """创建一次性部门范围的只读财务人员，仅把登录资料传给当次浏览器进程。"""
    code = code or ("QA-AN-" + secrets.token_hex(4))
    first = month.replace(day=1)
    second = _next_month(first)
    dept = _documents(admin, first, second, code)
    password = secrets.token_urlsafe(24) + "Aa1!"
    username = code.lower().replace("-", "_") + "_finance"
    resources = (
        "finance.reconciliation",
        "finance.income",
        "finance.invoice",
        "finance.receipt",
        "finance.receivable",
        "pm.project",
    )
    create_operator(
        admin=admin,
        catalog=catalog,
        username=username,
        password=password,
        department=dept,
        department_ids=(dept.pk,),
        rights=dict.fromkeys(resources, "view"),
        menus=resources[:-1],
    )
    return {
        "MBOSS_E2E_ANALYTICS_USER": username,
        "MBOSS_E2E_ANALYTICS_PASSWORD": password,
        "MBOSS_E2E_ANALYTICS_CODE": code,
        "MBOSS_E2E_ANALYTICS_START": first.isoformat()[:7],
        "MBOSS_E2E_ANALYTICS_END": second.isoformat()[:7],
        "MBOSS_E2E_ANALYTICS_CUTOFF": (second - timedelta(days=1)).isoformat(),
    }
