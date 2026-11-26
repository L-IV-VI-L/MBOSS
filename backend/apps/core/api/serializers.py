"""认证及账号 API 的输入白名单与最小响应字段。"""

from collections.abc import Mapping

from rest_framework import serializers

from apps.core.models import User


class StrictSerializer(serializers.Serializer):
    """拒绝多余字段，防止角色、超级标记和认证版本被静默忽略或误写。"""

    def to_internal_value(self, data):
        if not isinstance(data, Mapping) or set(data) - set(self.fields):
            raise serializers.ValidationError({"non_field_errors": ["请求包含未知字段或不是对象。"]})
        return super().to_internal_value(data)


class LoginInput(StrictSerializer):
    """限制凭证长度并保留密码空白，避免悄悄改变用户提供的密码。"""

    username = serializers.CharField(max_length=64)
    password = serializers.CharField(max_length=256, trim_whitespace=False, write_only=True)


class PasswordInput(StrictSerializer):
    """新密码只作为输入，不参与响应序列化。"""

    password = serializers.CharField(max_length=256, trim_whitespace=False, write_only=True)


class OwnPasswordInput(PasswordInput):
    """自行改密须同时验证当前凭证。"""

    old_password = serializers.CharField(max_length=256, trim_whitespace=False, write_only=True)


class CreateAccountInput(LoginInput):
    # 旧调用仍可按原协议使用用户名。手机号开户显式传入 MOBILE。
    login_kind = serializers.ChoiceField(choices=User.LoginKind.choices, required=False)
    display_name = serializers.CharField(max_length=64, required=False, allow_blank=True)
    department_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)


class AccountSearchInput(StrictSerializer):
    """查找词可能包含完整手机号，仅从受保护的请求体接收。"""
    query = serializers.CharField(max_length=64)


class UpdateAccountInput(StrictSerializer):
    username = serializers.CharField(max_length=64, required=False)
    display_name = serializers.CharField(max_length=64, required=False, allow_blank=True)
    department_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    is_active = serializers.BooleanField(required=False)


class SuperuserInput(StrictSerializer):
    enabled = serializers.BooleanField()


class IdentityOutput(serializers.ModelSerializer):
    """本人可读最小身份，不输出角色、薪酬、密码、会话或认证内部版本。"""

    class Meta:
        model = User
        fields = ("id", "username", "display_name", "must_change_password")


class AccountOutput(IdentityOutput):
    """受保护控制面使用的账号元信息，不包含员工业务资料。"""

    class Meta(IdentityOutput.Meta):
        fields = IdentityOutput.Meta.fields + ("is_active", "is_superuser", "department_id", "login_kind")
