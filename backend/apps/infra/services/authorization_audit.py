"""授权管理、受控写入和敏感读取的专用安全事件，不记录业务字段值。"""

import logging

from apps.infra.models import AuditLog


logger = logging.getLogger(__name__)


def record_change(*, actor, action, target=None, count=1, resource=""):
    """成功事件依赖调用方事务，只保存操作/目标和条数，不接受变更全文。"""
    if action not in {"role.create", "role.update", "role.authorize", "role.delegate", "role.assign", "department.update", "policy.write", "dictionary.create", "dictionary.update", "file.create", "file.revoke"}:
        raise ValueError("不支持的授权事件。")
    event = AuditLog(
        actor=actor, actor_label=actor.display_name or actor.username, action=action,
        resource_code=resource, target_id=str(target.pk) if target is not None else "",
        detail={"count": count},
    )
    event.full_clean()
    event.save()


def record_read(*, actor, resource, action, target=None):
    """敏感输出前记录访问；审计失败不返回数据，不保存工资或身份明文。"""
    event = AuditLog(
        actor=actor, actor_label=actor.display_name or actor.username, action="policy.read",
        resource_code=resource, target_id=str(target) if type(target) is int else "",
        detail={"operation": action},
    )
    event.full_clean()
    event.save()


def record_denial(*, actor, reason="denied"):
    """在外层写事务回滚后记录拒绝，失败审计不可用不能恢复原操作。"""
    if reason not in {"denied", "database"}:
        raise ValueError("不支持的拒绝分类。")
    try:
        event = AuditLog(
            actor=actor, actor_label=(actor.display_name or actor.username) if actor else "anonymous",
            action="policy.denied", detail={"reason": reason},
        )
        event.full_clean()
        event.save()
    except Exception:
        logger.error("授权失败审计未能保存，分类=%s", reason)
