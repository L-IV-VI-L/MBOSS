"""统一受控批量修改；业务只提供校验、状态与落库回调，不复制授权算法。"""

from collections.abc import Mapping
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from apps.infra.services.authorization_audit import record_change, record_denial
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import CatalogError
from apps.rbac.services.policy import PolicyDenied, for_user


@dataclass(frozen=True, slots=True)
class UpdateItem:
    """批量输入只带目标主键和字段值，不接收客户端的范围/角色/授权布尔值。"""

    pk: int
    values: Mapping


def update_many(*, actor, catalog, resource, action, queryset, items, validate, state_guard, apply):
    """全部目标检查后再写；任一越权、状态或审计失败整体回滚。

    validate(record, raw_values) 返回后端校验后的字段字典且不得写库；
    state_guard(record, values) 必须显式返回 True 才可继续；
    apply(record, values) 在统一锁内写入。回调都只来自可信模块代码。
    返回修改条数，不返回未经字段裁剪的模型对象。
    """
    try:
        if not isinstance(items, tuple) or not items or any(type(item) is not UpdateItem or type(item.pk) is not int or item.pk <= 0 or not isinstance(item.values, Mapping) for item in items):
            raise PolicyDenied("context")
        ids = [item.pk for item in items]
        if len(ids) != len(set(ids)) or not all(callable(callback) for callback in (validate, state_guard, apply)):
            raise PolicyDenied("context")
        with transaction.atomic(durable=True), control_transaction():
            context = for_user(actor, catalog=catalog)
            records = {record.pk: record for record in context.scope(resource, action).filter(queryset).filter(pk__in=ids).select_for_update()}
            if set(records) != set(ids):
                raise PolicyDenied()
            prepared = []
            for item in items:
                record = records[item.pk]
                context.require_write_fields(resource, action, record, item.values.keys())
                values = validate(record, item.values)
                if not isinstance(values, Mapping) or set(values) != set(item.values):
                    raise PolicyDenied("field")
                context.require_update(resource, action, record, values)
                if state_guard(record, values) is not True:
                    raise PolicyDenied("state")
                prepared.append((record, values))
            for record, values in prepared:
                apply(record, values)
            record_change(actor=context.current_user(), action="policy.write", count=len(prepared), resource=resource)
            return len(prepared)
    except (PermissionDenied, ValidationError, DatabaseError, CatalogError) as error:
        record_denial(actor=actor, reason="database" if isinstance(error, DatabaseError) else "denied")
        error.policy_audited = True
        raise
