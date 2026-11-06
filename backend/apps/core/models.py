from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from apps.infra.model_base import TimestampedModel


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, username, password, **extra_fields):
        if not username or not username.strip():
            raise ValueError("登录名不能为空。")
        user = self.model(username=self.model.normalize_username(username.strip()), **extra_fields)
        user.set_password(password)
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
    username = models.CharField(max_length=64, unique=True)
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

    @property
    def is_staff(self):
        # 平台管理身份来自显式角色，不等同于 Django Admin 身份。
        return self.is_active and self.is_superuser

    def has_perm(self, perm, obj=None):
        # 策略引擎未实现，不能用框架权限方法绕过四层授权。
        return False

    def has_module_perms(self, app_label):
        return False

    def __str__(self):
        return self.username
