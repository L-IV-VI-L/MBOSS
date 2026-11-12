"""部门视图只校验协议并调用服务，不能在接口直接改树。"""

from rest_framework.response import Response

from apps.infra.api.pagination import paginated_response
from apps.org.api.serializers import DepartmentInput, DepartmentOutput
from apps.org.services import departments
from apps.rbac.api.base import ControlAPIView


class DepartmentsView(ControlAPIView):
    """超级控制面分页读取或创建部门，普通委派不包含组织管理。"""
    paginated = True

    def get(self, request):
        return paginated_response(departments.list_departments(actor=request.user), request, DepartmentOutput)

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
