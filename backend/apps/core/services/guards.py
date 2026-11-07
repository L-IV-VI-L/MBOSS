"""从可信认证对象重取账号；不是用客户端 id 代替登录认证的入口。"""

from django.core.exceptions import PermissionDenied

from apps.core.models import User


def current_identity(actor):
    """返回当前有效身份；事务调用时同时确认请求未使用旧认证版本。"""
    actor_id = actor.pk if isinstance(actor, User) and type(actor.pk) is int else None
    current = User.objects.filter(pk=actor_id, is_active=True).first()
    if current is None or current.auth_version != actor.auth_version:
        raise PermissionDenied("身份已失效，请重新登录。")
    return current


def current_superuser(actor):
    """调用方应先取得控制锁；返回已改密的当前超级身份或拒绝。"""
    current = current_identity(actor)
    if not current.is_superuser or current.must_change_password:
        raise PermissionDenied("当前身份不可执行受保护账号管理。")
    return current
