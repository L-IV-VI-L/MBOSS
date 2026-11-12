"""只读审计查询；固定字段投影，不读取或展开原始 JSON 详情。"""

from apps.infra.models import AuditLog
from apps.infra.services.authorization_audit import record_read
from apps.rbac.services.policy import PolicyDenied, for_user


FIELDS = ("id", "created_at", "action", "resource_code", "target_id", "actor_label")


def query_fields(*, actor):
    """只有全范围明文的字段才允许筛选，返回交互提示不代替下次检查。"""
    context = for_user(actor)
    result = []
    for key in ("action", "resource_code", "created_at"):
        try:
            context.require_query_fields("infra.audit", "view", (key,))
            result.append(key)
        except PolicyDenied:
            pass
    return result


def rows(*, actor, filters):
    """先鉴权字段和范围，再精确筛选和分页；不支持自由 SQL/搜索/排序。"""
    context = for_user(actor)
    context.require_action("infra.audit", "view")
    keys = {"created_at" if key in ("start", "end") else key for key in filters}
    context.require_query_fields("infra.audit", "view", keys)
    query = context.scope("infra.audit", "view").filter(AuditLog.objects.all())
    for key, value in filters.items():
        query = query.filter(**{{"start": "created_at__gte", "end": "created_at__lte"}.get(key, key): value})
    return query.only(*FIELDS).order_by("-pk")


def output(*, actor, row):
    """输出仅含声明的标量，不触碰原始 detail 或身份关联。"""
    return for_user(actor).project("infra.audit", "view", row, {key: getattr(row, key) for key in FIELDS})


def record_access(*, actor, pk=None):
    """每次成功请求只记一条访问事件，失败时调用方不得返回已准备的数据。"""
    context = for_user(actor)
    context.require_action("infra.audit", "view")
    record_read(actor=context.current_user(), resource="infra.audit", action="view", target=pk)
