"""部门经理以品牌方确认的对账单登记业务月最终 GSV，更正仅追加版本。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from apps.pm.models import ConfirmationStatus, MonthlyMetric
from apps.pm.workbench_params import day
from apps.rbac.services.policy import PolicyDenied
from .health_review import actor_memberships
from .operations import _decimal, _required_text, confirm_monthly_metric, record_monthly_metric


def confirmed_month(project, month):
    """同一月报系列包括实播汇总、历史月报和品牌对账版。"""
    return project.monthly_metrics.filter(period_month=month, status_code=ConfirmationStatus.CONFIRMED
        ).select_related("project_version").order_by("-revision_no")


@transaction.atomic
def register_statement(project, month, version, current, previous, data, actor, key):
    """调用方持有项目锁。更正只替换独立 GSV，保留实播事实的证据链和失效状态。"""
    if "MANAGER" not in actor_memberships(project, actor, timezone.localdate()):
        raise PolicyDenied("scope")
    amount = _decimal(data["statement_amount"], "statement_amount", 22, 6)
    if amount is None or amount < 0:
        raise ValidationError("请填写有效的非负最终 GSV。")
    received = day(data["statement_received"])
    if not month <= received <= timezone.localdate():
        raise ValidationError("收单日应在业务月首日至今天之间。")
    reference = _required_text(data["statement_reference"], "statement_reference", 255)
    base = data["statement_baseline"]
    if type(base) is not int or base < 0:
        raise ValidationError("请重新读取月报版本。")
    facts = {"received_on": received.isoformat(), "baseline": base}
    existing = project.monthly_metrics.filter(source_system_code=MonthlyMetric.BRAND_STATEMENT, source_record_key=key).first()
    if existing:
        if (existing.period_month, existing.final_gsv, existing.source_reference,
            existing.input_manifest["brand_statement"]) == (month, amount, reference, facts):
            return existing
        raise ValidationError("该提交标识已用于其他对账内容。")
    if base != (current.pk if current else 0):
        raise ValidationError("月报已换版，请重新查询后核对。")
    if previous and received.isoformat() < previous.input_manifest["brand_statement"]["received_on"]:
        raise ValidationError("更正单的收单日早于已登记的对账单。")
    if confirmed_month(project, month).filter(source_system_code=MonthlyMetric.BRAND_STATEMENT,
                                              source_reference=reference).exists():
        raise ValidationError("原单已登记，请填写品牌更正单的单号或可区分的版本。")
    series = int(previous.source_version_key) + 1 if previous else 1
    # 若历史归属已被追溯更正，旧版实播只在原月报查阅，避免移入另一部门。
    operating = current if current and current.project_version_id == version.pk else None
    manifest = {k: operating.input_manifest[k] for k in ("origin", "method", "rollup")
                if operating and k in operating.input_manifest}
    manifest.update(brand_statement=facts, operating_metric_id=operating.pk if operating else None)
    metric = record_monthly_metric(project_id=project.pk, project_version_id=version.pk, period_month=month,
        source_system_code=MonthlyMetric.BRAND_STATEMENT, source_record_key=key, source_version_key=str(series),
        source_line_key="ROOT", source_reference=reference, input_manifest=manifest, final_gsv=amount,
        gsv_confirmation_note=f"品牌方确认的月度对账单（第 {series} 版）", actor_id=actor,
        total_gmv=operating.total_gmv if operating else None, total_ad_spend=operating.total_ad_spend if operating else None,
        live_duration_seconds=operating.live_duration_seconds if operating else None)
    if operating and (operating.no_live_invalidated_at or operating.live_fact_invalidated_at):
        metric.no_live_invalidated_at = operating.no_live_invalidated_at
        metric.live_fact_invalidated_at = operating.live_fact_invalidated_at
        metric.save(update_fields=["no_live_invalidated_at", "live_fact_invalidated_at"])
    return confirm_monthly_metric(metric.pk, actor_id=actor)
