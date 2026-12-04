"""按实际结款月汇总最终结款，明细、月均和总额使用同一组已确认原单。"""
from datetime import datetime, time

from django.db.models import Case, Count, Exists, F, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from kit import money
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import Project, ProjectVersion
from apps.pm.revenue_board_declaration import RESOURCE
from .finance_inputs import settlement_month_bounds, with_current_settlement_feedback
from .month_results import _month_end


def _month_boundary(months, *, end):
    """用北京业务月的起止时刻匹配历史快照，不依赖数据库会话的时区。"""
    zone = timezone.get_default_timezone()
    def instant(month):
        return datetime.combine(_month_end(month) if end else month, time.min, tzinfo=zone)
    if len(months) == 1:
        return Value(instant(months[0]))
    return Case(*(When(occurred_at__range=settlement_month_bounds(m), then=Value(instant(m))) for m in months))


def revenue_facts(policy, months, fields, filters):
    """收入口径采用本人可见的有效确认版。在部门等过滤之前辨认同项目同月的重复原单。"""
    rows = with_current_settlement_feedback(SettlementFeedback.objects.filter(feedback_kind_code="SETTLEMENT"))
    for resource in (RESOURCE, "finance.income"):
        rows = policy.scope(resource, "view").filter(rows)
    duplicate = rows.filter(project_id=OuterRef("project_id"), occurred_at__gte=OuterRef("period_start"),
                            occurred_at__lt=OuterRef("period_end"),
                            financial_record_key=OuterRef("financial_record_key")).exclude(pk=OuterRef("pk"))
    rows = rows.filter(occurred_at__range=(settlement_month_bounds(months[0])[0], settlement_month_bounds(months[-1])[1]))
    rows = rows.alias(period_start=_month_boundary(months, end=False), period_end=_month_boundary(months, end=True))
    rows = rows.annotate(duplicate=Exists(duplicate))
    if "department_name" in fields:
        # 已经转部门的结算仍在原部门；无冻结信息的早期原单采用财务台账的兼容归属。
        departments = policy.departments_with_access("pm.project", "view", plain_fields=("department_id",))
        rows = rows.alias(owner_id=Coalesce("confirmed_department_id", "project__department_id")).annotate(
            department_name=Case(When(owner_id__in=departments, then=Coalesce("confirmed_department__name", "project__department__name"))))
    history = {"project_name": "project_name_snapshot", "project_status": "project_status_code"}
    if fields.intersection(history):
        versions = ProjectVersion.timeline.filter(project_id=OuterRef("project_id"), effective_from_at__lt=OuterRef("period_end")).filter(
            Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=OuterRef("period_start"))).order_by("-effective_from_at", "-revision_no")
        projects = policy.scope("pm.project", "view").filter(Project.objects.all()).order_by().values("pk")
        for key, column in history.items():
            if key in fields:
                permission = "name" if key == "project_name" else "status_code"
                depts = policy.departments_with_access("pm.project", "view", plain_fields=(permission,))
                # 先取月末最后一版，再决定字段可见性；不得回退到旧的可见版本。
                visible = Case(When(project_id__in=projects, department_id__in=depts, then=F(column)))
                rows = rows.annotate(**{key: Subquery(versions.annotate(shown=visible).values("shown")[:1])})
    return rows.filter(**filters)


def revenue_summary(rows, month_count):
    """范围内只要有缺额或冲突便提示待核；确认零额、没有原单分别表示。"""
    facts = rows.aggregate(amount=Sum("settlement_amount"), count=Count("pk"),
                           issues=Count("pk", filter=Q(duplicate=True) | Q(settlement_amount=None)))
    amount = facts["amount"] if not facts["issues"] else None
    return {"total": money.fmt(amount) if amount is not None else None,
            "monthly_average": money.fmt(money.div(amount, month_count)) if amount is not None else None,
            "month_count": month_count, "issue_count": facts["issues"], "source_count": facts["count"]}
