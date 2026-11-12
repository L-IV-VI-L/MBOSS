"""直播间主档登记，房间编码与项目关联分别维护。"""

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.pm.models import LiveRoom


ROOM_CODES = tuple(str(number) for number in range(1, 21))


def _text(value, field, maximum, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or len(value.strip()) > maximum or (not optional and not value.strip()):
        raise ValidationError({field: f"请填写符合要求的文本，最多 {maximum} 字。"})
    return value.strip() or None


@transaction.atomic
def create_live_room(*, room_code, name, platform_code=None, external_room_key=None, actor_id=None):
    """登记稳定房间号；相同内容重送时复用原房间，编号不接受重新分配。"""
    code = _text(room_code, "room_code", 32)
    if code not in ROOM_CODES:
        raise ValidationError({"room_code": "请选择 1 至 20 号直播间。"})
    values = {
        "name": _text(name, "name", 64),
        "platform_code": _text(platform_code, "platform_code", 32, optional=True),
        "external_room_key": _text(external_room_key, "external_room_key", 128, optional=True),
    }
    room, created = LiveRoom.objects.get_or_create(
        room_code=code, defaults={**values, "created_by_id": actor_id, "updated_by_id": actor_id},
    )
    if not created and any(getattr(room, field) != value for field, value in values.items()):
        raise ValidationError({"room_code": "该直播间编号已登记，请核对既有直播间。"})
    return room
