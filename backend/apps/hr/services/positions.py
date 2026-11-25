"""维护供花名册选择的部门岗位主档。"""

from django.core.exceptions import ValidationError
from django.core.validators import validate_slug
from django.db import IntegrityError, transaction

from apps.hr.models import Position
from apps.org.models import Department


def validate_grade_level(value, field):
    """个人岗级和岗位默认值沿用数据库可容纳的有符号整数。"""
    if value is not None and (type(value) is not int or not -(2**31) <= value <= 2**31 - 1):
        raise ValidationError({field: "岗级须填写整数或留空。"})
    return value


def create_position(*, department_id: int, code: str, name: str, default_grade_level=None,
                    actor_id: int | None = None) -> Position:
    """为启用部门创建岗位，同一部门的岗位编码唯一。"""

    if type(department_id) is not int or department_id <= 0:
        raise ValidationError({"department_id": "请选择启用的部门。"})
    department = Department.objects.filter(pk=department_id, is_active=True).first()
    if department is None:
        raise ValidationError({"department_id": "请选择启用的部门。"})
    if not isinstance(code, str) or not code.strip():
        raise ValidationError({"code": "请输入岗位编码。"})
    code = code.strip()
    try:
        validate_slug(code)
    except ValidationError as error:
        raise ValidationError({"code": "岗位编码只允许英文字母、数字、连字符和下划线。"}) from error
    if not isinstance(name, str) or not name.strip():
        raise ValidationError({"name": "请输入岗位名称。"})

    position = Position(
        department=department,
        code=code.upper(),
        name=name.strip(),
        default_grade_level=validate_grade_level(default_grade_level, "default_grade_level"),
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    existing = Position.objects.filter(department=department, code=position.code)
    if existing.exists():
        raise ValidationError({"code": "该部门已使用此岗位编码。"})
    position.full_clean(validate_constraints=False)
    try:
        with transaction.atomic():
            position.save(force_insert=True)
    except IntegrityError as error:
        if existing.exists():
            raise ValidationError({"code": "该部门已使用此岗位编码。"}) from error
        raise
    return position
