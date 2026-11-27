"""正式工作台共用的日期、业务幂等键及项目直播间解析。"""

from datetime import date, datetime
from hashlib import sha256
from django.core.exceptions import ValidationError
from django.utils import timezone
from apps.rbac.api.business import positive_id, related
from .models import ConfirmationStatus, ProjectRoom


def report_month(request, key="period_month"):
    """读取指定参数中的业务月，未指定时沿用本月。"""
    value = request.query_params.get(key)
    if value is None:
        return timezone.localdate().replace(day=1)
    try:
        month = date.fromisoformat(value + "-01")
        if month.strftime("%Y-%m") != value:
            raise ValueError
        return month
    except (TypeError, ValueError):
        raise ValidationError("月份格式应为年和月。") from None


MAX_RANGE_MONTHS = 24


def report_months(request):
    """限制一次查询展开的月末快照数；月末版本还需计算下月首日。"""
    start = report_month(request)
    if "end_month" in request.query_params and "period_month" not in request.query_params:
        raise ValidationError("请选择起始月份。")
    end = report_month(request, "end_month") if "end_month" in request.query_params else start
    if start.year < 1000 or end >= date(9999, 12, 1):
        raise ValidationError("月份超出可用期间。")
    first = start.year * 12 + start.month - 1
    last = end.year * 12 + end.month - 1
    if not 0 <= last - first < MAX_RANGE_MONTHS:
        raise ValidationError("结束月份须在起始月之后或与其相同，单次最多查询 24 个月。")
    return [date(index // 12, index % 12 + 1, 1) for index in range(first, last + 1)]


def day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError("日期格式无效。") from exc


def instant(value):
    try:
        stamp = datetime.fromisoformat(value)
        if timezone.is_naive(stamp):
            raise ValueError
        return stamp
    except (TypeError, ValueError) as exc:
        raise ValidationError("时间应包含时区。") from exc


def request_key(request, resource):
    """应用原有业务幂等键；账号与操作一并入键，阻止跨账号碰撞探测。"""
    value = request.headers.get("Idempotency-Key")
    if not value or not value.isascii() or not 1 <= len(value) <= 128:
        raise ValidationError("缺少有效的提交标识。")
    return sha256(f"{resource}:{request.user.pk}:{value}".encode()).hexdigest()


def room_link(context, value):
    selectable = ProjectRoom.objects.select_related("project").filter(status_code=ConfirmationStatus.CONFIRMED)
    room = related(context, "pm.project_room", selectable, pk=positive_id(value))
    context.require_object("pm.project", "view", room.project)
    return room
