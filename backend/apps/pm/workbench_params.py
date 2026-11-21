"""正式工作台共用的日期、业务幂等键及项目直播间解析。"""

from datetime import date, datetime
from hashlib import sha256
from django.core.exceptions import ValidationError
from django.utils import timezone
from apps.rbac.api.business import positive_id, related
from .models import ConfirmationStatus, ProjectRoom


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
