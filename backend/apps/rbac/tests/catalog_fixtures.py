"""目录接入测试用声明与虚构归属适配器，不在正式配置中注册。"""

from django.db.models import Q

from apps.rbac.services.declarations import (
    ActionSpec, FieldClass, FieldSpec, MenuSpec, ModuleSpec,
    Ownership, OwnershipAdapter, ResourceSpec, SCOPES,
)


def object_context(record):
    """测试对象从服务端既有属性取得归属；不读取请求身份。"""
    return Ownership(record.department_id, record.owner_user_id)


def target_context(validated_data):
    """这里只模拟服务端已校验后的数据，真实校验由业务服务负责。"""
    return Ownership(validated_data.get("department_id"), validated_data.get("owner_user_id"))


def department_filter(department_ids):
    """提供部门查询条件，不在模块中自行决定授权部门集合。"""
    return Q(department_id__in=department_ids)


def owner_filter(user_id):
    """提供显式账号所有者查询条件，员工 id 不自动等同账号 id。"""
    return Q(owner_user_id=user_id)


def mask_amount(value):
    """测试脱敏器不返回输入明文；实际业务脱敏规则需另行确认。"""
    return "***"


ADAPTER = OwnershipAdapter(object_context, target_context, department_filter, owner_filter)
RECORD = ResourceSpec(
    key="record", name="虚构记录", ownership_key="demo.record.v1", adapter=ADAPTER, scopes=SCOPES,
    actions=(ActionSpec("view", "查看"), ActionSpec("update", "修改", allows_write=True), ActionSpec("export", "导出")),
    fields=(
        FieldSpec("id", "编号", FieldClass.PUBLIC),
        FieldSpec("department_id", "归属部门", FieldClass.CONTROLLED, writable=True),
        FieldSpec("amount", "金额", FieldClass.CONTROLLED, is_sensitive=True, masker=mask_amount),
        FieldSpec("internal_note", "内部说明", FieldClass.INTERNAL),
    ),
    menus=(MenuSpec("list", "记录列表", path="/demo/records"),),
)
DEMO = ModuleSpec("demo", "虚构模块", (RECORD,))
