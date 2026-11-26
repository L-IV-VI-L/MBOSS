"""按实际场次和确认区间统计一个直播间的班次。金额在单班与全天分别加总后计算比值。"""

from decimal import localcontext
from kit.money import div, sum_money
from .operating_analysis import _intervals, _seconds


def ratio(gmv, denominator):
    """GMV、消耗及实际上播时长沿用原单精度，仅最终输出四舍五入到两位。"""
    if gmv is None or denominator is None or denominator <= 0:
        return None
    with localcontext() as context:
        context.prec = 64
        return format(div(gmv, denominator), "f")


def total(values):
    if not values or any(x is None for x in values):
        return None
    with localcontext() as context:
        context.prec = 64
        return sum_money(values)


def covered_amounts(session, metrics):
    """空缺、重叠或越过实播边界的区间均不能入账，GMV 与消耗分别检查。"""
    start, end = session.actual_start_at, session.actual_end_at
    if end is None or end <= start or not metrics:
        return None, None
    windows = [(m.interval_start_at, m.interval_end_at) for m in metrics]
    duration, overlap = _intervals(windows)
    if (
        overlap
        or duration != end - start
        or min(a for a, _ in windows) < start
        or max(b for _, b in windows) > end
    ):
        return None, None
    return total([m.gmv for m in metrics]), total([m.ad_spend for m in metrics])


def results(gmv, spend, seconds, allow_gmv, allow_spend):
    """未获准读取的输入同时裁掉对应比值，已授权但缺值的结果保留为空。"""
    output = {"seconds": seconds}
    if allow_gmv:
        output["gmv"] = gmv
        with localcontext() as context:
            context.prec = 64
            output["hourly_gmv"] = ratio(gmv * 3600 if gmv is not None else None, seconds)
    if allow_spend:
        output["ad_spend"] = spend
    if allow_gmv and allow_spend:
        output["roi"] = ratio(gmv, spend)
    return output


def shift_line(shift, sessions, metrics, allow_gmv, allow_spend, sources_complete):
    """同班多场合并实际时长。未归日、未确认及同一房间重叠时保留待核。"""
    complete = (
        sources_complete
        and bool(sessions)
        and all(
            s.status_code == "CONFIRMED"
            and s.actual_end_at
            and s.business_date == shift.business_date
            and s.project_room_id == shift.project_room_id
            for s in sessions
        )
    )
    windows = [(s.actual_start_at, s.actual_end_at) for s in sessions if s.actual_end_at]
    duration, overlap = _intervals(windows)
    timed = complete and not overlap
    seconds = _seconds(duration) if timed else None
    amounts = [covered_amounts(s, metrics.get(s.pk, ())) for s in sessions] if timed else []
    gmv, spend = total([g for g, _ in amounts]), total([v for _, v in amounts])
    result = results(gmv, spend, seconds, allow_gmv, allow_spend)
    result.update(
        shift_id=shift.pk,
        shift_code=shift.shift_code,
        actual_start_at=min((s.actual_start_at for s in sessions), default=None),
        actual_end_at=max((b for _, b in windows), default=None) if timed else None,
    )
    if not sessions:
        result["state"] = "已取消" if shift.status_code == "CANCELLED" else "待登记实播"
    elif not timed:
        result["state"] = "实播待核对"
    elif (
        not all(metrics.get(s.pk) for s in sessions)
        or (allow_gmv and gmv is None)
        or (allow_spend and spend is None)
    ):
        result["state"] = "经营区间待核对"
    else:
        result["state"] = "已确认"
    return result


def day_summary(lines, windows, has_unassigned):
    """全天只计算一次成交总额除以消耗总额；同房间跨班重叠不能重复计算。"""
    contributing = [row for row in lines if row["state"] != "已取消"]
    _, overlap = _intervals(windows)
    complete = bool(contributing) and not overlap and not has_unassigned
    allow_gmv = bool(contributing) and all("gmv" in r for r in contributing)
    allow_spend = bool(contributing) and all("ad_spend" in r for r in contributing)

    def summed(key):
        return total([r.get(key) for r in contributing]) if complete else None

    return results(summed("gmv"), summed("ad_spend"), summed("seconds"), allow_gmv, allow_spend)
