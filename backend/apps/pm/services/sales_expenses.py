"""部门经理按月登记项目销售费用，独立保留手工填报版本和凭据。"""
from datetime import date

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.rbac.services.policy import PolicyDenied
from ..models import Project
from .health_review import actor_memberships
from .income_plan import check_version
from .month_results import _month_end
from .operations import _decimal, _required_text


def expense_month(value):
    """浏览器和接口都使用同一 YYYY-MM 归属月，数据库按月首日保存。"""
    if not isinstance(value, str) or len(value) != 7:
        raise ValidationError("请选择有效业务月。")
    try:
        month = date.fromisoformat(value + "-01")
    except ValueError as exc:
        raise ValidationError("请选择有效业务月。") from exc
    if month.isoformat()[:7] != value:
        raise ValidationError("请选择有效业务月。")
    _month_end(month)
    return month


def is_active_month(project, month):
    """存续项目建档和结束当月，只要与该月有交集就可填报。"""
    return (project.status_code == Project.Status.ONGOING and project.starts_on < _month_end(month)
            and (project.ends_on is None or project.ends_on >= month))


def register_expense(project, month, project_version, data, actor, key):
    """调用方持有项目锁。一个提交标识只代表一个项目、月份、基线与填报内容。"""
    if "MANAGER" not in actor_memberships(project, actor, timezone.localdate()):
        raise PolicyDenied("scope")
    if not is_active_month(project, month):
        raise ValidationError("请选择存续项目有效期内的业务月。")
    amount = _decimal(data["sales_expense"], "sales_expense", 18, 2)
    if amount is None or amount < 0:
        raise ValidationError("销售费用须为零或正金额。")
    basis = _required_text(data["sales_reference"], "sales_reference", 255)
    version = data["expense_version"]
    previous_submit = project.sales_reports.filter(request_key=key).first()
    if previous_submit:
        if (type(version) is int and previous_submit.revision_no == version + 1
                and previous_submit.period_month == month and previous_submit.sales_expense == amount
                and previous_submit.source_reference == basis):
            return previous_submit
        raise ValidationError("该提交标识已使用，请刷新后核对。")
    latest = project.sales_reports.filter(period_month=month).order_by("-revision_no").first()
    check_version(latest, version)
    # 独立填报只增加一版，财务月输入、已付款报销和已保存月结继续保留各自的来源。
    return project.sales_reports.create(period_month=month, project_version=project_version,
        revision_no=version + 1, sales_expense=amount, source_reference=basis, submitted_by_id=actor, request_key=key)
