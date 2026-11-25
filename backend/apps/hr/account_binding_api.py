"""为花名册的账号绑定表单读取原关联及可用账号。提交继续使用原行命令。"""
from django.core.exceptions import ValidationError
from django.db.models import Q

from apps.core.models import User
from apps.core.services.guards import current_superuser
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.services.policy import PolicyDenied
from .models import Employee
from .workbench_actions import employee_available, roster_rows


class AccountSearchPagination(APIPagination):
    page_size = 20
    allowed_query_params = (*APIPagination.allowed_query_params, "q")


class AccountBindingOptions(ResourceAPIView):
    """仅在可办理当前任用的行上，按登录名或显示名称分页查找未绑定账号。"""
    resource_code = "hr.employee"

    def get(self, request, pk):
        current_superuser(request.user)
        validate_query(request, AccountSearchPagination.allowed_query_params)
        rows = roster_rows("current") | roster_rows("left")
        row = related(self.policy, self.resource_code, rows, pk=pk)
        current_id = row.employment.employee.account_id
        if (not employee_available(self.policy, self.resource_code, row, self.action)
                or self.policy.read_fields(self.resource_code, "view", row)["account_id"] != "PLAIN"):
            raise PolicyDenied()
        fields = ["account_id"] if self.action == "bind_account" else []
        if current_id or self.action == "unbind_account":
            fields.append("expected_account_id")
        self.policy.require_write_fields(self.resource_code, self.action, row, fields)
        query = request.query_params.get("q", "").strip()
        if len(query) > 64 or (query and self.action != "bind_account"):
            raise ValidationError("请用不超过 64 个字的登录名或显示名称查找可绑定账号。")
        users = User.objects.none()
        if query:
            occupied = Employee.objects.filter(account_id__isnull=False).values("account_id")
            users = User.objects.filter(is_active=True).exclude(pk__in=occupied).filter(
                Q(username__icontains=query) | Q(display_name__icontains=query)).order_by("username", "pk")
        pagination = AccountSearchPagination()
        page = pagination.paginate_queryset(users.values("id", "username", "display_name"), request)
        response = pagination.get_paginated_response(page)
        response.data["current"] = (User.objects.filter(pk=current_id).values(
            "id", "username", "display_name", "is_active").first() if current_id else None)
        record_read(actor=request.user, resource=self.resource_code, action="view", target=row.pk)
        response["Cache-Control"] = "private, no-store"
        return response
