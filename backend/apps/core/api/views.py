"""认证例外及受保护账号控制面；业务状态和事务均由服务实现。"""

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied, ValidationError as DjangoValidationError
from django.db import DatabaseError
from django.db.models import Case, Q, Value, When
from django.contrib.sessions.backends.base import UpdateError
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from rest_framework import exceptions, permissions
from rest_framework.response import Response
from rest_framework.views import APIView
from apps.infra.api.pagination import APIPagination

from apps.core.api.serializers import (
    AccountOutput, AccountSearchInput, CreateAccountInput, IdentityOutput, LoginInput, OwnPasswordInput,
    PasswordInput, SuperuserInput, UpdateAccountInput,
)
from apps.core.models import User
from apps.core.permissions import ReadySuperuser
from apps.core.services import accounts, sessions
from apps.core.services.guards import current_superuser
from apps.rbac.services.declarations import CatalogError
from apps.infra.services.identity_audit import record_identity_failure


def csrf_failure(request, reason=""):
    """统一 CSRF 错误不回显 Origin、token 或框架内部失败详情。"""
    if request.path == "/api/core/auth/login/":
        record_identity_failure("auth.login", reason="invalid")
    return JsonResponse({"detail": "CSRF 校验失败，请刷新认证状态后重试。"}, status=403, headers={"Cache-Control": "no-store"})


class IdentityAPIView(APIView):
    """认证审计和会话错误转换；公共协议统一最终安全错误响应。"""

    permission_classes = [permissions.IsAuthenticated]
    audit_action = None

    def get_authenticate_header(self, request):
        """匿名登录错误也使用统一的 401，不因该视图禁用认证器而转为 403。"""
        return "Session"

    def finalize_response(self, request, response, *args, **kwargs):
        """身份与 CSRF 响应不允许浏览器或代理缓存。"""
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response

    def handle_exception(self, exc):
        # 服务已记录事务失败；这里只补充进入服务前的权限、CSRF 和输入拒绝。
        if self.audit_action and self.request.method not in {"GET", "HEAD", "OPTIONS"} and isinstance(
            exc, (exceptions.PermissionDenied, exceptions.NotAuthenticated, exceptions.ValidationError, exceptions.ParseError)
        ):
            actor = getattr(self.request, "_user", None)
            record_identity_failure(self.audit_action, actor=actor if isinstance(actor, User) else None, reason="denied")
        if isinstance(exc, sessions.LoginRejected):
            exc = exceptions.Throttled(wait=exc.wait, detail=str(exc)) if exc.wait else exceptions.AuthenticationFailed(str(exc))
        elif isinstance(exc, DjangoValidationError):
            exc = exceptions.ValidationError(exc.message_dict if hasattr(exc, "message_dict") else exc.messages)
        elif isinstance(exc, DjangoPermissionDenied):
            exc = exceptions.PermissionDenied(str(exc))
        elif isinstance(exc, (DatabaseError, CatalogError, UpdateError)):
            # 不返回 SQL、连接参数、声明全文或异常原文。
            return Response({"detail": "认证服务暂不可用，请稍后重试。"}, status=503)
        return super().handle_exception(exc)


class CsrfView(IdentityAPIView):
    """公开握手只提供 CSRF token，不提供任何业务数据。"""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request):
        return Response({"csrf_token": get_token(request._request)})


@method_decorator(csrf_protect, name="dispatch")
class LoginView(IdentityAPIView):
    """匿名登录仍强制 CSRF，不依赖 SessionAuthentication 的已登录检查。"""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    audit_action = "auth.login"

    @sensitive_variables()
    def post(self, request):
        data = LoginInput(data=request.data)
        data.is_valid(raise_exception=True)
        user = sessions.login_session(request._request, **data.validated_data)
        return Response(IdentityOutput(user).data)


class MeView(IdentityAPIView):
    """读取当前身份最小信息，允许尚未完成首次改密的账号访问。"""

    def get(self, request):
        return Response(IdentityOutput(request.user).data)


class CapabilitiesView(IdentityAPIView):
    """前端读取后端当前入口能力，写入时服务仍重新执行完整检查。"""

    def get(self, request):
        return Response(sessions.current_capabilities(request.user))


class LogoutView(IdentityAPIView):
    """撤销当前会话，不接收目标账号 id。"""

    audit_action = "auth.logout"
    def post(self, request):
        sessions.logout_session(request._request)
        return Response(status=204)


class OwnPasswordView(IdentityAPIView):
    """凭当前密码自行改密，不允许替他人选择目标。"""

    audit_action = "auth.password_change"
    @sensitive_variables()
    def post(self, request):
        data = OwnPasswordInput(data=request.data)
        data.is_valid(raise_exception=True)
        user = sessions.change_own_password(request._request, **data.validated_data)
        return Response(IdentityOutput(user).data)


class AccountControlView(IdentityAPIView):
    """身份控制面仍仅超级账号可用；普通角色成员/元信息走 RBAC 受限服务。"""

    permission_classes = [ReadySuperuser]


class AccountPagination(APIPagination):
    """控制面列表显式分页，不用截断结果隐藏剩余账号。"""

    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 100


class AccountsView(AccountControlView):
    """受保护账号清单与普通账号创建，不处理员工花名册。"""

    audit_action = "account.create"
    def get(self, request):
        current_superuser(request.user)
        pagination = AccountPagination()
        users = pagination.paginate_queryset(User.objects.order_by("pk"), request)
        return pagination.get_paginated_response(AccountOutput(users, many=True).data)

    @sensitive_variables()
    def post(self, request):
        data = CreateAccountInput(data=request.data)
        data.is_valid(raise_exception=True)
        user = accounts.create_account(actor=request.user, **data.validated_data)
        return Response(AccountOutput(user).data, status=201)


class AccountSearchView(AccountControlView):
    """查询词不进入 URL。完整匹配的唯一登录名优先，方便开户后直接分配角色。"""

    @sensitive_variables()
    def post(self, request):
        current_superuser(request.user)
        data = AccountSearchInput(data=request.data)
        data.is_valid(raise_exception=True)
        query = data.validated_data["query"]
        rows = User.objects.filter(Q(username__icontains=query) | Q(display_name__icontains=query)).order_by(
            Case(When(username=query, then=Value(0)), default=Value(1)), "pk")
        pagination = AccountPagination()
        page = pagination.paginate_queryset(rows, request)
        return pagination.get_paginated_response(AccountOutput(page, many=True).data)


class AccountView(AccountControlView):
    """只支持身份元信息修改，不提供物理删除或角色写入。"""

    audit_action = "account.update"
    def patch(self, request, account_id):
        data = UpdateAccountInput(data=request.data)
        data.is_valid(raise_exception=True)
        user = accounts.update_account(actor=request.user, target_id=account_id, changes=dict(data.validated_data))
        return Response(AccountOutput(user).data)


class ResetPasswordView(AccountControlView):
    """超级身份重置目标凭证，强制改密及撤销旧会话由服务保证。"""

    audit_action = "account.reset_password"
    @sensitive_variables()
    def post(self, request, account_id):
        data = PasswordInput(data=request.data)
        data.is_valid(raise_exception=True)
        user = accounts.reset_password(actor=request.user, target_id=account_id, **data.validated_data)
        return Response(AccountOutput(user).data)


class SuperuserView(AccountControlView):
    """显式受保护身份授予或回收，不能借普通元信息入口修改。"""

    audit_action = "account.superuser"
    def post(self, request, account_id):
        data = SuperuserInput(data=request.data)
        data.is_valid(raise_exception=True)
        user = accounts.set_superuser(actor=request.user, target_id=account_id, **data.validated_data)
        return Response(AccountOutput(user).data)
