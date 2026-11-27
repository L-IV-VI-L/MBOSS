"""按项目、业务月登记部门经理的扣罚。首次登记采用当前财务基线，历次更正保留原单。"""
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.rbac.services.policy import PolicyDenied
from ..models import ConfirmationStatus
from .health_review import actor_memberships
from .operations import _decimal, _required_text
from .sales_expenses import is_active_month


def penalty_baseline(report, finance):
    """来源类型和行号共同区分经理登记、原财务快照，以及尚无任何来源。"""
    if report:
        return f"PM-{report.pk}"
    return f"FIN-{finance.pk}" if finance else "0"


def month_sources(project, month):
    report = project.penalty_reports.filter(period_month=month).select_related("project_version").order_by("-revision_no").first()
    finance = None if report else project.monthly_finance_inputs.filter(
        period_month=month, status_code=ConfirmationStatus.CONFIRMED).order_by("-revision_no").first()
    return report, finance


def register_penalty(project, month, version, data, actor, key, report, finance):
    """调用方在项目锁内重读权限及来源。相同提交可重试，更正只追加一版。"""
    if "MANAGER" not in actor_memberships(project, actor, timezone.localdate()):
        raise PolicyDenied("scope")
    if not is_active_month(project, month):
        raise ValidationError("请选择存续项目有效期内的业务月。")
    amount = _decimal(data["project_penalty"], "project_penalty", 18, 2)
    if amount is None or amount < 0:
        raise ValidationError("扣罚须为零或正金额。")
    basis = _required_text(data["penalty_reference"], "penalty_reference", 255)
    baseline = data["penalty_version"]
    old = project.penalty_reports.filter(request_key=key).first()
    if old:
        if (old.baseline, old.period_month, old.project_penalty, old.source_reference) == (baseline, month, amount, basis):
            return old
        raise ValidationError("该提交标识已使用，请重新查询。")
    if baseline != penalty_baseline(report, finance):
        raise ValidationError("本月扣罚来源已更新，请重新查询。")
    return project.penalty_reports.create(project_version=version, period_month=month,
        revision_no=report.revision_no + 1 if report else 1, project_penalty=amount, source_reference=basis,
        submitted_by_id=actor, request_key=key, baseline=baseline)
