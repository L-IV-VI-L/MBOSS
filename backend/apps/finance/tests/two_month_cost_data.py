"""两项目、两个月的 FIN-19 验收原单。隔离测试和 5174 专用空白月份共用同一组业务输入。"""

from calendar import monthrange
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import secrets

from django.conf import settings
from django.db import transaction
from django.test import Client, override_settings
from django.utils import timezone

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.core.tests.test_authentication import sign_in
from apps.finance.company_reports import RESOURCE, SOURCE_FIELDS
from apps.finance.expense_mapping_declaration import RESOURCE as MAPPING
from apps.finance.models import CompanyOperatingReport, ManualExpense
from apps.finance.services import company_reports, manual_expenses, rent_rooms
from apps.hr.models import EmployeeMonthCost
from apps.org.models import Department
from apps.pm.models import ProjectVersion
from apps.pm.services import finance_inputs
from apps.pm.services.business_costs import register_cost
from apps.pm.services.close_review import COMPONENTS, ClosingSources
from apps.rbac.services.policy import for_user
from .company_month_data import expense
from .two_month_people import (
    ZONE,
    clock,
    finish_employment,
    labor,
    live_shifts,
    roster,
    wages,
)


def month_end(month):
    return month.replace(day=monthrange(month.year, month.month)[1])


def operator(admin, catalog, dept, name, password, rights, menus, *, company=False):
    """单独建立工资、项目和财务读者角色，公司范围只授给查看经营月报的财务。"""
    return create_operator(
        admin=admin,
        catalog=catalog,
        department=dept,
        department_ids=[dept.pk],
        username=name,
        password=password,
        rights=rights,
        menus=menus,
        company_resources=set(rights) if company else (),
    )


def monthly_facts(actor, projects, period, index, code):
    """逐项目确认最终结款，并将直接费用、共享房租、公司和待归属单据分别登记。"""
    sources = {}
    for project, amount in zip(
        projects, ((2000, 1000), (1800, 1200))[index], strict=True
    ):
        key = f"{code}-SET-{project.pk}-{period:%Y%m}"
        entered = finance_inputs.record_settlement_feedback(
            project_id=project.pk,
            feedback_key=key,
            financial_record_key=key,
            feedback_kind_code="SETTLEMENT",
            occurred_at=datetime.combine(period.replace(day=22), time(10), tzinfo=ZONE),
            business_period_month=period,
            settlement_period_month=period,
            settlement_amount=str(amount),
            recognized_income_amount=str(amount),
            source_system_code="FINANCE",
            source_record_key=key,
            source_version_key="1",
            source_reference="客户确认的合成结算单 " + key,
            actor_id=actor.pk,
        )
        sources[period, project.pk] = finance_inputs.confirm_settlement_feedback(
            entered.pk, actor_id=actor.pk
        )
        register_cost(
            project,
            period,
            0,
            "0",
            "0",
            "本月没有固定或按 GSV 比例收取的主营成本",
            actor.pk,
        )
    serial = f"{code}-{period:%Y%m}"
    expense(
        actor, serial, period, "TRAVEL", ("80", "50")[index], project=projects[index]
    )
    rooms = rent_rooms.prepare(
        for_user(actor),
        period,
        Decimal((60, 90)[index]),
        [
            {"number": str(101 + i), "use": "PROJECT", "project_id": p.pk}
            for i, p in enumerate(projects)
        ],
    )
    expense(
        actor,
        serial,
        period,
        "RENT_UTILITIES_RENOVATION",
        ("60", "90")[index],
        rooms=rooms,
    )
    expense(actor, serial, period, "HANDLING_FEE", ("40", "30")[index])
    if index == 1:
        pending = ManualExpense.objects.create(
            entity_name=serial,
            voucher_no=serial + "-PENDING",
            voucher_line=1,
            period_month=period,
            expense_subject="TRAVEL",
            bearer_code="UNASSIGNED",
            amount="7.00",
            source_reference="业务已发生，承担项目有待财务确认",
            created_by=actor,
        )
        manual_expenses.confirm(pending, actor)
    return sources


def close_projects(actor, projects, period, expected):
    """选入每笔直接费用和共享份额，确保费用只被对应项目采用一次。"""
    for project, total in zip(projects, expected, strict=True):
        source = ClosingSources(
            ProjectVersion.objects.get(project=project, revision_no=1), period
        )
        fields = {
            field: [
                f.row.pk
                for f in source.expenses
                if (f.component or "MANAGEMENT_COST") == component
            ]
            for field, component in COMPONENTS.items()
        }
        if source.previous:
            fields.update(
                base_result_id=source.previous.pk,
                change_reason="按已更正的双岗人工复核项目月结",
            )
        result = source.close(
            {
                **fields,
                "source_digest": source.digest,
                "cost_scope": "CHECKED",
                "sales_treatment": "INCLUDE",
            },
            actor.pk,
        )
        assert result.total_cost == total, (project.name, result.total_cost, total)


def freeze(actor, period, revision, expected, status, reason):
    """核对公司已知成本和利润是否可确认，完全相同的重送不可新增版本。"""
    report, created = company_reports.archive(
        period, actor=actor, reason=reason, expected=revision - 1
    )
    assert created and report.revision_no == revision
    duplicate, created = company_reports.archive(
        period, actor=actor, reason=reason, expected=revision
    )
    assert not created and duplicate.pk == report.pk
    data = report.snapshot
    assert data["status"] == status, data
    assert [
        Decimal(data["summary"][k])
        for k in ("income", "project_cost", "company_expense", "known_cost")
    ] == expected
    if status == "READY":
        assert Decimal(data["summary"]["profit_after_non_operating"]) == 1620
    else:
        assert data["summary"]["profit_after_non_operating"] is None
        assert any(r["amount"] == "7.00" and r["issues"] for r in data["expenses"]), (
            data["expenses"]
        )
    return report


def assert_empty_periods(months):
    """公司归档的范围是全公司。已有任何来源或月报时须换专用月份，防止混入现存业务。"""
    for month in months:
        snapshot = company_reports.build(month)
        if (
            snapshot["projects"]
            or snapshot["expenses"]
            or snapshot["labor"]
            or EmployeeMonthCost.objects.filter(period_month=month).exists()
            or CompanyOperatingReport.objects.filter(period_month=month).exists()
        ):
            raise ValueError(f"{month:%Y-%m} 已有经营原单或月报，请更换干净的两个月。")


@transaction.atomic
def build_case(months, code, dept, actors, hr_session):
    """所有业务原单同一事务落账；任一步失败不留下半套月结。"""
    first, second = months
    hr, manager, finance = actors
    with clock(first):
        job, projects = roster(dept, first, month_end(second), code, hr, manager)
    settlements = {}

    def monthly_close(index, period, days, content, allocation, totals):
        live_shifts(projects, job, period, manager, code)
        with clock(month_end(period)):
            cost = wages(job, hr, hr_session, period, days, code)
            share = labor(cost, manager, 600, content, allocation)
            settlements.update(monthly_facts(finance, projects, period, index, code))
            close_projects(manager, projects, period, totals)
            return cost, share

    first_cost, first_allocation = monthly_close(
        0, first, 20, 600, (400, 800), (510, 830)
    )
    with clock(second):
        initial_report = freeze(
            finance, first, 1, [3000, 1340, 40, 1380], "READY", "首次月结"
        )
    # 在第二个月回改首月，只修改人工去向，冻结的月报第一版依然可查。
    with clock(second.replace(day=3)):
        labor(first_cost, manager, 900, 300, (600, 600), prior=first_allocation)
        close_projects(manager, projects, first, (710, 630))
        corrected = freeze(
            finance, first, 2, [3000, 1340, 40, 1380], "READY", "重取首月双岗人工"
        )
        assert [p["close_cost"] for p in corrected.snapshot["projects"]] == [
            "710.00",
            "630.00",
        ]
        initial_report.refresh_from_db()
        assert [p["close_cost"] for p in initial_report.snapshot["projects"]] == [
            "510.00",
            "830.00",
        ]
    monthly_close(1, second, 18, 500, (400, 700), (445, 795))
    with clock(month_end(second) + timedelta(days=1)):
        freeze(finance, second, 1, [3000, 1240, 30, 1270], "PENDING", "待核一笔归属")
    from .two_month_cash import replay_cash

    replay_cash(finance, projects, months, settlements, code)
    finish_employment(job, month_end(second), hr)
    # 离职应只影响后续月份。重读两月来源与已归档最新版，包含原单和待归属原因。
    for period in months:
        archived = CompanyOperatingReport.objects.filter(period_month=period).latest(
            "revision_no"
        )
        assert company_reports.build(period) == archived.snapshot
    return projects


def seed_two_month_costs(admin, catalog, *, month=date(2022, 3, 1), code=None):
    """为隔离库准备可查的完整月份并返回普通读者账号。重复验收应使用新隔离库或全新空白期间。"""
    if month.day != 1:
        raise ValueError("起始日期须为月初。")
    months = (month, month_end(month) + timedelta(days=1))
    if months[-1] > company_reports.previous_month(timezone.localdate()):
        raise ValueError("请使用已经结束的两个样本月份。")
    assert_empty_periods(months)
    code = code or "QA-F19-" + secrets.token_hex(3)
    dept = Department.objects.create(code=code, name="成本验收部 " + code)
    prefix = code.lower().replace("-", "_")
    password = secrets.token_urlsafe(24) + "Aa1!"
    hr = operator(
        admin,
        catalog,
        dept,
        prefix + "_hr",
        password,
        {"hr.attendance_month": "view create confirm"},
        {"hr.attendance_month"},
    )
    manager = operator(
        admin,
        catalog,
        dept,
        prefix + "_pm",
        secrets.token_urlsafe(24),
        {"pm.project": "view", "pm.labor_share": "view create count_share"},
        {"pm.labor_share"},
    )
    # 读取财务样本的岗位与写入准备账号分开，验收结束只保留部署脚本所需的临时读者。
    finance = operator(
        admin,
        catalog,
        dept,
        prefix + "_fixture",
        secrets.token_urlsafe(24),
        {name: "view" for name in SOURCE_FIELDS},
        {"pm.project"},
        company=True,
    )
    try:
        with override_settings(ALLOWED_HOSTS=[*settings.ALLOWED_HOSTS, "testserver"]):
            # 登录走独立的安全事务，再让同一普通 HR 会话上传两份工作簿。
            session = Client(enforce_csrf_checks=True)
            signed = sign_in(session, hr.username, password)
            assert signed.status_code == 200, signed.content
            projects = build_case(months, code, dept, (hr, manager, finance), session)
    finally:
        type(hr).objects.filter(pk__in=[hr.pk, manager.pk, finance.pk]).update(
            is_active=False
        )
    reader_password = secrets.token_urlsafe(24) + "Aa1!"
    rights = dict.fromkeys(
        (*SOURCE_FIELDS, RESOURCE, MAPPING, "finance.project_labor"), "view"
    )
    reader = operator(
        admin,
        catalog,
        dept,
        prefix + "_read",
        reader_password,
        rights,
        rights,
        company=True,
    )
    return {
        "MBOSS_E2E_COST_USER": reader.username,
        "MBOSS_E2E_COST_PASSWORD": reader_password,
        "MBOSS_E2E_COST_START": months[0].strftime("%Y-%m"),
        "MBOSS_E2E_COST_END": months[1].strftime("%Y-%m"),
        "MBOSS_E2E_COST_A": projects[0].name,
        "MBOSS_E2E_COST_B": projects[1].name,
    }
