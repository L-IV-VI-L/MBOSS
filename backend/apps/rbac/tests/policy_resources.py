"""仅用于隔离权限测试的瞬时模型和声明，不是 HR 工资模型或正式迁移。"""

from dataclasses import replace

from django.db import connection, models
from django.db.models import Q
from django.test import TestCase, TransactionTestCase

from apps.rbac.declaration import MODULE as RBAC_MODULE
from apps.rbac.services.declarations import (
    ActionSpec, FieldClass, FieldSpec, MenuSpec, ModuleSpec, Ownership, OwnershipAdapter, ResourceSpec, SCOPES,
)


class TestRecord(models.Model):
    """模拟当前/历史归属、显式账号映射和业务状态，不进入应用模型清单。"""

    department_id = models.BigIntegerField(null=True)
    owner_user_id = models.BigIntegerField(null=True)
    employee_id = models.BigIntegerField(null=True)
    project_id = models.BigIntegerField(null=True)
    label = models.CharField(max_length=64)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    tax = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=16, default="draft")

    class Meta:
        app_label = "permission_fixtures"
        managed = False
        db_table = "auth_test_record"


def object_context(record):
    """归属只取记录保存的权限部门和显式账号，不按员工 id 或姓名关联。"""
    return Ownership(record.department_id, record.owner_user_id)


def target_context(values):
    """参数仅供服务端验证后使用；记录没有映射时 owner 保持 None。"""
    return Ownership(values.get("department_id"), values.get("owner_user_id"))


def update_context(record, values):
    """修改后的权限部门和账号归属独立于员工当前任职信息。"""
    return Ownership(values.get("department_id", record.department_id), values.get("owner_user_id", record.owner_user_id))


def department_filter(ids):
    return Q(department_id__in=ids)


def owner_filter(user_id):
    return Q(owner_user_id=user_id)


def mask(value):
    """虚构金额脱敏，不返回输入值。"""
    return "***"


ADAPTER = OwnershipAdapter(object_context, target_context, department_filter, owner_filter, TestRecord, update_context)
RECORD = ResourceSpec(
    key="record", name="权限测试记录", ownership_key="fixture.record.v1", adapter=ADAPTER, scopes=SCOPES,
    actions=tuple(ActionSpec(key, key, allows_write=write, state_rule=state) for key, write, state in (
        ("view", False, ""), ("create", True, ""), ("update", True, ""), ("import", True, ""),
        ("export", False, ""), ("download", False, ""), ("calculate", True, "仅草稿可试算"),
        ("adjust", True, "仅草稿可调整"), ("review", True, "仅待复核可复核"), ("close", True, "仅已复核可封账"),
    )),
    fields=(
        FieldSpec("id", "标识", FieldClass.PUBLIC), FieldSpec("label", "标签", FieldClass.PUBLIC),
        FieldSpec("project_id", "虚构项目", FieldClass.PUBLIC),
        FieldSpec("department_id", "权限部门", FieldClass.CONTROLLED, writable=True),
        FieldSpec("owner_user_id", "账号映射", FieldClass.CONTROLLED, writable=True),
        FieldSpec("amount", "虚构金额", FieldClass.CONTROLLED, writable=True, is_sensitive=True, masker=mask),
        FieldSpec("tax", "虚构税额", FieldClass.CONTROLLED, writable=True, is_sensitive=True),
        FieldSpec("status", "状态", FieldClass.PUBLIC), FieldSpec("internal", "内部值", FieldClass.INTERNAL),
    ),
    menus=(MenuSpec("list", "测试列表", path="/fixture/records"),),
)
MODULE = ModuleSpec("fixture", "权限测试模块", (RECORD, replace(RECORD, key="detail", ownership_key="fixture.detail.v1")))
DECLARATIONS = (MODULE, RBAC_MODULE)


class ResourceTestCase(TestCase):
    """只在随机隔离测试库创建固定测试表，类结束删除，不产生生产迁移。"""

    @classmethod
    def setUpClass(cls):
        database = connection.settings_dict["NAME"]
        if not database.startswith(("mboss_model_test_", "test_")):
            raise RuntimeError("测试资源只允许在明确的隔离测试库创建。")
        with connection.schema_editor() as editor:
            editor.create_model(TestRecord)
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        with connection.schema_editor() as editor:
            editor.delete_model(TestRecord)


class ResourceTransactionTestCase(TransactionTestCase):
    """并发用例独立提交，在相同隔离库约束下创建和清理瞬时测试表。"""

    @classmethod
    def setUpClass(cls):
        if not connection.settings_dict["NAME"].startswith(("mboss_model_test_", "test_")):
            raise RuntimeError("并发测试资源只允许在隔离库创建。")
        with connection.schema_editor() as editor:
            editor.create_model(TestRecord)
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        with connection.schema_editor() as editor:
            editor.delete_model(TestRecord)
