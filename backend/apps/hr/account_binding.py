"""工资本人查询依赖显式的账号与员工一对一关联；不会从姓名、工号或部门猜测。"""
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from apps.core.models import User
from apps.core.services.guards import current_superuser
from apps.rbac.api.business import positive_id
from .models import Employee


def bind_employee_account(context, job, data):
    """业务范围、动作与字段由行操作检查；身份映射另外要求有权管理账号的超级身份。"""
    actor = current_superuser(context.current_user())
    employee = Employee.objects.select_for_update().get(pk=job.employee_id)
    expected = data.get("expected_account_id")
    if expected is not None:
        expected = positive_id(expected)
    new_id = positive_id(data["account_id"]) if "account_id" in data else None
    if new_id is not None and not User.objects.select_for_update().filter(pk=new_id, is_active=True).exists():
        raise ValidationError("请选择有效的登录账号。")
    if employee.account_id == new_id:
        return employee
    if employee.account_id != expected:
        raise ValidationError("账号绑定已变化，请核对当前绑定后再办理。")
    try:
        with transaction.atomic():
            employee.account_id = new_id
            employee.updated_by_id = actor.pk
            employee.save(update_fields=["account", "updated_by", "updated_at"])
    except IntegrityError as error:
        raise ValidationError("该账号已有员工绑定，请先核对并解除原关联。") from error
    return employee
