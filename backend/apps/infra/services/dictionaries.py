"""字典读写入口：父子独立授权，统一锁内重查，写后不返回未授权字段。"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from apps.infra.models import Dictionary, DictionaryItem
from apps.infra.services.authorization_audit import record_change, record_denial
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import CatalogError
from apps.rbac.services.policy import PolicyDenied, for_user


FIELDS = ("code", "name", "description", "sort_order", "is_active")
MUTABLE = FIELDS[1:]


def resource(parent_id):
    """路由确定父子资源，不接受请求体自选模型。"""
    return "infra.dictionary_item" if parent_id is not None else "infra.dictionary"


def parent(context, parent_id):
    """子资源入口必须先通过父类型 view；随后仍独立检查选项动作。"""
    context.require_action("infra.dictionary", "view")
    row = context.scope("infra.dictionary", "view").filter(Dictionary.objects.all()).filter(pk=parent_id).first()
    if row is None:
        raise PolicyDenied()
    return row


def rows(*, actor, parent_id=None):
    """管理列表包含停用项供恢复，范围先于分页；不提供业务可选值接口。"""
    context = for_user(actor)
    if parent_id is not None:
        parent(context, parent_id)
    code = resource(parent_id)
    context.require_action(code, "view")
    query = DictionaryItem.objects.filter(dictionary_id=parent_id) if parent_id is not None else Dictionary.objects.all()
    return context.scope(code, "view").filter(query).order_by("pk")


def writable(context, code, action, record, keys):
    """交互提示复用统一逐字段判定，不把 view 字段策略当成写权限。"""
    result = []
    for key in keys:
        try:
            context.require_write_fields(code, action, record, (key,))
            result.append(key)
        except PolicyDenied:
            pass
    return result


def create_fields(*, actor, parent_id=None):
    """返回当前创建能力，父类型停用时不呈现可执行创建入口。"""
    context = for_user(actor)
    if parent_id is not None and not parent(context, parent_id).is_active:
        return []
    code = resource(parent_id)
    try:
        target = context.require_create(code, {})
        return writable(context, code, "create", target, FIELDS)
    except PolicyDenied:
        return []


def output(*, actor, row, parent_id=None):
    """固定字段投影，不展开子项；能力提示每次重新检查。"""
    context = for_user(actor)
    enabled = parent_id is None or parent(context, parent_id).is_active
    code = resource(parent_id)
    keys = ("id", *FIELDS, *(("dictionary_id",) if parent_id is not None else ()))
    data = context.project(code, "view", row, {key: getattr(row, key) for key in keys})
    return {**data, "editable_fields": writable(context, code, "update", row, MUTABLE) if enabled else []}


def save(*, actor, values, parent_id=None, pk=None):
    """创建/修改仅接受白名单；成功审计与字典写入同事务，失败独立记录。"""
    try:
        with transaction.atomic(durable=True), control_transaction():
            context = for_user(actor)
            code = resource(parent_id)
            context.require_action(code, "create" if pk is None else "update")
            if parent_id is not None and not parent(context, parent_id).is_active:
                raise PolicyDenied("state")
            if not isinstance(values, dict) or not values or set(values) - set(FIELDS if pk is None else MUTABLE):
                raise ValidationError("字典字段不合法。")
            if pk is None and not {"code", "name"}.issubset(values):
                raise ValidationError("创建字典须提供编码和名称。")
            for key, value in values.items():
                if (key == "is_active" and type(value) is not bool
                    or key == "sort_order" and (type(value) is not int or not 0 <= value <= 2147483647)
                    or key in ("code", "name", "description") and not isinstance(value, str)):
                    raise ValidationError("字典字段类型不合法。")
            model = DictionaryItem if parent_id is not None else Dictionary
            if pk is None:
                target = context.require_create(code, values)
                context.require_write_fields(code, "create", target, values.keys())
                row = model(**({"dictionary_id": parent_id} if parent_id is not None else {}))
            else:
                query = model.objects.all()
                if parent_id is not None:
                    query = query.filter(dictionary_id=parent_id)
                row = context.scope(code, "update").filter(query).filter(pk=pk).select_for_update().first()
                if row is None:
                    raise PolicyDenied()
                context.require_update(code, "update", row, values)
            for key, value in values.items():
                setattr(row, key, value)
            row.full_clean()
            row.save()
            record_change(actor=context.current_user(), action="dictionary.create" if pk is None else "dictionary.update", target=row, resource=code)
    except (PermissionDenied, ValidationError, DatabaseError, CatalogError) as error:
        record_denial(actor=actor, reason="database" if isinstance(error, DatabaseError) else "denied")
        error.policy_audited = True
        raise
