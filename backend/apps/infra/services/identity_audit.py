"""认证及受保护账号变更的专用审计；不接收任意请求体或凭证。"""

import logging

from apps.infra.models import AuditLog


logger = logging.getLogger(__name__)
ACTIONS = frozenset({
    "auth.login", "auth.logout", "auth.password_change", "auth.reauthenticate", "account.create", "account.update",
    "account.reset_password", "account.superuser", "account.bootstrap", "account.recover",
})


def record_identity(action, *, actor=None, target=None, maintenance=False):
    """调用方事务内写成功事件；只保存可信身份、目标及操作名称。"""
    if action not in ACTIONS:
        raise ValueError("不支持的身份审计事件。")
    event = AuditLog(
        action=action, actor=actor,
        actor_label="management:identity" if maintenance else (actor.display_name or actor.username) if actor else "anonymous",
        target_id=str(target.pk) if target else "",
    )
    event.full_clean()
    event.save()


def record_identity_failure(action, *, actor=None, reason="denied"):
    """业务回滚后独立记录安全分类，不记录密码、哈希、会话、CSRF 或登录原文。"""
    if action not in ACTIONS or reason not in {"denied", "invalid", "database", "credentials", "throttled"}:
        raise ValueError("不支持的身份审计分类。")
    try:
        event = AuditLog(
            action=f"{action}.failed", actor=actor,
            actor_label=(actor.display_name or actor.username) if actor else "anonymous",
            detail={"reason": reason},
        )
        event.full_clean()
        event.save()
    except Exception:
        logger.error("身份失败审计未能保存，操作=%s，分类=%s", action, reason)
