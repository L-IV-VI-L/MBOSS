"""部门输入及输出白名单，树约束由组织事务服务校验。"""

from rest_framework import serializers

from apps.core.api.serializers import StrictSerializer
from apps.org.models import Department


class DepartmentInput(StrictSerializer):
    """创建必须提供编码和名称，修改通过 partial 仅接受显式提交项。"""
    code = serializers.SlugField(max_length=64)
    name = serializers.CharField(max_length=64)
    parent_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    is_active = serializers.BooleanField(required=False)
    sort_order = serializers.IntegerField(min_value=0, max_value=2147483647, required=False)


class DepartmentOutput(serializers.ModelSerializer):
    """返回平面最小部门信息，不自动展开上下级或成员。"""
    class Meta:
        model = Department
        fields = ("id", "code", "name", "parent_id", "is_active", "sort_order")
