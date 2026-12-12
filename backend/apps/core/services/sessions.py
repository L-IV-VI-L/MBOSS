"""数据库会话签发、撤销和自行改密；关键操作与审计共同提交。"""

from datetime import timedelta
from math import ceil

from django.conf import settings
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.base import UpdateError
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from apps.core.middleware import SESSION_DEADLINE, SESSION_VERSION
from apps.core.models import LoginBucket, User
from apps.core.services.guards import current_identity, current_superuser
from apps.infra.services.identity_audit import record_identity, record_identity_failure
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import CatalogError


class LoginRejected(Exception):
    """统一凭证错误；wait > 0 表示临时限流，不说明账号存在性。"""

    def __init__(self, wait=0):
        self.wait = wait
        super().__init__("认证操作暂时受限，请稍后重试。" if wait else "登录名或密码不正确。")


def current_capabilities(actor):
    """返回本人当前控制面入口能力，不返回角色或业务授权，不作为写入凭证。"""
    current = current_identity(actor)
    return {"platform_control": bool(current.is_superuser and not current.must_change_password)}


def _stamp_session(request, user):
    """只存认证版本和固定截止时间，不把角色或部门快照写进会话。"""
    deadline = timezone.now() + timedelta(seconds=settings.SESSION_COOKIE_AGE)
    request.session[SESSION_VERSION] = user.auth_version
    request.session[SESSION_DEADLINE] = int(deadline.timestamp())
    request.session.set_expiry(deadline)
    request.session.save()


def _discard_pending_session(request):
    """事务失败后清除待签发状态，阻止响应中间件重新保存未审计的新会话。"""
    request.session.clear()
    request.session._session_key = None
    request.session.modified = False
    request.user = AnonymousUser()


def _buckets(username, source):
    """在控制锁内读取两种 HMAC 桶；存在账号按内部 id 统一大小写变体。"""
    account = User.objects.filter(username=username).first()
    identity = f"id:{account.pk}" if account else f"name:{username.casefold()}"
    now, window = timezone.now(), timedelta(minutes=10)
    values = []
    for prefix, raw, limit in (("account", identity, 5), ("source", source, 50)):
        key = f"{prefix}:" + salted_hmac(f"mboss.login.{prefix}", raw).hexdigest()
        bucket, _ = LoginBucket.objects.get_or_create(key=key, defaults={"window_start": now})
        if now - bucket.window_start >= window:
            bucket.attempts, bucket.window_start = 0, now
            bucket.save()
        wait = max(1, ceil((bucket.window_start + window - now).total_seconds())) if bucket.attempts >= limit else 0
        values.append((bucket, wait))
    return values


@sensitive_variables("password")
def login_session(request, *, username, password):
    """返回已签发 User；无效凭证抛 LoginRejected，数据库/审计错误回滚。

    错误凭证计数在抛异常前提交，避免回滚导致限流失效。签发 Session 与
    成功审计同事务；任何签发异常清除内存中待保存的会话。
    """
    rejection, issued = None, False
    try:
        if not isinstance(username, str) or not username.strip() or len(username) > 64 or not isinstance(password, str) or len(password) > 256:
            raise ValidationError("登录参数不合法。")
        username = User.normalize_username(username.strip())
        with transaction.atomic(durable=True), control_transaction():
            buckets = _buckets(username, str(request.META.get("REMOTE_ADDR", "unknown")))
            wait = max(wait for _, wait in buckets)
            if wait:
                rejection = LoginRejected(wait)
            else:
                for bucket, _ in buckets:
                    bucket.attempts += 1
                    bucket.save()
                user = authenticate(request, username=username, password=password)
                if user is None:
                    rejection = LoginRejected()
                else:
                    # 先确保审计可写，再签发；两者都处于同一控制事务。
                    record_identity("auth.login", actor=user, target=user)
                    issued = True
                    login(request, user)
                    _stamp_session(request, user)
                    buckets[0][0].attempts = 0
                    buckets[0][0].save()
        if rejection:
            record_identity_failure("auth.login", reason="throttled" if rejection.wait else "credentials")
            raise rejection
        return user
    except (PermissionDenied, ValidationError, DatabaseError, CatalogError, UpdateError):
        if issued:
            _discard_pending_session(request)
        record_identity_failure("auth.login", reason="database")
        raise


def logout_session(request):
    """只撤销当前 Session；成功审计和服务端会话删除共同提交。"""
    current = None
    try:
        with transaction.atomic(durable=True), control_transaction():
            current = current_identity(request.user)
            record_identity("auth.logout", actor=current, target=current)
            logout(request)
    except (PermissionDenied, DatabaseError, CatalogError):
        record_identity_failure("auth.logout", actor=current, reason="denied")
        raise


@sensitive_variables("password")
def reauthenticate_admin(request, password):
    """验证本人的当前密码。失败计数必须在通知调用方之前提交。"""
    with transaction.atomic(durable=True), control_transaction():
        actor = current_superuser(request.user)
        buckets = _buckets(actor.username, str(request.META.get("REMOTE_ADDR", "unknown")))
        wait = max(delay for _, delay in buckets)
        if not wait:
            for bucket, _ in buckets:
                bucket.attempts += 1
                bucket.save()
            if isinstance(password, str) and 0 < len(password) <= 256 and actor.check_password(password):
                account_bucket = buckets[0][0]
                account_bucket.attempts = 0
                account_bucket.save()
                return
    record_identity_failure("auth.reauthenticate", actor=actor, reason="throttled" if wait else "credentials")
    raise LoginRejected(wait)


@sensitive_variables("old_password", "password")
def change_own_password(request, *, old_password, password):
    """验证当前凭证后改密；当前会话轮换，其他会话按版本及密码摘要失效。

    返回新 User；密码验证或审计失败不修改账号，不能用客户端账号 id 选目标。
    """
    current, issued, rejection = None, False, None
    try:
        with transaction.atomic(durable=True), control_transaction():
            current = current_identity(request.user)
            # 自行改密也验证旧凭证，复用限流防止绕过登录入口持续猜测密码。
            buckets = _buckets(current.username, str(request.META.get("REMOTE_ADDR", "unknown")))
            wait = max(wait for _, wait in buckets)
            if wait:
                rejection = LoginRejected(wait)
            else:
                for bucket, _ in buckets:
                    bucket.attempts += 1
                    bucket.save()
                if not isinstance(old_password, str) or len(old_password) > 256 or not current.check_password(old_password):
                    rejection = PermissionDenied("当前密码不正确。")
                else:
                    # 首次登录、重置后登录和本人主动改密共用此规则。管理员签发临时密码仍走账号服务。
                    if not isinstance(password, str) or not 8 <= len(password) <= 256:
                        raise ValidationError({"password": ["新密码长度应为 8 至 256 个字符。"]})
                    if current.check_password(password):
                        raise ValidationError({"password": ["新密码必须与当前密码不同。"]})
                    current.set_password(password)
                    current.must_change_password = False
                    current.auth_version += 1
                    current.full_clean()
                    current.save()
                    record_identity("auth.password_change", actor=current, target=current)
                    issued = True
                    update_session_auth_hash(request, current)
                    request.user = current
                    _stamp_session(request, current)
                    buckets[0][0].attempts = 0
                    buckets[0][0].save()
        if rejection:
            # 必须先提交失败计数，再拒绝，不能跟异常一起回滚限流桶。
            raise rejection
        return current
    except LoginRejected:
        record_identity_failure("auth.password_change", actor=current, reason="throttled")
        raise
    except (PermissionDenied, ValidationError, DatabaseError, CatalogError, UpdateError) as error:
        if issued:
            _discard_pending_session(request)
        record_identity_failure("auth.password_change", actor=current, reason="database" if isinstance(error, DatabaseError) else "denied")
        raise
