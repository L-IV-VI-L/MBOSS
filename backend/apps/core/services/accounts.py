"""受保护账号写服务；只接受可信认证身份，统一锁内重查并同事务审计。"""

from contextlib import contextmanager

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.views.decorators.debug import sensitive_variables

from apps.core.models import User
from apps.core.services.guards import current_superuser
from apps.infra.services.identity_audit import record_identity, record_identity_failure
from apps.org.models import Department
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import CatalogError
from apps.rbac.services.workbench import sync_user_membership


@sensitive_variables("password")
def validate_new_password(password, user):
    """验证开户、管理重置和初始化时的临时凭证强度。本人改密由会话服务校验。"""
    if not isinstance(password, str) or len(password) > 256:
        raise ValidationError({"password": ["密码类型或长度不合法。"]})
    try:
        validate_password(password, user=user)
    except ValidationError as error:
        raise ValidationError({"password": error.messages}) from error


def _target(target_id):
    """控制面只接受内部正整数账号键，不把未知目标转换为其他账号。"""
    if type(target_id) is not int or target_id <= 0:
        raise ValidationError("账号标识不合法。")
    user = User.objects.filter(pk=target_id).first()
    if user is None:
        raise ValidationError("账号不存在。")
    return user


def _department(department_id):
    """任职资料不在此修改；权限部门可空，非空时必须存在且有效。"""
    if department_id is None:
        return None
    if type(department_id) is not int or department_id <= 0:
        raise ValidationError({"department_id": ["部门标识不合法。"]})
    department = Department.objects.filter(pk=department_id, is_active=True).first()
    if department is None:
        raise ValidationError({"department_id": ["部门不存在或已停用。"]})
    return department


def _protect_last_superuser(user, *, active, superuser):
    """控制锁内判断，不能停用或降级最后一个可登录的有效超级账号。"""
    if user.is_active and user.is_superuser and user.has_usable_password() and not (active and superuser):
        others = User.objects.filter(is_active=True, is_superuser=True).exclude(pk=user.pk)
        if not any(other.has_usable_password() for other in others):
            raise ValidationError("必须保留至少一个可登录的有效超级管理员。")


@contextmanager
def _account_change(action, actor):
    """独立事务先取平台锁再核验请求版本；返回当前超级账号，失败独立留痕。"""
    current = None
    try:
        with transaction.atomic(durable=True), control_transaction():
            actor_id = actor.pk if isinstance(actor, User) and type(actor.pk) is int else None
            current = User.objects.filter(pk=actor_id).first()
            current = current_superuser(actor)
            yield current
    except (PermissionDenied, ValidationError, DatabaseError, CatalogError) as error:
        reason = "database" if isinstance(error, DatabaseError) else "denied" if isinstance(error, PermissionDenied) else "invalid"
        record_identity_failure(action, actor=current, reason=reason)
        raise


@sensitive_variables("password")
def create_account(*, actor, username, password, display_name="", department_id=None, login_kind=User.LoginKind.NAMED):
    """创建普通账号并要求首次改密；不接受超级标记、角色或授权字段。

    返回 User；验证/授权/数据库失败整体回滚，不在响应返回密码。
    """
    with _account_change("account.create", actor) as current:
        if not isinstance(username, str) or not username.strip():
            raise ValidationError({"username": ["登录名不能为空。"]})
        user = User(username=User.normalize_username(username.strip()), display_name=display_name,
                    login_kind=login_kind, department=_department(department_id), must_change_password=True, is_superuser=False)
        validate_new_password(password, user)
        user.set_password(password)
        user.full_clean()
        user.save()
        record_identity("account.create", actor=current, target=user)
        return user


def update_account(*, actor, target_id, changes):
    """只修改允许的身份元信息；身份/启停变化递增版本，归属按后续请求实时解析。"""
    with _account_change("account.update", actor) as current:
        allowed = {"username", "display_name", "department_id", "is_active"}
        if not isinstance(changes, dict) or not changes or set(changes) - allowed:
            raise ValidationError("包含不允许修改的账号字段。")
        user = _target(target_id)
        active = changes.get("is_active", user.is_active)
        if type(active) is not bool:
            raise ValidationError({"is_active": ["状态必须为 bool。"]})
        _protect_last_superuser(user, active=active, superuser=user.is_superuser)
        old_username, old_active = user.username, user.is_active
        if "username" in changes:
            if not isinstance(changes["username"], str) or not changes["username"].strip():
                raise ValidationError({"username": ["登录名不能为空。"]})
            user.username = User.normalize_username(changes["username"].strip())
        if "display_name" in changes:
            user.display_name = changes["display_name"]
        if "department_id" in changes:
            user.department = _department(changes["department_id"])
        user.is_active = active
        if old_username != user.username or old_active != user.is_active:
            user.auth_version += 1
        user.full_clean()
        user.save()
        sync_user_membership(user)
        record_identity("account.update", actor=current, target=user)
        return user


def set_superuser(*, actor, target_id, enabled):
    """显式超级身份控制入口；不能通过普通创建/元信息 API 携带该标记。"""
    with _account_change("account.superuser", actor) as current:
        if type(enabled) is not bool:
            raise ValidationError("超级身份状态必须为 bool。")
        user = _target(target_id)
        _protect_last_superuser(user, active=user.is_active, superuser=enabled)
        if enabled and (not user.is_active or not user.has_usable_password()):
            raise ValidationError("只能授予可登录的有效账号超级身份。")
        if user.is_superuser != enabled:
            user.is_superuser = enabled
            user.auth_version += 1
            user.full_clean()
            user.save()
        sync_user_membership(user)
        record_identity("account.superuser", actor=current, target=user)
        return user


@sensitive_variables("password")
def reset_password(*, actor, target_id, password):
    """超级账号重置任意账号凭证，强制下次改密并使全部旧会话失效。"""
    with _account_change("account.reset_password", actor) as current:
        user = _target(target_id)
        validate_new_password(password, user)
        user.set_password(password)
        user.must_change_password = True
        user.auth_version += 1
        user.full_clean()
        user.save()
        record_identity("account.reset_password", actor=current, target=user)
        return user


@sensitive_variables("password")
def initialize_admin(*, username, password, recover=False):
    """仅供可信维护进程首次初始化或显式恢复；不提供 HTTP 自助注册。

    首次仅在从未存在超级账号时创建；恢复只能重置已存在的超级账号。
    需先运行受控目录发布初始化锁。返回需首次改密的 User。
    """
    action = "account.recover" if recover else "account.bootstrap"
    try:
        with transaction.atomic(durable=True), control_transaction():
            if not isinstance(username, str) or not username.strip():
                raise ValidationError("登录名不能为空。")
            username = User.normalize_username(username.strip())
            if recover:
                user = User.objects.filter(username=username, is_superuser=True).first()
                if user is None:
                    raise ValidationError("恢复仅适用于已经存在的超级账号。")
                user.auth_version += 1
            else:
                if User.objects.filter(is_superuser=True).exists():
                    raise ValidationError("超级账号已存在，禁止重复初始化。")
                user = User(username=username, is_superuser=True)
            validate_new_password(password, user)
            user.set_password(password)
            user.is_active = True
            user.must_change_password = True
            user.full_clean()
            user.save()
            sync_user_membership(user)
            record_identity(action, target=user, maintenance=True)
            return user
    except (ValidationError, DatabaseError, CatalogError) as error:
        record_identity_failure(action, reason="database" if isinstance(error, DatabaseError) else "invalid")
        raise
