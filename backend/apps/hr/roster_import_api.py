"""正式花名册的空模板、只读预检和全表或仅通过行导入接口。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change
from apps.org.models import Department
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from kit.workbook_import import WORKBOOK_JSON_BYTES
from .declaration import EMPLOYEE_REQUIRED
from .models import Position, RecordStatus
from .services.roster_import import (
    CURRENT_TEMPLATE_FILENAME, build_roster_import_template, commit_roster_import, preflight_roster_import,
)
from .services.roster_upload import build_upload_template
from .workbench_actions import roster_rows

RESOURCE = "hr.employee"


class ImportAccess:
    """导入只解析授权目录的编码，逐个目标验证导入权和必填字段写权。"""
    def __init__(self, policy):
        self.policy = policy
        policy.require_query_fields("hr.department", "view", ("code", "is_active"))
        policy.require_query_fields("hr.position", "view", ("code", "department_id", "is_active"))
        self.departments = policy.scope("hr.department", "view").filter(Department.objects.all())
        self.positions = policy.scope("hr.position", "view").filter(Position.objects.all())

    def require_upload_catalog(self):
        self.policy.require_query_fields("hr.department", "view", ("name",))
        self.policy.require_query_fields("hr.position", "view", ("name",))

    def visible_managers(self):
        # 已在职上级只能在经办人获准按姓名、工号查询的花名册内匹配。
        self.policy.require_query_fields(RESOURCE, "view", ("employee_id", "full_name", "employee_no"))
        return self.policy.scope(RESOURCE, "view").filter(roster_rows("current"))

    def require_target(self, department_id, profile):
        target = self.policy.require_create(RESOURCE, {"ownership": Ownership(department_id=department_id)}, action="import")
        self.policy.require_write_fields(RESOURCE, "import", target, (*EMPLOYEE_REQUIRED, *profile))
        return target

    def can_read_number(self, record):
        # 有导入权不代表能读工号。预排按本次服务端核定的目标，复用按原任职检查。
        try:
            return self.policy.read_fields(RESOURCE, "view", record).get("employee_no") == "PLAIN"
        except PolicyDenied:
            return False

    def require_prior(self, source, profile):
        job = source.employment
        rows = roster_rows("current") | roster_rows("left")
        if job.hired_on > timezone.localdate() or job.status_code == RecordStatus.VOID:
            rows = job.assignments.filter(valid_from=job.hired_on)
        prior = related(self.policy, RESOURCE, rows, employment_id=job.pk)
        fields = self.policy.read_fields(RESOURCE, "view", prior)
        # 他人台账的内容比对也须有相应读取权，原经办人可重送自己的同一份输入。
        checks = EMPLOYEE_REQUIRED if source.created_by_id == self.policy.current_user().pk else (*EMPLOYEE_REQUIRED, *profile)
        if any(fields[key] != "PLAIN" for key in checks):
            raise PolicyDenied("field")
        return prior


def can_import(policy):
    """菜单展示能力提示，写入时重新按本次工作簿内各部门判定。"""
    try:
        ImportAccess(policy)
        caps = policy.create_capabilities(RESOURCE, EMPLOYEE_REQUIRED, action="import")
        return set(EMPLOYEE_REQUIRED).issubset(caps["create_fields"])
    except PolicyDenied:
        return False


def roster_receipts(policy, imported_rows):
    """按本次任用找到花名册实际可查看的任职；工号单独按字段投影。"""
    try:
        scope = policy.scope(RESOURCE, "view")
    except PolicyDenied:
        return {}
    # 部分导入的回执保留错误行，只有本次新建和已核实的复用行可查询员工档案。
    jobs = [row["employment_id"] for row in imported_rows if row["status"] in ("READY", "REUSE")]
    roster = roster_rows("current") | roster_rows("left") | roster_rows("pending")
    receipts = {}
    for assignment in scope.filter(roster.filter(employment_id__in=jobs)):
        visible = policy.project(RESOURCE, "view", assignment, {
            "id": assignment.pk, "employee_no": assignment.employment.employee_no,
        })
        receipt = {}
        if type(visible.get("id")) is int:
            receipt["assignment_id"] = visible["id"]
        if "employee_no" in visible:
            receipt["employee_no"] = visible["employee_no"]
        receipts[assignment.employment_id] = receipt
    return receipts


class RosterImport(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post": "import"}
    commit = False

    def post(self, request):
        validate_query(request)
        if int(request.META.get("CONTENT_LENGTH") or 0) > WORKBOOK_JSON_BYTES:
            raise ValidationError("文件过大。")
        expected = {"source_record_key", "workbook_data"}
        optional = {"skip_manager_lines"}
        receipts = {}
        if self.commit:
            expected.add("preview_token")
            optional.add("allow_partial")
        if (not isinstance(request.data, dict) or set(request.data) - optional != expected
                or not isinstance(request.data.get("allow_partial", False), bool)):
            raise ValidationError("导入字段无效。")
        if self.commit:
            with transaction.atomic(durable=True), control_transaction():
                policy = for_user(request.user)
                policy.require_action(RESOURCE, "import")
                report = commit_roster_import(**request.data, access=ImportAccess(policy), actor_id=request.user.pk)
                if report["committed"]:
                    count = sum(row["status"] == "READY" for row in report["rows"])
                    record_change(actor=request.user, action="policy.write", resource="hr.employee.action.import", count=count)
                    receipts = roster_receipts(policy, report["rows"])
        else:
            report = preflight_roster_import(**request.data, access=ImportAccess(self.policy))
        # 回显本次上传的任职资料，供经办人逐行核对。历史档案及私密资料从授权花名册查看。
        echo = ("line", "full_name", "department_code", "position_code", "employment_type_code", "hired_on", "status",
                "messages", "input_employee_no", "department_name", "position_name", "manager_label",
                "auto_number", "suggested_employee_no", "can_skip_manager", "manager_skipped")
        report["rows"] = [{**{k: row[k] for k in echo if k in row}, **receipts.get(row.get("employment_id"), {})}
                          for row in report["rows"]]
        return Response(report, headers={"Cache-Control": "private, no-store"})


class RosterTemplate(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "import"}
    upload = False

    def get(self, request):
        validate_query(request)
        filename = "mboss-employee-roster.xlsx" if self.upload else CURRENT_TEMPLATE_FILENAME
        return HttpResponse(
            build_upload_template() if self.upload else build_roster_import_template(with_profile=True, with_grade=True, chinese=True),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "private, no-store"},
        )


urlpatterns = [
    path("employees/import/upload-template/", RosterTemplate.as_view(upload=True)),
    path("employees/import/template/", RosterTemplate.as_view()),
    path("employees/import/preflight/", RosterImport.as_view()),
    path("employees/import/commit/", RosterImport.as_view(commit=True)),
]
