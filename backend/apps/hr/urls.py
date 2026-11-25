"""当前任职花名册和组织表单。所有入口使用正式 Session 和 RBAC 投影。"""

from datetime import date

from django.core.exceptions import ValidationError
from django.urls import path

from .commission_scheme_api import urlpatterns as scheme_urls
from .attendance_api import urlpatterns as attendance_urls
from .monthly_roi_api import urlpatterns as monthly_roi_urls
from .roi_plan_api import urlpatterns as roi_plan_urls
from .project_plan_api import urlpatterns as project_plan_urls

from apps.org.models import Department
from apps.infra.api.pagination import APIPagination
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.api.row_commands import command_projection
from .declaration import DEPARTMENT_WRITE, EMPLOYEE_WRITE, POSITION_WRITE
from .models import Position
from .processing_api import urlpatterns as processing_urls
from .payroll_api import ConfirmedPayroll, PayrollDetail
from .services.employment import AssignmentDetails, hire_employee
from .services.positions import create_position
from .workbench_actions import CatalogCommand, DepartmentCommand, EmployeeCommand, SupplementCommand, catalog_available, employee_available, roster_rows
from .workbench_specs import CATALOG_ACTIONS, DEPARTMENT_ACTIONS, EMPLOYEE_ACTIONS, PAYROLL_ACTIONS


def active_assignments():
    return roster_rows("current")


class CatalogRows(BusinessListView):
    def present(self, row):
        values = super().present(row)
        specs = DEPARTMENT_ACTIONS if self.resource_code == "hr.department" else CATALOG_ACTIONS
        commands = command_projection(self.policy, self.resource_code, row, specs,
                                      available=lambda action: catalog_available(self.policy, self.resource_code, row, action))
        if commands["actions"]:
            values.update(commands)
        return values


def department(context, value):
    return related(context, "hr.department", Department.objects.filter(is_active=True), pk=positive_id(value))


class Departments(CatalogRows):
    resource_code = "hr.department"
    writable_fields = DEPARTMENT_WRITE
    required_fields = ("code", "name")
    read_fields = {field: field for field in ("id", "code", "name", "parent_id", "is_active")}

    def queryset(self):
        return Department.objects.all()

    def create(self, context, data):
        parent = department(context, data["parent_id"]) if data.get("parent_id") is not None else None
        check_target(context, self.resource_code, parent.pk if parent else None, data)
        if any(not isinstance(data[key], str) for key in ("code", "name")):
            raise ValidationError("部门编码与名称须为文本。")
        row = Department(code=data["code"].strip(), name=data["name"].strip(), parent=parent)
        row.full_clean()
        row.save()
        return row


class Positions(CatalogRows):
    resource_code = "hr.position"
    writable_fields = required_fields = POSITION_WRITE
    read_fields = {field: field for field in ("id", "department_id", "code", "name", "is_active")}

    def queryset(self):
        return Position.objects.all()

    def create(self, context, data):
        dept = department(context, data["department_id"])
        check_target(context, self.resource_code, dept.pk, data)
        return create_position(**data, actor_id=context.current_user().pk)


class RosterPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "employment_state")


class Employees(BusinessListView):
    resource_code = "hr.employee"
    pagination_class = RosterPagination
    writable_fields = EMPLOYEE_WRITE
    required_fields = tuple(field for field in EMPLOYEE_WRITE if field != "employee_no")
    read_fields = {
        "account_id": "employment.employee.account_id",
        "id": "pk", "employee_id": "employment.employee_id", "full_name": "employment.employee.full_name",
        "hired_on": "employment.hired_on", "employee_no": "employment.employee_no", "department_id": "department_id",
        "position_id": "position_id", "position_name": "position_name", "employment_type_code": "employment_type_code",
        "left_on": "employment.left_on",
    }

    def queryset(self):
        state = self.request.query_params.get("employment_state", "current")
        if state != "current":
            self.policy.require_query_fields(self.resource_code, "view", ("left_on",))
        return roster_rows(state)

    def present(self, row):
        values = super().present(row)
        commands = command_projection(self.policy, self.resource_code, row, EMPLOYEE_ACTIONS,
                                      available=lambda action: employee_available(self.policy, self.resource_code, row, action))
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
        return hire_employee(full_name=data["full_name"], employee_no=data.get("employee_no"),
                             hired_on=hired, actor_id=context.current_user().pk,
                             assignment=AssignmentDetails(department_id=dept.pk, position_id=position.pk,
                                                          employment_type_code=data["employment_type_code"]))


urlpatterns = [
    *attendance_urls, *roi_plan_urls, *monthly_roi_urls, *project_plan_urls,
    path("departments/", Departments.as_view()), path("positions/", Positions.as_view()),
    path("employees/", Employees.as_view()), path("payroll/", ConfirmedPayroll.as_view()),
    path("payroll/<int:pk>/", PayrollDetail.as_view()),
]

for prefix, resource, handler, specs in (
    ("departments", "hr.department", DepartmentCommand, DEPARTMENT_ACTIONS),
    ("positions", "hr.position", CatalogCommand, CATALOG_ACTIONS), ("employees", "hr.employee", EmployeeCommand, EMPLOYEE_ACTIONS),
    ("payroll", "hr.payroll", SupplementCommand, PAYROLL_ACTIONS),
):
    for command in specs:
        urlpatterns.append(path(f"{prefix}/<int:pk>/{command}/", handler.as_view(
            resource_code=resource, action_map={"post": command})))

urlpatterns += processing_urls
urlpatterns += scheme_urls
