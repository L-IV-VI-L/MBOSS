"""部门视图只校验协议并调用服务，不能在接口直接改树。"""

from rest_framework.response import Response

from apps.infra.api.pagination import paginated_response
from apps.org.api.serializers import DepartmentInput, DepartmentOutput
from apps.org.services import departments
from apps.rbac.api.base import ControlAPIView
from apps.rbac.services.policy import PolicyDenied, for_user


class DepartmentsView(ControlAPIView):
    """超级控制面分页读取或创建部门，普通委派不包含组织管理。"""
    paginated = True

    def get(self, request):
        response = paginated_response(departments.list_departments(actor=request.user), request, DepartmentOutput)
        # 控制面只提示已获授权的 HR 操作。请求仍由 HR 命令检查引用、锁定和审计。
        rows = response.data["results"]
        if rows:
            try:
                policy = for_user(request.user)
                visible = policy.departments_with_access("hr.department", "view", plain_fields=("name",))
                allowed = policy.departments_with_access("hr.department", "delete")
                ids = set(allowed.filter(pk__in=visible.values("pk")).filter(
                    pk__in=[row["id"] for row in rows]).values_list("pk", flat=True))
                for row in rows:
                    if row["id"] in ids:
                        row["can_delete"] = True
            except PolicyDenied:
                pass
        return response

    def post(self, request):
        data = DepartmentInput(data=request.data)
        data.is_valid(raise_exception=True)
        department = departments.save_department(actor=request.user, values=dict(data.validated_data))
        return Response(DepartmentOutput(department).data, status=201)


class DepartmentView(ControlAPIView):
    """详情和修改复用当前身份检查；禁止删除导致关联权限悬空。"""
    def get(self, request, department_id):
        return Response(DepartmentOutput(departments.get_department(actor=request.user, department_id=department_id)).data)

    def patch(self, request, department_id):
        data = DepartmentInput(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        departments.save_department(actor=request.user, department_id=department_id, values=dict(data.validated_data))
        return Response(status=204)
