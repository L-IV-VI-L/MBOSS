"""基础资源显式声明；字典/审计全局归属，文件按上传快照，默认无授权。"""

from django.db.models import Q
from apps.infra.models import AuditLog, Dictionary, DictionaryItem, PrivateFile
from apps.rbac.services.declarations import ActionSpec, FieldClass, FieldSpec, MenuSpec, ModuleSpec, Ownership, OwnershipAdapter, ResourceSpec


def global_context(value):
    """平台全局记录没有员工部门归属，不从操作者身份推导范围。"""
    return Ownership()


def global_update(record, values):
    """字典归属创建后不变，更新由服务限制到可变元信息。"""
    return Ownership()


def hide_actor(value):
    """遮蔽发起人快照，不保留可用于关联身份的前后缀。"""
    return "***"


def file_context(record):
    """使用文件建立时的可信归属快照，不跟随上传者之后的部门变化。"""
    return Ownership(owner_user_id=record.owner_user_id, department_id=record.department_id)


def file_target(values):
    """此字典只能由文件服务构造，HTTP 不接收归属或存储元数据。"""
    return Ownership(owner_user_id=values["owner_user_id"], department_id=values["department_id"])


def file_departments(ids):
    """只消费统一策略解析后的有效部门集合。"""
    return Q(department_id__in=ids)


def file_owner(user_id):
    """SELF 对应上传账号，不按客户端文件名或任职 id 推断。"""
    return Q(owner_user_id=user_id)


def dictionary_resource(key, model, name):
    """父子资源分别声明授权；关联 id 只是定位标识，不赋予读取权。"""
    return ResourceSpec(
        key=key, name=name, ownership_key=f"infra.{key}.global.v1",
        adapter=OwnershipAdapter(global_context, global_context, query_model=model, update_context=global_update),
        scopes=frozenset({"ALL"}),
        actions=(ActionSpec("view", "查看", is_sensitive=True),
                 ActionSpec("create", "创建", is_sensitive=True, allows_write=True, state_rule="稳定编码唯一；选项所属类型必须启用"),
                 ActionSpec("update", "维护", is_sensitive=True, allows_write=True, state_rule="编码和类型不可变；选项所属类型必须启用")),
        fields=(FieldSpec("id", "标识", FieldClass.PUBLIC),
                *((FieldSpec("dictionary_id", "类型标识", FieldClass.PUBLIC),) if key == "dictionary_item" else ()),
                *(FieldSpec(field, label, FieldClass.CONTROLLED, writable=True) for field, label in (
                    ("code", "编码"), ("name", "名称"), ("description", "说明"), ("sort_order", "排序"), ("is_active", "启用")))),
        menus=(MenuSpec("manage", "数据字典", path="/dictionaries"),) if key == "dictionary" else (),
    )


MODULE = ModuleSpec("infra", "公共基础", (
    ResourceSpec(
        key="file", name="私有文件", ownership_key="infra.file.upload_snapshot.v1",
        adapter=OwnershipAdapter(file_context, file_target, department_filter=file_departments, owner_filter=file_owner, query_model=PrivateFile),
        scopes=frozenset({"ALL", "SELF", "DEPT", "DEPT_AND_CHILD", "CUSTOM"}),
        actions=(ActionSpec("view", "查看文件元信息", is_sensitive=True),
                 ActionSpec("create", "上传文件", is_sensitive=True, allows_write=True, state_rule="服务端归属、格式/大小校验和固定有效期"),
                 ActionSpec("download", "下载文件内容", is_sensitive=True),
                 ActionSpec("delete", "撤销文件", is_sensitive=True)),
        fields=(FieldSpec("id", "标识", FieldClass.PUBLIC), FieldSpec("created_at", "上传时间", FieldClass.PUBLIC),
                FieldSpec("filename", "文件名", FieldClass.CONTROLLED, writable=True),
                FieldSpec("content", "文件内容", FieldClass.CONTROLLED, writable=True, is_sensitive=True),
                *(FieldSpec(key, label, FieldClass.CONTROLLED) for key, label in (
                    ("size_bytes", "大小"), ("media_type", "类型"), ("expires_at", "到期时间"))),
                *(FieldSpec(key, key, FieldClass.INTERNAL) for key in (
                    "storage_key", "sha256", "owner_user_id", "department_id", "security_level", "revoked_at"))),
        menus=(MenuSpec("manage", "私有文件", path="/files"),),
    ),
    dictionary_resource("dictionary", Dictionary, "字典类型"),
    dictionary_resource("dictionary_item", DictionaryItem, "字典选项"),
    ResourceSpec(
        key="audit", name="安全审计", ownership_key="infra.audit.global.v1",
        adapter=OwnershipAdapter(global_context, global_context, query_model=AuditLog), scopes=frozenset({"ALL"}),
        actions=(ActionSpec("view", "查询审计", is_sensitive=True),),
        fields=(FieldSpec("id", "标识", FieldClass.PUBLIC), FieldSpec("created_at", "发生时间", FieldClass.PUBLIC),
                FieldSpec("action", "动作", FieldClass.CONTROLLED), FieldSpec("resource_code", "资源", FieldClass.CONTROLLED),
                FieldSpec("target_id", "目标标识", FieldClass.CONTROLLED),
                FieldSpec("actor_label", "发起人", FieldClass.CONTROLLED, masker=hide_actor),
                *(FieldSpec(key, key, FieldClass.INTERNAL) for key in ("detail", "actor_id", "request_id"))),
        menus=(MenuSpec("list", "安全审计", path="/audit"),),
    ),
))
