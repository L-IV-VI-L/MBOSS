"""区分认证自助入口、受保护控制面与尚未接入的业务 API。"""

from rest_framework.permissions import BasePermission


class DenyUnintegratedBusinessAccess(BasePermission):
    """未显式接入统一策略的业务视图一律拒绝，登录成功不自动授予访问权。"""

    message = "业务接口尚未接入统一权限服务。"

    def has_permission(self, request, view):
        return False


class ReadySuperuser(BasePermission):
    """控制面入口要求有效超级账号且已完成改密；服务事务内仍须重查。"""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_active and user.is_superuser and not user.must_change_password)
