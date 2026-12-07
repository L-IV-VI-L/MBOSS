"""月度出勤的文件预览。响应只含本次上传的数据，不登记出勤或修改工资。"""
from django.core.exceptions import ValidationError
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.policy import PolicyDenied
from kit.workbook_import import WORKBOOK_JSON_BYTES
from .attendance_declaration import REQUIRED, RESOURCE
from .services.attendance_file_preview import preview_workbook


def can_preview_attendance_file(policy):
    """只向同一部门范围内能查看姓名工号并能办理出勤的账号开放。"""
    try:
        view = policy.departments_with_access(RESOURCE, "view", plain_fields=(
            "employee_name", "employee_no", "period_month", "required_units", "credited_units", "source_reference"))
        create = policy.departments_with_access(RESOURCE, "create", writable_fields=(
            "assignment_id", "period_month", *REQUIRED))
        return view.filter(pk__in=create).exists()
    except PolicyDenied:
        return False


class AttendanceFilePreview(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post": "create"}

    def post(self, request):
        validate_query(request)
        if not can_preview_attendance_file(self.policy):
            raise PolicyDenied("field")
        if int(request.META.get("CONTENT_LENGTH") or 0) > WORKBOOK_JSON_BYTES:
            return Response({"file_error": "请选择不超过 512 KiB 的 .xlsx 文件。"}, headers={"Cache-Control": "no-store"})
        data = request.data
        if (not isinstance(data, dict) or set(data) - {"workbook_data", "sheet"} or "workbook_data" not in data
                or ("sheet" in data and (not isinstance(data["sheet"], str) or not 0 < len(data["sheet"]) <= 31))):
            raise ValidationError("请提交工作簿及所选工作表。")
        try:
            result = preview_workbook(data["workbook_data"], data.get("sheet"))
        except ValidationError as error:
            # 解析器只返回来自本次文件的行列位置和格式提示，不查询员工资料。
            result = {"file_error": error.messages[0]}
        record_read(actor=request.user, resource=RESOURCE, action="preview_attendance_file")
        return Response(result, headers={"Cache-Control": "private, no-store"})
