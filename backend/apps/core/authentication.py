"""只验证账号身份，不使用 Django 默认角色权限放行业务访问。"""

from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.hashers import make_password
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import PermissionDenied

from apps.core.models import User


class AccountBackend(BaseBackend):
    """密码认证及逐次账号读取；不继承 ModelBackend 的超级权限行为。"""

    def authenticate(self, request, username=None, password=None, **kwargs):
        """凭证不符、停用或不存在均返回 None，不区分账号存在性。"""
        if not isinstance(username, str) or not isinstance(password, str):
            return None
        try:
            user = User.objects.get(username=User.normalize_username(username.strip()))
        except User.DoesNotExist:
            # 不存在账号也执行哈希，避免直接跳过密码计算造成明显时差。
            make_password(password)
            return None
        valid = user.check_password(password)
        return user if valid and user.is_active else None

    def get_user(self, user_id):
        """只从数据库读取当前有效账号，不从会话缓存角色或组织授权。"""
        return User.objects.filter(pk=user_id, is_active=True).first()


class AccountSessionAuthentication(SessionAuthentication):
    """复用服务端 Session 和 CSRF 校验，身份失效以 401 表示。"""

    def authenticate_header(self, request):
        return "Session"

    def enforce_csrf(self, request):
        """保留框架校验，但不把 Origin 或框架细节放进错误响应。"""
        try:
            super().enforce_csrf(request)
        except PermissionDenied as error:
            raise PermissionDenied("CSRF 校验失败，请刷新认证状态后重试。") from error
