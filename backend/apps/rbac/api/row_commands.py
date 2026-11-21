"""工作台行操作共用边界。声明决定可写字段，状态、业务规则和来源由各资源维护。"""

from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user


def command_projection(context, resource, row, commands, *, available=None):
    """返回给列表的动作只来自该记录、该动作自身的授权范围和字段。"""
    actions, fields = [], {}
    for action, (required, optional) in commands.items():
        try:
            offered = (*required, *optional)
            if offered:
                writable = context.object_write_fields(resource, action, row, offered)
            else:
                context.require_object(resource, action, row)
                writable = []
        except PolicyDenied:
            continue
        if set(required) - set(writable) or (offered and not writable):
            continue
        if available is None or available(action):
            actions.append(action)
            fields[action] = writable
    return {"actions": actions, "action_fields": fields}


class RowCommand(ResourceAPIView):
    """POST 路由固定命令。锁内重读有效业务记录，变更与成功审计原子提交。"""

    specs = {}
    # 需先锁定关联业务对象的服务自行在事务内重读并锁定目标，避免与其既有锁序相反。
    lock_row_first = True

    def allowed(self, context, row, action):
        return True

    def post(self, request, pk):
        validate_query(request)
        data = request.data
        required, optional = self.specs[self.action]
        if not isinstance(data, dict) or data.keys() - set((*required, *optional)) or set(required) - data.keys():
            raise ValidationError("请核对本次操作的字段。")
        with transaction.atomic(), control_transaction():
            context = for_user(request.user)
            query = context.scope(self.resource_code, "view").filter(self.get_queryset())
            if self.lock_row_first:
                query = query.select_for_update()
            row = query.filter(pk=pk).first()
            if row is None:
                raise PolicyDenied()
            context.require_object(self.resource_code, self.action, row)
            if data:
                context.require_write_fields(self.resource_code, self.action, row, data.keys())
            if not self.allowed(context, row, self.action):
                raise ValidationError("记录状态已变化。")
            # 删除前记录目标主键；若业务变更失败，审计随同事务回滚。
            record_change(actor=context.current_user(), resource=f"{self.resource_code}.action.{self.action}",
                          action="policy.write", target=row)
            self.apply(context, row, dict(data))
        return Response(status=204)
