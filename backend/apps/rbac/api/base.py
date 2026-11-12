"""资源 API 统一接入点；模块只固定资源与方法动作，不能从请求体选择身份。"""

import logging

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError
from rest_framework import exceptions
from rest_framework.response import Response

from apps.core.api.views import IdentityAPIView
from apps.core.permissions import ReadySuperuser
from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_denial
from apps.rbac.services.policy import PolicyDenied, for_user
from apps.rbac.services.registry import get_catalog


logger = logging.getLogger(__name__)


class AuthorizationAPIView(IdentityAPIView):
    """统一记录请求拒绝，写事务已记录的失败不重复追加。"""

    def handle_exception(self, exc):
        if isinstance(exc, (PermissionDenied, ValidationError, exceptions.ValidationError, exceptions.PermissionDenied, exceptions.NotAuthenticated, DatabaseError)) and not getattr(exc, "policy_audited", False):
            actor = getattr(self.request, "_user", None)
            record_denial(actor=actor, reason="database" if isinstance(exc, DatabaseError) else "denied")
        if isinstance(exc, (ValidationError, exceptions.ValidationError)):
            # 业务校验可能引用已有敏感值，不能把原始错误文本交给未授权调用者。
            return Response({"detail": "请求内容不符合资源规则。"}, status=400)
        if not isinstance(exc, (PermissionDenied, exceptions.APIException, DatabaseError)):
            actor = getattr(self.request, "_user", None)
            record_denial(actor=actor)
            logger.error("资源入口执行失败，错误类型=%s", type(exc).__name__)
            return Response({"detail": "资源服务暂不可用。"}, status=503)
        return super().handle_exception(exc)


class ResourceAPIView(AuthorizationAPIView):
    """只有显式接入的资源可继续执行；对象、字段及业务状态仍由统一服务检查。"""

    resource_code = None
    action_map = {}

    def get_catalog(self):
        """只从服务器配置取目录，不接受客户端提供的导入路径或声明。"""
        return get_catalog()

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        action = self.action_map.get(request.method.lower())
        if action is None:
            raise PolicyDenied("action")
        self.policy = for_user(request.user, catalog=self.get_catalog())
        self.policy.require_action(self.resource_code, action)
        self.action = action


class ManagementAPIView(AuthorizationAPIView):
    """管理写入口只完成身份/查询白名单检查，授权必须由对应事务服务执行。"""

    paginated = False

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        for_user(request.user).current_user()
        validate_query(request, ("page", "page_size") if self.paginated and request.method == "GET" else ())


class ControlAPIView(ManagementAPIView):
    """契约明确的超级控制面；不作为业务资源的超级绕过基类。"""

    permission_classes = [ReadySuperuser]
