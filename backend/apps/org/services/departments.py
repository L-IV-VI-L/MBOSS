"""最小部门控制面；不维护员工任职历史，树变更使用统一串行锁防并发成环。"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from apps.core.services.guards import current_superuser
from apps.infra.services.authorization_audit import record_change, record_denial
from apps.org.models import Department
from apps.org.services.catalog_codes import next_catalog_code
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import CatalogError
from apps.rbac.services.policy import PolicyDenied


def list_departments(*, actor):
    """超级控制面按稳定顺序读取最小部门，不开放员工或任职资料。"""
    current_superuser(actor)
    return Department.objects.order_by("sort_order", "pk")


def get_department(*, actor, department_id):
    """部门不存在和不可访问统一拒绝，避免通过详情错误区分目标。"""
    department = list_departments(actor=actor).filter(pk=department_id).first()
    if department is None:
        raise PolicyDenied()
    return department


@transaction.atomic
def create_department(*, name, code="", parent_id=None, is_active=True, sort_order=0):
    """两个入口在各自授权后共用部门流水，兼容旧客户端显式提交编码。"""
    if not isinstance(name, str) or not isinstance(code, str):
        raise ValidationError("部门编码与名称须为文本。")
    department = Department(name=name.strip(), code=code.strip(), parent_id=parent_id,
                            is_active=is_active, sort_order=sort_order)
    if not department.code:
        department.code = next_catalog_code(scope="department", prefix="D", records=Department.objects.all())
    department.full_clean()
    department.save(force_insert=True)
    return department


def save_department(*, actor, values, department_id=None):
    """超级控制面新建或修改部门；父链循环、状态及成功审计在同一锁内核对。

    values 为允许字段字典，返回 Department；不提供级联删除或员工任职修改。
    """
    try:
        with transaction.atomic(durable=True), control_transaction():
            current = current_superuser(actor)
            if not isinstance(values, dict) or not values or set(values) - {"code", "name", "parent_id", "is_active", "sort_order"}:
                raise ValidationError("部门字段不合法。")
            if "is_active" in values and type(values["is_active"]) is not bool:
                raise ValidationError("部门状态必须为 bool。")
            for key, value in (("department_id", department_id), ("parent_id", values.get("parent_id"))):
                if value is not None and (type(value) is not int or value <= 0):
                    raise ValidationError("部门关联标识不合法。")
            if department_id is None:
                if "name" not in values:
                    raise ValidationError("请填写部门名称。")
                department = create_department(**values)
            else:
                department = Department.objects.filter(pk=department_id).first()
                if department is None:
                    raise PolicyDenied()
                # 旧版编辑表单会回传原编码。改名、调整上级均不得改动工号和导入所用的编码。
                if "code" in values and values["code"] != department.code:
                    raise ValidationError({"code": "已创建的部门编码不可修改。"})
                for field, value in values.items():
                    setattr(department, field, value)
                department.full_clean()
                department.save()
            record_change(actor=current, action="department.update", target=department)
            return department
    except (PermissionDenied, ValidationError, DatabaseError, CatalogError) as error:
        record_denial(actor=actor, reason="database" if isinstance(error, DatabaseError) else "denied")
        raise
