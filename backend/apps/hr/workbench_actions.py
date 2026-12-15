"""正式人事台账动作，复用用工区间、岗位主档及工资版本服务。"""
from datetime import date

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import F, Q
from django.utils import timezone

from apps.org.models import Department
from apps.rbac.api.business import positive_id, related
from apps.rbac.api.row_commands import RowCommand
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .account_binding import bind_employee_account
from .models import Assignment, CommissionScheme, Position, RecordStatus
from .payroll_models import PayrollRecord
from .services.employee_numbers import change_employee_number
from .services.roster_profile import save_roster_profile
from .services.employment import active_assignments_on
from .services.positions import validate_grade_level
from .services.employment import AssignmentDetails, leave_employment, regularize_employment, rehire_employee, transfer_assignment
from .services.payroll import FeedbackSource, record_payroll_adjustment
from .services.payroll_versions import effective_payroll_records
from .workbench_specs import POSITION_ACTIONS, DEPARTMENT_ACTIONS, EMPLOYEE_ACTIONS, PAYROLL_ACTIONS


def business_date(value):
    """表单使用 YYYY-MM-DD；拒绝时间串或隐式月份补全。"""
    try:
        result = date.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise ValidationError("请选择有效的业务日期。") from exc
    if result.isoformat() != value:
        raise ValidationError("请选择有效的业务日期。")
    return result


def referenced(row):
    """包括隐式反向关系，避免外键 SET_NULL 或 CASCADE 破坏主档历史。"""
    if isinstance(row, Position):
        # 旧方案与新方案均在规则 JSON 中保存岗位主键，数据库没有反向外键。
        if row.last_employee_sequence or CommissionScheme.objects.filter(
            rule__kind="POSITION", rule__position_id=row.pk,
        ).exists():
            return True
    return any(
        rel.related_model._base_manager.filter(**{rel.field.attname: row.pk}).exists()
        for rel in row._meta.get_fields(include_hidden=True)
        if rel.auto_created and not rel.concrete and (rel.one_to_many or rel.one_to_one)
    )


def catalog_available(context, resource, row, action):
    # 部门树和启停会改变其他账号的数据范围，继续遵守组织控制面的超管限制。
    if isinstance(row, Department) and action != "edit" and not context.current_user().is_superuser:
        return False
    if action in {"enable", "disable"}:
        states = context.read_fields(resource, "view", row)
        return states.get("is_active") == "PLAIN" and row.is_active == (action == "disable")
    return True


class CatalogCommand(RowCommand):
    specs = POSITION_ACTIONS
    model = Position

    def get_queryset(self):
        return self.model.objects.all()

    def allowed(self, context, row, action):
        return catalog_available(context, self.resource_code, row, action)

    def apply(self, context, row, data):
        if self.action == "delete":
            if referenced(row):
                raise ValidationError("主档已有引用，请使用停用。")
            try:
                row.delete()
            except IntegrityError as error:
                raise ValidationError("主档已被引用。") from error
            return row
        if self.action == "edit":
            if not data:
                raise ValidationError("请填写要修改的主档资料。")
            if "name" in data:
                if not isinstance(data["name"], str) or not data["name"].strip():
                    raise ValidationError("请填写名称。")
                row.name = data["name"].strip()
            if "default_grade_level" in data:
                row.default_grade_level = validate_grade_level(data["default_grade_level"], "default_grade_level")
        elif self.action == "reparent":
            context.require_write_fields(self.resource_code, self.action, row, ("parent_id",))
            parent_id = data.get("parent_id")
            row.parent = related(context, self.resource_code, Department.objects.filter(is_active=True),
                                 pk=positive_id(parent_id)) if parent_id is not None else None
        else:
            row.is_active = self.action == "enable"
        if isinstance(row, Position):
            row.updated_by_id = context.current_user().pk
        row.full_clean()
        row.save()
        return row


class DepartmentCommand(CatalogCommand):
    specs = DEPARTMENT_ACTIONS
    model = Department


def roster_rows(state):
    """每次任用按当日有效任职或其实际离职日的最后一段归属授权。"""
    day = timezone.localdate()
    if state == "current":
        return active_assignments_on(day).select_related("employment__employee")
    rows = Assignment.objects.select_related("employment__employee").filter(
        status_code=RecordStatus.CONFIRMED, employment__status_code=RecordStatus.CONFIRMED,
    )
    if state == "pending":
        return rows.filter(employment__hired_on__gt=day, valid_from=F("employment__hired_on"))
    if state == "left":
        return rows.filter(employment__left_on__lt=day, valid_from__lte=F("employment__left_on")).filter(
            Q(valid_to__isnull=True) | Q(valid_to__gt=F("employment__left_on")))
    raise ValidationError("请选择在职、待入职或已离职。")


def roster_detail_rows():
    """档案及关联项目用同一任职行识别在职、离职或待入职的任用。"""
    return roster_rows("current") | roster_rows("left") | roster_rows("pending")


def employee_labels(policy, ids, *, with_number=False):
    """姓名按可见任用投影；只有当前任用的明文工号可作为办理时的核对依据。"""
    labels = {}
    try:
        scoped = policy.scope("hr.employee", "view")
    except PolicyDenied:
        return labels
    for state in ("left", "current"):
        rows = scoped.filter(roster_rows(state).filter(employment__employee_id__in=ids))
        for job in rows:
            employee = job.employment.employee
            values = {"employee_id": employee.pk, "full_name": employee.full_name}
            if with_number and state == "current" and policy.read_fields("hr.employee", "view", job).get("employee_no") == "PLAIN":
                values["employee_no"] = job.employment.employee_no
            item = policy.project("hr.employee", "view", job, values)
            if item.get("employee_id") != employee.pk:
                continue
            label = labels.setdefault(employee.pk, {})
            if item.get("full_name"):
                label["name"] = item["full_name"]
            if item.get("employee_no"):
                label["employee_no"] = item["employee_no"]
    return labels


def employee_names(policy, ids):
    """项目人员及管理关系沿用获准的姓名。"""
    return {pk: label["name"] for pk, label in employee_labels(policy, ids).items() if "name" in label}


def payroll_roster_assignment(policy, payroll):
    """读取工资来源前，复核计薪任职与当前或离职任职的员工标识权限。"""
    if policy.read_fields("hr.employee", "view", payroll.assignment)["employee_id"] != "PLAIN":
        raise PolicyDenied("field")
    rows = (roster_rows("current") | roster_rows("left")).filter(employment_id=payroll.employment_id)
    current = policy.scope("hr.employee", "view").filter(rows).first()
    if current is None or policy.read_fields("hr.employee", "view", current)["employee_id"] != "PLAIN":
        raise PolicyDenied("field")
    return current


def check_roster_manager(context, data):
    """直属上级来自当前账号可查看员工编号的在职花名册。"""
    if data.get("manager_employee_id") is not None:
        manager = related(context, "hr.employee", roster_rows("current"),
                          employment__employee_id=positive_id(data["manager_employee_id"]))
        if context.read_fields("hr.employee", "view", manager).get("employee_id") != "PLAIN":
            raise PolicyDenied("field")


def optional_employee_number(value):
    """留空时入职自动取号，编辑及转正保留原号。其余输入交由业务服务校验。"""
    return None if isinstance(value, str) and not value.strip() else value


def employee_number_available(context, resource, row):
    """离职档案仍可补录个人资料，改工号仅向可核对当前在职工号的人开放。"""
    job = row.employment
    today = timezone.localdate()
    return (job.hired_on <= today and (job.left_on is None or job.left_on >= today)
            and context.read_fields(resource, "view", row).get("employee_no") == "PLAIN")


def employee_available(context, resource, row, action):
    job = row.employment
    if job.employee.latest_employment_id != job.pk:
        return False
    # 当状态字段向此账号隐藏时，按钮本身不能泄露离职日期或试用状态。
    states = context.read_fields(resource, "view", row)
    if action == "withdraw_hire":
        actor = context.current_user()
        return (actor.is_superuser and not actor.must_change_password and job.episode_no == 1
                and job.left_on is None and row.change_type_code == Assignment.ChangeType.HIRE
                and all(states.get(key) == "PLAIN" for key in ("employee_id", "employee_no", "full_name", "hired_on", "left_on")))
    if job.hired_on > timezone.localdate():
        return False
    if action in {"bind_account", "unbind_account"}:
        actor = context.current_user()
        return actor.is_superuser and not actor.must_change_password
    if action == "edit":
        return True
    if states.get("left_on") != "PLAIN":
        return False
    if action == "rehire":
        return job.left_on is not None and job.left_on < timezone.localdate()
    if job.left_on is not None:
        return False
    return action != "regularize" or (states.get("employment_type_code") == "PLAIN" and
                                     row.employment_type_code == Assignment.EmploymentType.PROBATION)


class EmployeeCommand(RowCommand):
    specs = EMPLOYEE_ACTIONS

    def get_queryset(self):
        # 行的 id 是任职段，客户端不能用员工 id 绕过该行的归属和有效性。
        if self.action in {"edit", "bind_account", "unbind_account"}:
            return roster_rows("current") | roster_rows("left")
        return roster_rows("left" if self.action == "rehire" else "current")

    def allowed(self, context, row, action):
        return employee_available(context, self.resource_code, row, action)

    def apply(self, context, row, data):
        job = row.employment
        if self.action in {"bind_account", "unbind_account"}:
            return bind_employee_account(context, job, data)
        actor = context.current_user().pk
        reason = data.get("change_reason")
        if reason is not None and (not isinstance(reason, str) or len(reason) > 4000):
            raise ValidationError("请填写有效的变更原因。")
        if "employee_no" in data and not employee_number_available(context, self.resource_code, row):
            raise PolicyDenied("field")
        number = optional_employee_number(data.pop("employee_no", None))
        if number is not None:
            change_employee_number(employment_id=job.pk, employee_no=number, actor_id=actor)
        if self.action == "edit":
            if not data and number is None:
                raise ValidationError("请至少填写一项档案资料。")
            if data:
                check_roster_manager(context, data)
                save_roster_profile(row, data, actor)
            return row
        if self.action == "rehire":
            day = business_date(data["hired_on"])
        else:
            day = business_date(data["left_on"] if self.action == "leave" else data["effective_on"])
            if day < row.valid_from or (row.valid_to is not None and day >= row.valid_to):
                raise ValidationError("生效日期不属于所选任职段，请刷新花名册。")
        if self.action == "leave":
            leave_employment(employment_id=job.pk, left_on=day, leave_reason=reason, actor_id=actor)
        elif self.action == "regularize":
            regularize_employment(employment_id=job.pk, effective_on=day, change_reason=reason, actor_id=actor)
        else:
            dept = related(context, "hr.department", Department.objects.filter(is_active=True),
                           pk=positive_id(data["department_id"]))
            position = related(context, "hr.position", Position.objects.filter(is_active=True, department=dept),
                               pk=positive_id(data["position_id"]))
            destination = Ownership(department_id=dept.pk)
            context.require_object(self.resource_code, self.action, destination)
            context.require_write_fields(self.resource_code, self.action, destination, data.keys())
            grade = {"position_grade_level": data["position_grade_level"]} if "position_grade_level" in data else {}
            if self.action == "rehire":
                details = AssignmentDetails(dept.pk, position_id=position.pk, employment_type_code=data["employment_type_code"], **grade)
                rehire_employee(employee_id=job.employee_id, hired_on=day, assignment=details, actor_id=actor)
            else:
                details = AssignmentDetails(dept.pk, position_id=position.pk, employment_type_code=row.employment_type_code,
                                            grade_code=row.grade_code, job_title=row.job_title,
                                            manager_employee_id=row.manager_employee_id, **grade)
                transfer_assignment(employment_id=job.pk, effective_on=day, assignment=details, change_reason=reason, actor_id=actor)
        return row


def net_rows():
    """正式工资查询与补差都使用同一有效实发版本。"""
    rows = PayrollRecord.objects.select_related("batch").filter(
        employment__employee_id=F("employee_id"), assignment__employment_id=F("employment_id"),
        assignment__department_id=F("department_id"),
    ).defer("amount_ciphertext", "key_version", "net_ciphertext")
    return effective_payroll_records("net", rows)


class SupplementCommand(RowCommand):
    specs = PAYROLL_ACTIONS

    def get_queryset(self):
        return net_rows()

    def apply(self, context, row, data):
        record_payroll_adjustment(employment_id=row.employment_id, period_month=business_date(data["supplement_month"]),
                                  category_code="CORRECTION", original_payroll_id=row.pk, amount=data["adjustment_amount"],
                                  reason=data["reason"], source=FeedbackSource("MBOSS_HR", data["source_record_key"], "1"),
                                  actor_id=context.current_user().pk)
        return row
