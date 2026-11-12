"""字典与审计查询白名单；不接受编码改名、所属类型迁移或任意 JSON。"""

from rest_framework import serializers
from apps.core.api.serializers import StrictSerializer


class DictionaryUpdate(StrictSerializer):
    """元信息可部分提交，未知字段整体拒绝。"""
    name = serializers.CharField(max_length=64, required=False)
    description = serializers.CharField(max_length=255, allow_blank=True, required=False)
    sort_order = serializers.IntegerField(min_value=0, max_value=2147483647, required=False)
    is_active = serializers.BooleanField(required=False)


class DictionaryCreate(DictionaryUpdate):
    """编码仅在创建时输入，使用稳定的小写标识。"""
    code = serializers.RegexField(r"\A[a-z][a-z0-9_]*\Z", max_length=48)
    name = serializers.CharField(max_length=64)


class AuditQuery(StrictSerializer):
    """精确筛选和含时区时间；没有不受控文本检索。"""
    action = serializers.CharField(max_length=64, required=False)
    resource_code = serializers.CharField(max_length=96, required=False)
    start = serializers.DateTimeField(required=False)
    end = serializers.DateTimeField(required=False)

    def validate(self, attrs):
        if attrs.get("start") and attrs.get("end") and attrs["start"] > attrs["end"]:
            raise serializers.ValidationError("起止时间顺序不合法。")
        return attrs
