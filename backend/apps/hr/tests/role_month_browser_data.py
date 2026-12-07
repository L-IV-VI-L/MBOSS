"""为经理、HR 和财务各建一个部门内测试岗，使用同笔虚构结算和同一项目。"""

import secrets
from datetime import date

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services import invoices, receivables
from apps.hr.services.cooperation_templates import cooperation_templates
from apps.hr.services.custom_commission_rules import publish_rule, save_draft
from apps.hr.tests.test_performance_inputs import MONTH, PerformanceInputTests
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback


def seed_review(seed, admin, catalog):
    project = seed.projects[0]
    source = PerformanceInputTests._settlement(seed, "SET-BROWSER", settlement_amount="100000")
    rule = next(r for r in cooperation_templates() if r["code"] == "personal-share")
    draft = save_draft(
        project_id=project.pk,
        actor_id=admin.pk,
        data={
            "role_code": "HOST",
            "name": "个人结款提成",
            "effective_month": "2026-11",
            "configuration": rule["configuration"],
            "sample_inputs": rule["sample_inputs"],
        },
    )
    publish_rule(project_id=project.pk, rule_id=draft.pk, revision=draft.revision, actor_id=admin.pk)
    day = seed.start.date()
    debt = receivables.record_receivable(
        project_id=project.pk,
        request_key="browser-ar-origin",
        receivable_no="AR-100",
        settlement_feedback_id=source.pk,
        amount="100000",
        recognized_on=day,
        due_on=day,
        source_record_key="AR-100",
    )
    receivables.confirm_receivable(debt.pk)
    cash = record_settlement_feedback(
        project_id=project.pk,
        feedback_kind_code="COLLECTION",
        feedback_key="B-CASH",
        financial_record_key="BANK-100",
        business_period_month=MONTH,
        settlement_period_month=MONTH,
        occurred_at=seed.start,
        source_record_key="BANK-100",
        source_version_key="1",
        collection_amount="100000",
    )
    confirm_settlement_feedback(cash.pk)
    receivables.allocate_receivable(
        debt.pk, request_key="browser-match", receipt_id=cash.pk, effective_on=day, amount="100000"
    )
    for number, amount, issued in (("INV-B6", "60000", day), ("INV-B4", "40000", date(2026, 12, 1))):
        row = invoices.draft(
            project,
            dict(
                project_id=project.pk,
                invoice_no=number,
                gross_amount=amount,
                subject_code="ISSUER",
                issuer_name="联验主体",
                invoice_type="电子普票",
                source_record_key=number,
                business_period_month=MONTH,
                settlement_period_month=MONTH,
                issued_on=issued,
                settlement_feedback_id=source.pk,
                initial_adjustment_reason="按约定分次开票",
            ),
            admin,
            number + "-draft",
        )
        invoices.apply_command(row, "confirm", {}, admin, number + "-sign", row.action_version)
    team = {
        "pm.project": "view",
        "pm.project_room": "view",
        "pm.room": "view",
        "pm.member": "view",
        "hr.employee": "view",
        "finance.income": "view",
    }
    duties = {
        "pm": ({**team, "pm.role_month_basis": "view confirm"}, ("pm.project",)),
        "hr": (
            {
                **team,
                "pm.role_month_basis": "view",
                "hr.commission_scheme": "view",
                "hr.scheme_choice": "view",
                "hr.project_plan": "view review_month",
            },
            ("pm.project",),
        ),
        "finance": (
            {
                "finance.reconciliation": "view",
                "finance.invoice": "view",
                "finance.receipt": "view",
                "finance.receivable": "view",
                "finance.income": "view",
            },
            ("finance.reconciliation",),
        ),
    }
    environment = {}
    for role, (rights, menus) in duties.items():
        password = secrets.token_urlsafe(24) + "Aa1!"
        actor = create_operator(
            admin=admin,
            catalog=catalog,
            username="role_month_" + role,
            password=password,
            department=project.department,
            department_ids=(project.department_id,),
            rights=rights,
            menus=menus,
        )
        environment["MBOSS_E2E_ROLE_" + role.upper()] = actor.username
        environment["MBOSS_E2E_ROLE_" + role.upper() + "_PASSWORD"] = password
    return environment
