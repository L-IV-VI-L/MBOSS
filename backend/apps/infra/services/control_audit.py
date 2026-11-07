"""目录同步与模块开关的最小审计入口；完整审计策略在 BASE-09 扩展。"""

import logging

from apps.infra.models import AuditLog


logger = logging.getLogger(__name__)


def record_catalog_sync(*, created, updated, unchanged):
    """仅记录维护操作的计数，与目录变更在调用方同一事务中提交。"""
    event = AuditLog(
        actor_label="management:sync_modules", action="catalog.sync",
        detail={"created": created, "updated": updated, "unchanged": unchanged},
    )
    event.full_clean()
    event.save()


def record_module_state(*, actor, module, before, after):
    """仅保存可信账号快照、模块编码和布尔开关，不接受任意审计详情。"""
    event = AuditLog(
        actor=actor, actor_label=actor.display_name or actor.username,
        action="module.set_enabled", target_id=module.code,
        detail={"before": before, "after": after},
    )
    event.full_clean()
    event.save()


def record_control_failure(action, reason, *, actor=None, target_id=""):
    """回滚后独立记录固定错误分类；审计库不可用时只输出安全的运维提示。

    不记录异常原文、声明全文或请求数据。调用方不可在外层业务事务中使用。
    失败审计写不进去也不能恢复已经失败的业务变更。
    """
    if action not in {"catalog.sync", "module.set_enabled"} or reason not in {"conflict", "invalid", "denied", "database"}:
        raise ValueError("不支持的控制面失败审计分类。")
    try:
        event = AuditLog(
            actor=actor, actor_label=(actor.display_name or actor.username) if actor else (
                "management:sync_modules" if action == "catalog.sync" else "platform:control"
            ),
            action=f"{action}.failed", target_id=target_id, detail={"reason": reason},
        )
        event.full_clean()
        event.save()
    except Exception:
        # 审计不可用时保持原操作失败，不把原始数据库异常或敏感参数写入日志。
        logger.error("控制面失败审计未能保存，操作=%s，分类=%s", action, reason)
