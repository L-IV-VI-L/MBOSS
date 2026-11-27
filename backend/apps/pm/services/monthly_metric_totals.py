"""按当前筛选的全部已确认项目月报汇总 GMV 和最终 GSV。"""
from decimal import localcontext
from itertools import batched

from django.db.models import Count, Q, Sum

from apps.rbac.services.declarations import Ownership
from kit import money
from .operating_rollups import LIVE_SOURCES, stale_rollup_session_ids


def filtered_metric_totals(rows, policy):
    """传入已按行权限和查询条件筛选的确认月报；两项金额分别检验完整性和明文权限。"""
    # 按原月报的部门分组，使部分部门的明文权限不能授权另一部门的金额。
    groups = list(rows.order_by().values("project_version__department_id").annotate(
        reports=Count("pk"), gmv_sum=Sum("total_gmv"), gsv_sum=Sum("final_gsv"),
        gmv_ready=Count("total_gmv", filter=Q(no_live_invalidated_at__isnull=True, live_fact_invalidated_at__isnull=True)),
        gsv_ready=Count("final_gsv", filter=Q(gsv_confirmation_note__regex=r"\S")),
    ))
    if not groups:
        return {}
    allowed = {"total_gmv", "final_gsv"}
    for group in groups:
        owner = Ownership(department_id=group["project_version__department_id"])
        states = policy.read_fields("pm.month_metric", "view", owner)
        allowed.intersection_update(key for key in ("total_gmv", "final_gsv") if states[key] == "PLAIN")
        if not allowed:
            return {}

    totals = {}
    # 单笔最多 22 位；跨项目、月份后合计可超过默认十进制精度。
    with localcontext() as arithmetic:
        arithmetic.prec = 48
        for key, prefix in (("total_gmv", "gmv"), ("final_gsv", "gsv")):
            if key in allowed:
                ready = all(group[prefix + "_ready"] == group["reports"] for group in groups)
                totals[key] = money.fmt(money.sum_money(group[prefix + "_sum"] for group in groups), 6) if ready else None

    if totals.get("total_gmv") is not None:
        # 历史实播汇总可能尚无失效标记，按列表相同的场次版本核验，独立 GSV 继续可用。
        rollups = rows.filter(source_system_code__in=LIVE_SOURCES).select_related(None).order_by("pk").only(
            "pk", "source_system_code", "input_manifest")
        for batch in batched(rollups.iterator(chunk_size=100), 100):
            if any(stale_rollup_session_ids(batch).values()):
                totals["total_gmv"] = None
                break
    return totals
