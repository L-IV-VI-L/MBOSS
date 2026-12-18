"""当前任职花名册和组织表单。所有入口使用正式 Session 和 RBAC 投影。"""

from datetime import date
from django.utils import timezone
from .services.identity_demographics import current_verified, read_demographics, verification_row

from django.core.exceptions import ValidationError
from django.db.models import F
from django.urls import path
from functools import lru_cache
from rest_framework.response import Response

from .commission_scheme_api import urlpatterns as scheme_urls
from .custom_commission_api import urlpatterns as custom_commission_urls
from .withdraw_hire_api import WithdrawHire
from .attendance_api import urlpatterns as attendance_urls
from .monthly_roi_api import urlpatterns as monthly_roi_urls
from .achievement_api import ProjectAchievements, ReportOptions
from .roi_plan_api import urlpatterns as roi_plan_urls
from .project_plan_api import urlpatterns as project_plan_urls

from apps.org.models import Department
from apps.org.services.departments import create_department
from apps.infra.api.pagination import APIPagination, report_snapshot
from apps.rbac.api.business import BusinessListView, check_target, positive_id, projected_list, related
from apps.rbac.api.row_commands import command_projection
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from apps.infra.api.pagination import validate_query
from .declaration import DEPARTMENT_WRITE, EMPLOYEE_REQUIRED, EMPLOYEE_WRITE, POSITION_REQUIRED, POSITION_WRITE
from .workbench_specs import ASSIGNMENT_PROFILE, CONTACT_PROFILE, EMPLOYEE_PROFILE, VERIFIED_PROFILE
from .services.roster_profile import save_roster_profile
from .services.employee_profiles import read_employee_contacts
from .workbench_actions import check_roster_manager, employee_number_available, optional_employee_number
from .models import EmployeeDemographicRevision, Position, RecordStatus
from apps.infra.services.authorization_audit import record_read
from .roster_filters import QUERY_KEYS, RosterCatalogOptions, RosterFilterOptions, RosterPositionNames, filter_roster, readable, roster_state_rows
from .roster_projects import RosterProjects, can_read_projects
from .roster_project_links import RosterProjectLinks, can_link_projects
from .roster_import_api import can_import, urlpatterns as roster_import_urls
from .wage_api import permitted as wage_permitted, urlpatterns as wage_urls
from .wage_settings_api import WagePositionNames, WageSettings
from .payroll_workbook_api import available_imports, urlpatterns as workbook_urls
from .social_bill_access import can_see_social
from .manual_adjustment_api import urlpatterns as manual_adjustment_urls
from .wage_entry_api import urlpatterns as wage_entry_urls
from .processing_api import urlpatterns as processing_urls
from .payroll_api import ConfirmedPayroll, PayrollDetail, PayrollIncomeCalendar, RosterIncomeCalendar, can_read_roster_income
from .account_binding_api import AccountBindingOptions
from .services.employment import AssignmentDetails, hire_employee
from .services.department_hierarchy import hierarchy_for_page
from .services.positions import create_position
from .workbench_actions import CatalogCommand, DepartmentCommand, EmployeeCommand, SupplementCommand, catalog_available, employee_available, roster_detail_rows, roster_rows
from .workbench_specs import POSITION_ACTIONS, DEPARTMENT_ACTIONS, EMPLOYEE_ACTIONS, EMPLOYEE_ACTIONS_WITHOUT_NUMBER, PAYROLL_ACTIONS


def active_assignments():
    return roster_rows("current")


class CatalogPagination(APIPagination):
    """下拉选项按相同范围和字段分页，省去逐行的台账操作。"""

    allowed_query_params = (*APIPagination.allowed_query_params, "choices")


class CatalogRows(BusinessListView):
    pagination_class = CatalogPagination

    @projected_list
    def get(self, request):
        if request.query_params.get("choices") not in (None, "1"):
            raise ValidationError("目录选项参数无效。")
        self.choices_only = "choices" in request.query_params
        response = super().get(request)
        self.prepare_capabilities(response.data["capabilities"])
        response["Cache-Control"] = "private, no-store"
        return response

    def prepare_capabilities(self, capabilities):
        """按目录业务规则补充同一快照内的创建能力。"""

    def present(self, row):
        values = super().present(row)
        if self.choices_only:
            return values
        specs = DEPARTMENT_ACTIONS if self.resource_code == "hr.department" else POSITION_ACTIONS
        commands = command_projection(self.policy, self.resource_code, row, specs,
                                      available=lambda action: catalog_available(self.policy, self.resource_code, row, action))
        if commands["actions"]:
            values.update(commands)
        return values


def department(context, value):
    return related(context, "hr.department", Department.objects.filter(is_active=True), pk=positive_id(value))


class DepartmentPagination(CatalogPagination):
    allowed_query_params = (*CatalogPagination.allowed_query_params, "hierarchy")


class Departments(CatalogRows):
    resource_code = "hr.department"
    pagination_class = DepartmentPagination
    writable_fields = DEPARTMENT_WRITE
    required_fields = ("name",)
    read_fields = {field: field for field in ("id", "code", "name", "parent_id", "is_active")}

    def queryset(self):
        return Department.objects.all()

    def prepare_capabilities(self, capabilities):
        mode = self.request.query_params.get("hierarchy")
        if mode is None:
            return
        if mode == "create":
            capabilities["can_create_root"] = self.can_create_root()
        if capabilities["can_create"] and "parent_id" not in capabilities["create_fields"]:
            # 无权选上级时，唯一可送出的表单是顶级部门。
            capabilities["can_create"] = self.can_create_root()

    def prepare_page(self, rows):
        if self.request.query_params.get("hierarchy") not in (None, "1", "create"):
            raise ValidationError("部门层级参数无效。")
        self.hierarchy = hierarchy_for_page(self.policy, rows) if "hierarchy" in self.request.query_params else {}
        if self.request.query_params.get("hierarchy") == "create":
            # 自动编码不要求经办人手写编码的权限；显式提交仍由 check_target 逐字段检查。
            targets = self.policy.departments_with_access(
                self.resource_code, "create", writable_fields=(*self.required_fields, "parent_id"),
            )
            self.create_parents = set(targets.filter(pk__in=[row.pk for row in rows]).values_list("pk", flat=True))

    def present(self, row):
        values = super().present(row)
        values.update(self.hierarchy.get(row.pk, {}))
        if self.request.query_params.get("hierarchy") == "create":
            values["can_create_child"] = row.pk in self.create_parents
        return values

    def can_create_root(self):
        # 新增时以所选上级为授权目标。顶级的目标为空，部门范围内的创建权不能推出顶级创建权。
        try:
            self.policy.require_write_fields(self.resource_code, "create", Ownership(), self.required_fields)
        except PolicyDenied:
            return False
        return True

    def create(self, context, data):
        parent = department(context, data["parent_id"]) if data.get("parent_id") is not None else None
        check_target(context, self.resource_code, parent.pk if parent else None, data)
        return create_department(name=data["name"], code=data.get("code", ""), parent_id=parent.pk if parent else None)


class Positions(CatalogRows):
    resource_code = "hr.position"
    writable_fields = POSITION_WRITE
    required_fields = POSITION_REQUIRED
    read_fields = {field: field for field in ("id", *POSITION_WRITE, "is_active")}

    def queryset(self):
        return Position.objects.all()

    def create(self, context, data):
        dept = department(context, data["department_id"])
        check_target(context, self.resource_code, dept.pk, data)
        return create_position(**data, actor_id=context.current_user().pk)


class RosterPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "employment_state", *QUERY_KEYS)


def roster_department_names(policy, rows):
    """只查本页任职关联且有权明读名称的部门，含已停用的历史部门。"""
    ids = {row.department_id for row in rows if row.department_id is not None}
    if not ids:
        return {}
    try:
        departments = policy.departments_with_access("hr.department", "view", plain_fields=("name",))
    except PolicyDenied:
        return {}
    return dict(departments.filter(pk__in=ids).values_list("pk", "name"))


def add_roster_department(values, row, names):
    """任职部门编号和目录名称都可见，才展示目录现名及本段任职留存的名称。"""
    department_id = values.get("department_id")
    if department_id in names:
        values["department_name"] = names[department_id]
        if row.department_name_snapshot:
            values["department_name_snapshot"] = row.department_name_snapshot


class Employees(BusinessListView):
    resource_code = "hr.employee"
    pagination_class = RosterPagination
    writable_fields = EMPLOYEE_WRITE
    required_fields = EMPLOYEE_REQUIRED
    read_fields = {
        "account_id": "employment.employee.account_id",
        "id": "pk", "employee_id": "employment.employee_id", "full_name": "employment.employee.full_name",
        "hired_on": "employment.hired_on", "employee_no": "employment.employee_no", "department_id": "department_id",
        "position_id": "position_id", "position_name": "position_name", "employment_type_code": "employment_type_code",
        "left_on": "employment.left_on", "position_grade_level": "position_grade_level",
    }

    @projected_list
    def get(self, request):
        response = super().get(request)
        response.data["capabilities"]["can_import"] = can_import(self.policy)
        response.data["capabilities"]["payroll_imports"] = available_imports(self.policy)
        response["Cache-Control"] = "private, no-store"
        return response

    def prepare_page(self, rows):
        self.department_names = roster_department_names(self.policy, rows)

    def queryset(self):
        validate_query(self.request, self.pagination_class.allowed_query_params)
        state = self.request.query_params.get("employment_state", "current")
        rows = filter_roster(roster_state_rows(self.policy, state), self.request.query_params, state, self.policy)
        if self.request.user.is_superuser and not self.request.user.must_change_password:
            rows = rows.annotate(binding_login=F("employment__employee__account__username"))
        return rows

    def present(self, row):
        values = super().present(row)
        add_roster_department(values, row, self.department_names)
        specs = (EMPLOYEE_ACTIONS if employee_number_available(self.policy, self.resource_code, row)
                 else EMPLOYEE_ACTIONS_WITHOUT_NUMBER)
        commands = command_projection(self.policy, self.resource_code, row, specs,
                                      available=lambda action: employee_available(self.policy, self.resource_code, row, action))
        # 已获准办理身份映射的管理员可直接核对登录名。未绑定行不显示解除按钮。
        if "unbind_account" in commands["actions"] and values.get("account_id") is None:
            commands["actions"].remove("unbind_account")
            commands["action_fields"].pop("unbind_account", None)
        if type(values.get("account_id")) is int and {"bind_account", "unbind_account"}.intersection(commands["actions"]):
            values["account_login"] = row.binding_login
        if commands["actions"]:
            values.update(commands)
        return values

    def create(self, context, data):
        dept = department(context, data["department_id"])
        check_target(context, self.resource_code, dept.pk, data)
        position = related(context, "hr.position", Position.objects.filter(is_active=True, department=dept),
                           pk=positive_id(data["position_id"]))
        try:
            hired = date.fromisoformat(data["hired_on"])
        except (TypeError, ValueError) as exc:
            raise ValidationError("用工日期无效。") from exc
        check_roster_manager(context, data)
        grade = {"position_grade_level": data["position_grade_level"]} if "position_grade_level" in data else {}
        job = hire_employee(full_name=data["full_name"], employee_no=optional_employee_number(data.get("employee_no")),
                             allow_provided_number=True, hired_on=hired, actor_id=context.current_user().pk,
                             assignment=AssignmentDetails(department_id=dept.pk, position_id=position.pk,
                                                          employment_type_code=data["employment_type_code"], **grade))
        profile = {key: data[key] for key in EMPLOYEE_PROFILE if key in data and key != "position_grade_level"}
        if profile:
            save_roster_profile(job.assignments.get(), profile, context.current_user().pk)
        return job


GRADE_HISTORY_FIELDS = ("id", "employee_id", "effective_on", "position_grade_level")


class AssignmentGradeHistory(ResourceAPIView):
    """从本次任用读取允许查看的已确认任职段，按当时岗级展示。"""
    resource_code = "hr.employee"
    action_map = {"get": "view"}

    def get(self, request, pk):
        policy = self.policy
        policy.require_query_fields(self.resource_code, "view", GRADE_HISTORY_FIELDS)
        current = related(policy, self.resource_code, roster_rows("current") | roster_rows("left"), pk=pk)
        segments = current.employment.assignments.filter(status_code=RecordStatus.CONFIRMED, valid_from__lte=current.valid_from)
        rows = policy.scope(self.resource_code, "view").filter(segments).order_by("-valid_from", "-pk")
        pagination = APIPagination()
        page = pagination.paginate_queryset(rows, request)
        result = [policy.project(self.resource_code, "view", row, {
            "effective_on": row.valid_from, "position_name": row.position_name,
            "position_grade_level": row.position_grade_level,
        }) for row in page]
        response = pagination.get_paginated_response(result)
        response["Cache-Control"] = "private, no-store"
        return response


class VerificationHistory(ResourceAPIView):
    """只有本次任用仍为最新、三项敏感字段均可读时，才返回核验版本与材料索引。"""
    resource_code = "hr.employee"
    action_map = {"get":"view"}

    @report_snapshot()
    def get(self, request, pk):
        row = related(self.policy, self.resource_code, roster_detail_rows(), pk=pk)
        fields = self.policy.read_fields(self.resource_code, "view", row)
        if row.employment.employee.latest_employment_id != row.employment_id or not all(fields.get(k) == "PLAIN" for k in VERIFIED_PROFILE):
            raise PolicyDenied("field")
        revisions = EmployeeDemographicRevision.objects.select_related("private").filter(
            private__employee_id=row.employment.employee_id).order_by("-revision_no")
        pager = APIPagination()
        result = pager.get_paginated_response([verification_row(item) for item in pager.paginate_queryset(revisions, request)])
        record_read(actor=request.user, resource=self.resource_code, action="demographics.verification_history", target=row.pk)
        result["Cache-Control"] = "private, no-store"
        return result


class EmployeeDetail(ResourceAPIView):
    """查看单份任职档案。联系方式按字段延迟解密，证件号码只写不读。"""
    resource_code = "hr.employee"
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request)
        row = related(self.policy, self.resource_code, roster_detail_rows(), pk=pk)
        job = row.employment
        values = {field: getattr(row, field) for field in ASSIGNMENT_PROFILE}
        values.update(full_name=job.employee.full_name, employee_no=job.employee_no, hired_on=job.hired_on,
                      department_id=row.department_id, position_name=row.position_name, employment_type_code=row.employment_type_code,
                      probation_months=job.probation_months, probation_ends_on=job.probation_ends_on,
                      regularized_on=job.regularized_on, left_on=job.left_on, leave_reason=job.leave_reason)
        loaders = {}
        # 旧任用不能用于读取员工在新部门维护的受限资料。
        if job.employee.latest_employment_id == job.pk:
            contacts = lru_cache(maxsize=1)(read_employee_contacts)
            for field in CONTACT_PROFILE:
                values[field] = True
                loaders[field] = lambda record, key=field: contacts(job.employee_id)[key]
            values["identity_type_code"] = True
            loaders["identity_type_code"] = lambda record: getattr(getattr(job.employee, "private_record", None), "identity_type_code", None)
            @lru_cache(maxsize=1)
            def verified():
                return current_verified(getattr(job.employee, "private_record", None))
            for key in ("verified_birth_on","verified_sex"):
                values[key] = True
                loaders[key] = lambda record, field=key: verified().get(field)
        # 返聘后查看旧工号须同时有权读取最新任用中的派生字段。
        latest = row
        if job.employee.latest_employment_id != job.pk:
            latest = self.policy.scope(self.resource_code, "view").filter(roster_rows("current") | roster_rows("left")).filter(
                employment_id=job.employee.latest_employment_id).first()
        if latest is not None:
            current_fields = self.policy.read_fields(self.resource_code, "view", latest)
            @lru_cache(maxsize=1)
            def demographics():
                return read_demographics(getattr(job.employee, "private_record", None), timezone.localdate()) or {}
            for key in ("age", "sex"):
                if latest is row or current_fields.get(key) == "PLAIN":
                    values[key] = True
                    loaders[key] = lambda record, field=key: demographics().get(field)
        result = self.policy.project(self.resource_code, "view", row, values, plain_loaders=loaders)
        if latest is row and all(current_fields.get(k) == "PLAIN" for k in VERIFIED_PROFILE):
            result["verification_history_for_assignment"] = row.pk
        if "department_id" in result:
            add_roster_department(result, row, roster_department_names(self.policy, [row]))
        if can_read_roster_income(self.policy, row):
            result["income_calendar"] = {"assignment_id":row.pk, "period_month":timezone.localdate().strftime("%Y-%m")}
        if can_read_projects(self.policy, row):
            # 已确认的项目安排可提前核对；关联办理仍由当前有效任用决定。
            result["projects_for_assignment"] = row.pk
            result["can_link_projects"] = can_link_projects(self.policy, row)
        if row.employment.hired_on > timezone.localdate():
            return Response(result, headers={"Cache-Control":"private, no-store"})
        if readable(self.policy, self.resource_code, *GRADE_HISTORY_FIELDS):
            result["grade_history_for_assignment"] = row.pk
        if can_see_social(self.policy, row):
            result["social_for_assignment"] = row.pk
        if wage_permitted(self.policy, row, "view"):
            result["wages_for_assignment"] = row.pk
        return Response(result, headers={"Cache-Control":"private, no-store"})


urlpatterns = [
    *attendance_urls, *roi_plan_urls, *monthly_roi_urls, *project_plan_urls,
    path("wage-settings/", WageSettings.as_view()),
    path("wage-settings/position-names/", WagePositionNames.as_view()),
    path("achievements/", ProjectAchievements.as_view()),
    path("achievements/options/<str:kind>/", ReportOptions.as_view()),
    path("departments/", Departments.as_view()), path("positions/", Positions.as_view()),
    path("employees/", Employees.as_view()), path("employees/filter-options/", RosterFilterOptions.as_view()),
    path("employees/filter-options/position-names/", RosterPositionNames.as_view()),
    path("employees/filter-options/<str:kind>/", RosterCatalogOptions.as_view()),
    path("employees/<int:pk>/", EmployeeDetail.as_view()),
    path("employees/<int:pk>/income-calendar/", RosterIncomeCalendar.as_view()),
    path("employees/<int:pk>/bind_account/options/", AccountBindingOptions.as_view(action_map={"get":"bind_account"})),
    path("employees/<int:pk>/unbind_account/options/", AccountBindingOptions.as_view(action_map={"get":"unbind_account"})),
    path("employees/<int:pk>/projects/", RosterProjects.as_view()),
    path("employees/<int:pk>/project-links/", RosterProjectLinks.as_view()),
    path("employees/<int:pk>/grade-history/", AssignmentGradeHistory.as_view()),
    path("employees/<int:pk>/verification-history/", VerificationHistory.as_view()),
    path("payroll/", ConfirmedPayroll.as_view()),
    path("payroll/<int:pk>/", PayrollDetail.as_view()),
    path("payroll/<int:pk>/income-calendar/", PayrollIncomeCalendar.as_view()),
]

for prefix, resource, handler, specs in (
    ("departments", "hr.department", DepartmentCommand, DEPARTMENT_ACTIONS),
    ("positions", "hr.position", CatalogCommand, POSITION_ACTIONS), ("employees", "hr.employee", EmployeeCommand, EMPLOYEE_ACTIONS),
    ("payroll", "hr.payroll", SupplementCommand, PAYROLL_ACTIONS),
):
    for command in specs:
        command_view = WithdrawHire if handler is EmployeeCommand and command == "withdraw_hire" else handler
        urlpatterns.append(path(f"{prefix}/<int:pk>/{command}/", command_view.as_view(
            resource_code=resource, action_map={"post": command})))

urlpatterns += processing_urls + manual_adjustment_urls + wage_entry_urls
urlpatterns += scheme_urls + custom_commission_urls
urlpatterns += roster_import_urls + workbook_urls
urlpatterns += wage_urls
