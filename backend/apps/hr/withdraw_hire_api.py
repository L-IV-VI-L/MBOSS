"""受保护的首次入职撤销。保留原任用、工号、来源及审计。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import Throttled
from rest_framework.response import Response

from apps.core.services.guards import current_superuser
from apps.core.services.sessions import LoginRejected, reauthenticate_admin
from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_denial
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import for_user
from .services.withdraw_hire import UsedHire, withdraw_unused
from .workbench_actions import employee_available, roster_rows


class WithdrawHire(ResourceAPIView):
    """核对管理员本人、行及字段权限，业务撤销与成功审计共同提交。"""
    resource_code = "hr.employee"
    action_map = {"post": "withdraw_hire"}

    @sensitive_variables()
    def post(self, request, pk):
        validate_query(request)
        if not isinstance(request.data, dict) or set(request.data) != {"password", "change_reason"}:
            raise ValidationError("请填写管理员当前密码和撤销原因。")
        reason = request.data["change_reason"]
        if not isinstance(reason, str) or not 0 < len(reason.strip()) <= 4000:
            raise ValidationError("请填写撤销原因。")
        try:
            reauthenticate_admin(request, request.data["password"])
        except LoginRejected as error:
            if error.wait:
                raise Throttled(wait=error.wait) from error
            raise ValidationError("当前密码校验失败。") from error
        try:
            with transaction.atomic(), control_transaction():
                actor = current_superuser(request.user)
                policy = for_user(actor)
                row = related(policy, self.resource_code, roster_rows("current") | roster_rows("pending"), pk=pk)
                policy.require_object(self.resource_code, self.action, row)
                policy.require_write_fields(self.resource_code, self.action, row, ("change_reason",))
                # 员工标识、工号及姓名的行级明文权限由 employee_available 核对。
                if not employee_available(policy, self.resource_code, row, self.action):
                    raise UsedHire()
                withdraw_unused(row, actor, reason.strip())
        except UsedHire:
            record_denial(actor=actor)
            return Response(status=409)
        return Response(status=204)
