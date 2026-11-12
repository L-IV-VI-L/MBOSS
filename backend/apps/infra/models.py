"""平台审计与通用字典；字典只存稳定选项，不承载业务公式或秘密配置。"""

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models

from .model_base import TimestampedModel


dictionary_code = RegexValidator(r"\A[a-z][a-z0-9_]*\Z", "编码须为小写字母开头的字母、数字或下划线。")


class Dictionary(TimestampedModel):
    """字典类型编码创建后保持稳定，停用不删除已有选项及历史引用。"""

    code = models.CharField(max_length=48, unique=True, validators=[dictionary_code])
    name = models.CharField(max_length=64)
    description = models.CharField(max_length=255, blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("id",)


class DictionaryItem(TimestampedModel):
    """类型内唯一的稳定选项；类型受 PROTECT 保护，不提供物理删除服务。"""

    dictionary = models.ForeignKey(Dictionary, on_delete=models.PROTECT, related_name="items")
    code = models.CharField(max_length=48, validators=[dictionary_code])
    name = models.CharField(max_length=64)
    description = models.CharField(max_length=255, blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("id",)
        constraints = [models.UniqueConstraint(fields=("dictionary", "code"), name="infra_dictionary_item_code")]


class AuditLog(models.Model):
    """只追加安全事件；对外查询不能直接序列化原始 detail。"""
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    actor_label = models.CharField(max_length=64, blank=True)
    action = models.CharField(max_length=64, db_index=True)
    resource_code = models.CharField(max_length=96, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    request_id = models.CharField(max_length=64, blank=True, db_index=True)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [models.Index(fields=["resource_code", "target_id"], name="infra_audit_target")]


class PrivateFile(models.Model):
    """平台私有文件；归属与存储键仅由服务设置，撤销和到期不物理删除。"""

    owner_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    department = models.ForeignKey("org.Department", null=True, blank=True, on_delete=models.PROTECT)
    filename = models.CharField(max_length=128)
    size_bytes = models.PositiveIntegerField()
    media_type = models.CharField(max_length=96)
    storage_key = models.CharField(max_length=64, unique=True)
    sha256 = models.CharField(max_length=64)
    security_level = models.CharField(max_length=16, default="protected", editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("id",)
