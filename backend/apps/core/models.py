"""账号身份及持久登录限流状态；授权角色由 RBAC 模块维护。"""

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.core.exceptions import ValidationError
from django.db import models
from apps.infra.model_base import TimestampedModel
from kit.mobile import is_mainland_mobile


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, username, password, **extra_fields):
        """统一创建入口，规范化登录名并在入库前校验账号字段。"""
        if not username or not username.strip():
            raise ValueError("登录名不能为空。")
        user = self.model(username=self.model.normalize_username(username.strip()), **extra_fields)
        # 使用框架哈希密码；未提供密码时由框架标记为不可用密码。
        user.set_password(password)
        # save() 不自动调用模型校验，因此在此显式执行。
        user.full_clean()
        user.save(using=self._db)
        return user

    def create_user(self, username, password=None, **extra_fields):
        if extra_fields.get("is_superuser"):
            raise ValueError("超级管理员必须通过 create_superuser 创建。")
        extra_fields["is_superuser"] = False
        return self._create_user(username, password, **extra_fields)

    def create_superuser(self, username, password=None, **extra_fields):
        if not password:
            raise ValueError("超级管理员必须设置密码。")
        if extra_fields.get("is_superuser") is False or extra_fields.get("is_active") is False:
            raise ValueError("超级管理员必须为有效超级账号。")
        extra_fields.update(is_superuser=True, is_active=True)
        return self._create_user(username, password, **extra_fields)


class User(AbstractBaseUser, TimestampedModel):
    """登录身份与员工分离，auth_version 用于服务端撤销旧凭证。"""
    class LoginKind(models.TextChoices):
        NAMED = "NAMED", "用户名"
        MOBILE = "MOBILE", "员工手机号"

    username = models.CharField(max_length=64, unique=True)
    login_kind = models.CharField(max_length=8, choices=LoginKind.choices, default=LoginKind.NAMED)
    display_name = models.CharField(max_length=64, blank=True)
    department = models.ForeignKey("org.Department", null=True, blank=True, on_delete=models.PROTECT, related_name="accounts")
    is_active = models.BooleanField(default=True)
    is_superuser = models.BooleanField(default=False)
    must_change_password = models.BooleanField(default=True)
    auth_version = models.PositiveBigIntegerField(default=1)
    roles = models.ManyToManyField("rbac.Role", through="rbac.UserRole", related_name="users", blank=True)

    objects = UserManager()
    USERNAME_FIELD = "username"
    REQUIRED_FIELDS = []

    def clean(self):
        """换号与开户使用同一手机号格式。历史用户名保持原校验口径。"""
        super().clean()
        if self.login_kind == self.LoginKind.MOBILE and not is_mainland_mobile(self.username):
            raise ValidationError({"username": "请输入 11 位中国大陆手机号。"})

    @property
    def audit_label(self):
        """员工未填显示名时使用账号编号，避免把登录手机号写入审计快照。"""
        if self.display_name:
            return self.display_name
        return f"账号 #{self.pk}" if self.login_kind == self.LoginKind.MOBILE else self.username

    @property
    def is_staff(self):
        # 平台管理身份来自显式角色，不等同于 Django Admin 身份。
        return self.is_active and self.is_superuser

    def has_perm(self, perm, obj=None):
        # 业务授权统一走 PolicyContext，框架方法保持拒绝，防止隐式绕过四层检查。
        return False

    def has_module_perms(self, app_label):
        return False

    def __str__(self):
        return self.username


class LoginBucket(TimestampedModel):
    """跨进程共享的登录限流桶，只保存 HMAC 标识，不存密码或原始输入。"""

    key = models.CharField(max_length=64, unique=True)
    attempts = models.PositiveIntegerField(default=0)
    window_start = models.DateTimeField()
