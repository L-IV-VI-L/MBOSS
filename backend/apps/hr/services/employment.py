"""花名册与员工任用的内部业务服务。"""

from dataclasses import dataclass, replace
from datetime import date, timedelta
from enum import Enum

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max, Prefetch, Q
from django.utils import timezone

from apps.hr.models import Assignment, Employee, Employment, Position, RecordStatus
from apps.org.models import Department
from .positions import validate_grade_level


class _GradeInput(Enum):
    """区分未提供岗级与明确清空岗级。"""

    OMITTED = "OMITTED"


@dataclass(frozen=True, slots=True)
class AssignmentDetails:
    """新任职段的完整岗位与用工信息。"""

    department_id: int | None
    position_name: str | None = None
    employment_type_code: str = ""
    job_title: str | None = None
    grade_code: str | None = None
    position_grade_level: int | None | _GradeInput = _GradeInput.OMITTED
    manager_employee_id: int | None = None
    position_id: int | None = None


def _business_date(value: date, field: str) -> date:
    if type(value) is not date:
        raise ValidationError({field: "请输入业务日期。"})
    return value


def _required_text(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError({field: "此项不能为空。"})
    return value.strip()


def _record_id(value: int, field: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValidationError({field: "记录标识不合法。"})
    return value


def _position_grade_level(value: int | None | _GradeInput) -> int | None:
    """允许空值或字段可容纳的整数，避免隐式转换小数、文本和布尔值。"""
    if value is _GradeInput.OMITTED:
        return None
    return validate_grade_level(value, "position_grade_level")


def _effective_assignments(as_of: date):
    return Assignment.objects.filter(
        status_code=RecordStatus.CONFIRMED, valid_from__lte=as_of
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=as_of))


def active_assignments_on(day: date):
    """按业务日取已确认任用及其有效任职。离职当天仍在职，调岗当天归新部门。"""
    return _effective_assignments(day).filter(
        employment__status_code=RecordStatus.CONFIRMED, employment__hired_on__lte=day,
    ).filter(Q(employment__left_on__isnull=True) | Q(employment__left_on__gte=day))


def get_roster(*, as_of: date):
    """读取指定业务日已确认的在职任用及当日任职快照。"""

    _business_date(as_of, "as_of")
    return (
        Employment.objects.filter(
            status_code=RecordStatus.CONFIRMED, hired_on__lte=as_of
        )
        .filter(Q(left_on__isnull=True) | Q(left_on__gte=as_of))
        .select_related("employee")
        .prefetch_related(
            Prefetch(
                "assignments",
                queryset=_effective_assignments(as_of),
                to_attr="effective_assignments",
            )
        )
        .order_by("employee__full_name", "employee_id", "id")
    )


def _lock_employee(employee_id: int) -> Employee:
    employee_id = _record_id(employee_id, "employee_id")
    try:
        return Employee.objects.select_for_update().get(pk=employee_id)
    except Employee.DoesNotExist as error:
        raise ValidationError({"employee_id": "员工不存在。"}) from error


def _lock_employment(employment_id: int) -> Employment:
    employment_id = _record_id(employment_id, "employment_id")
    try:
        employee_id = Employment.objects.values_list("employee_id", flat=True).get(
            pk=employment_id
        )
        # 再入职、转岗和离职都先锁定员工，再读取受影响的任用。
        _lock_employee(employee_id)
        employment = Employment.objects.select_for_update().get(
            pk=employment_id, employee_id=employee_id
        )
    except Employment.DoesNotExist as error:
        raise ValidationError({"employment_id": "任用记录不存在。"}) from error
    if employment.status_code != RecordStatus.CONFIRMED:
        raise ValidationError({"employment_id": "请选择已确认的任用记录。"})
    return employment


def _assignment_on(employment: Employment, as_of: date) -> Assignment:
    try:
        return _effective_assignments(as_of).select_for_update().get(
            employment=employment
        )
    except Assignment.DoesNotExist as error:
        raise ValidationError("该业务日缺少已确认的任职记录。") from error
    except Assignment.MultipleObjectsReturned as error:
        raise ValidationError("该业务日有重叠的已确认任职，请核对任职历史。") from error


def _assignment_position(
    details: AssignmentDetails,
    *,
    lock: bool = False,
) -> tuple[Department | None, Position | None]:
    """读取任职主档，自动取号时锁定所选岗位。"""

    department = None
    if details.department_id is not None:
        department_id = _record_id(details.department_id, "department_id")
        try:
            department = Department.objects.get(pk=department_id)
        except Department.DoesNotExist as error:
            raise ValidationError({"department_id": "部门不存在。"}) from error
    if details.position_id is None:
        return department, None
    if department is None or not department.is_active:
        raise ValidationError({"department_id": "请选择启用的部门。"})
    if details.position_name is not None:
        raise ValidationError({"position_name": "选择岗位后由系统记录岗位名称。"})
    position_id = _record_id(details.position_id, "position_id")
    positions = Position.objects.select_for_update() if lock else Position.objects.all()
    position = positions.filter(pk=position_id, department=department, is_active=True).first()
    if position is None:
        raise ValidationError({"position_id": "请选择该部门下启用的岗位。"})
    return department, position


def _new_assignment(
    *,
    employment: Employment,
    valid_from: date,
    valid_to: date | None,
    details: AssignmentDetails,
    department: Department | None,
    position: Position | None,
    change_type_code: str,
    change_reason: str | None,
    actor_id: int | None,
) -> Assignment:
    if details.manager_employee_id is not None:
        _lock_employee(details.manager_employee_id)
    grade = details.position_grade_level
    if grade is _GradeInput.OMITTED and position is not None:
        grade = position.default_grade_level
    assignment = Assignment(
        employment=employment,
        valid_from=valid_from,
        valid_to=valid_to,
        department=department,
        department_name_snapshot=department.name if department is not None else None,
        position=position,
        position_name=position.name if position is not None else details.position_name,
        job_title=details.job_title,
        grade_code=details.grade_code,
        position_grade_level=_position_grade_level(grade),
        employment_type_code=details.employment_type_code,
        manager_employee_id=details.manager_employee_id,
        change_type_code=change_type_code,
        change_reason=change_reason,
        status_code=RecordStatus.CONFIRMED,
        confirmed_at=timezone.now(),
        confirmed_by_id=actor_id,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    assignment.full_clean()
    assignment.save(force_insert=True)
    return assignment


def _insert_employment(employment: Employment, employee_no: str) -> bool:
    """插入任用，返回工号是否仍可使用，其他写入错误正常抛出。"""

    existing = Employment.objects.filter(employee_no=employee_no)
    if existing.exists():
        return False
    employment.employee_no = employee_no
    # 全历史唯一键处理预检后并发占号，保存点使外层事务仍可继续取号。
    employment.full_clean(validate_unique=False)
    try:
        with transaction.atomic():
            employment.save(force_insert=True)
    except IntegrityError:
        if existing.exists():
            return False
        raise
    return True


def _allocate_employee_no(
    employment: Employment, department: Department, position: Position
) -> None:
    """在已锁定的岗位上向前取号，计数和员工任职由同一事务提交。"""

    prefix = f"{department.code.upper()}.{position.code.upper()}."
    # 保持序号在 PositiveBigIntegerField 的可移植范围内，四位只是最小宽度。
    for sequence in range(position.last_employee_sequence + 1, 2**63):
        if _insert_employment(employment, f"{prefix}{sequence:04d}"):
            position.last_employee_sequence = sequence
            position.updated_by_id = employment.updated_by_id
            position.save(update_fields=["last_employee_sequence", "updated_by", "updated_at"])
            return
    raise ValidationError({"position_id": "该岗位的工号序号已用完。"})


def _start_employment(
    *,
    employee: Employee,
    episode_no: int,
    employee_no: str | None,
    hired_on: date,
    assignment: AssignmentDetails,
    actor_id: int | None,
    preserve_import_number: bool = False,
) -> Employment:
    if assignment.position_id is None and employee_no is None:
        raise ValidationError({"position_id": "请选择部门和岗位以生成工号。"})
    if assignment.position_id is not None and employee_no is not None and not preserve_import_number:
        raise ValidationError({"employee_no": "选择岗位后由系统生成工号。"})
    department, position = _assignment_position(assignment, lock=True)
    employment = Employment(
        employee=employee,
        episode_no=episode_no,
        hired_on=hired_on,
        status_code=RecordStatus.CONFIRMED,
        confirmed_at=timezone.now(),
        confirmed_by_id=actor_id,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    # 仅带原工号的花名册导入按表内值登记，不推进岗位流水，仍校验全部历史任用。
    if position is not None and employee_no is None:
        _allocate_employee_no(employment, department, position)
    elif not _insert_employment(employment, _required_text(employee_no, "employee_no")):
        raise ValidationError({"employee_no": "工号已在任用历史中使用。"})
    _new_assignment(
        employment=employment,
        valid_from=hired_on,
        valid_to=None,
        details=assignment,
        department=department,
        position=position,
        change_type_code=Assignment.ChangeType.HIRE,
        change_reason=None,
        actor_id=actor_id,
    )
    employee.latest_employment = employment
    employee.updated_by_id = actor_id
    employee.save(update_fields=["latest_employment", "updated_by", "updated_at"])
    return employment


@transaction.atomic
def hire_employee(
    *,
    full_name: str,
    hired_on: date,
    assignment: AssignmentDetails,
    employee_no: str | None = None,
    actor_id: int | None = None,
    preserve_import_number: bool = False,
) -> Employment:
    """在一个事务内取号并创建员工身份、首次任用和首次任职。"""

    _business_date(hired_on, "hired_on")
    employee = Employee(
        full_name=_required_text(full_name, "full_name"),
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    employee.full_clean()
    employee.save(force_insert=True)
    return _start_employment(
        employee=employee,
        episode_no=1,
        employee_no=employee_no,
        hired_on=hired_on,
        assignment=assignment,
        actor_id=actor_id,
        preserve_import_number=preserve_import_number,
    )


@transaction.atomic
def rehire_employee(
    *,
    employee_id: int,
    hired_on: date,
    assignment: AssignmentDetails,
    employee_no: str | None = None,
    actor_id: int | None = None,
) -> Employment:
    """在原员工身份下追加使用新工号的任用周期。"""

    _business_date(hired_on, "hired_on")
    employee = _lock_employee(employee_id)
    if employee.record_state_code != Employee.State.ACTIVE:
        raise ValidationError({"employee_id": "请先恢复已归档的员工档案。"})
    confirmed_employments = employee.employments.filter(
        status_code=RecordStatus.CONFIRMED
    )
    if not confirmed_employments.exists():
        raise ValidationError({"employee_id": "员工没有已确认的历史任用。"})
    if confirmed_employments.filter(
        Q(left_on__isnull=True) | Q(left_on__gte=hired_on)
    ).exists():
        raise ValidationError({"hired_on": "再次入职必须晚于所有已确认任用的离职日。"})
    # 已保留的草稿或作废记录仍占用原序号。
    last_episode_no = employee.employments.aggregate(last=Max("episode_no"))["last"]
    return _start_employment(
        employee=employee,
        episode_no=last_episode_no + 1,
        employee_no=employee_no,
        hired_on=hired_on,
        assignment=assignment,
        actor_id=actor_id,
    )


@transaction.atomic
def transfer_assignment(
    *,
    employment_id: int,
    effective_on: date,
    assignment: AssignmentDetails,
    actor_id: int | None = None,
    change_reason: str | None = None,
) -> Assignment:
    """从生效日切分已确认的任职区间，保留前后快照。"""

    _business_date(effective_on, "effective_on")
    employment = _lock_employment(employment_id)
    if effective_on < employment.hired_on or (
        employment.left_on is not None and effective_on > employment.left_on
    ):
        raise ValidationError({"effective_on": "转岗生效日须落在任用期间内。"})
    current = _assignment_on(employment, effective_on)
    if current.employment_type_code == Assignment.EmploymentType.PROBATION and assignment.employment_type_code == Assignment.EmploymentType.REGULAR:
        raise ValidationError({"employment_type_code": "试用转为正式请使用转正登记。"})
    if current.valid_from == effective_on:
        raise ValidationError({"effective_on": "该日已有任职起点，请核对任职记录。"})
    department, position = _assignment_position(assignment, lock=True)
    if assignment.position_grade_level is _GradeInput.OMITTED and (
        position is None or position.pk == current.position_id or position.default_grade_level is None
    ):
        # 同岗和没有默认值的旧岗位沿用生效日的个人岗级。
        assignment = replace(assignment, position_grade_level=current.position_grade_level)
    previous_end = current.valid_to
    if employment.left_on is not None and employment.left_on < date.max:
        employment_end = employment.left_on + timedelta(days=1)
        if previous_end is None or previous_end > employment_end:
            # 旧数据可能尚未截断任职，新任职仍须落在实际任用范围内。
            previous_end = employment_end
    current.valid_to = effective_on
    current.updated_by_id = actor_id
    current.save(update_fields=["valid_to", "updated_by", "updated_at"])
    return _new_assignment(
        employment=employment,
        valid_from=effective_on,
        valid_to=previous_end,
        details=assignment,
        department=department,
        position=position,
        change_type_code=Assignment.ChangeType.TRANSFER,
        change_reason=change_reason,
        actor_id=actor_id,
    )


@transaction.atomic
def record_probation_plan(*, employment_id, probation_months=None, probation_ends_on=None, actor_id=None):
    """登记明确提供的试用期和预计结束日，实际转正由独立动作确认。"""
    employment = _lock_employment(employment_id)
    if not employment.assignments.filter(
        status_code=RecordStatus.CONFIRMED, employment_type_code=Assignment.EmploymentType.PROBATION,
    ).exists():
        raise ValidationError({"employment_id": "该任用没有已确认的试用任职。"})
    if probation_months is not None and (type(probation_months) is not int or not 1 <= probation_months <= 2**31 - 1):
        raise ValidationError({"probation_months": "试用月数须为正整数。"})
    if probation_ends_on is not None and (
        _business_date(probation_ends_on, "probation_ends_on") < employment.hired_on
    ):
        raise ValidationError({"probation_ends_on": "预计结束日不能早于入职日。"})
    if (employment.probation_months, employment.probation_ends_on) != (probation_months, probation_ends_on):
        employment.probation_months = probation_months
        employment.probation_ends_on = probation_ends_on
        employment.updated_by_id = actor_id
        employment.save(update_fields=["probation_months", "probation_ends_on", "updated_by", "updated_at"])
    return employment


@transaction.atomic
def regularize_employment(*, employment_id, effective_on, change_reason=None, actor_id=None):
    """将已确认试用任职在指定生效日转为正式，沿用同一次任用及工号。"""
    _business_date(effective_on, "effective_on")
    employment = _lock_employment(employment_id)
    if effective_on < employment.hired_on or (
        employment.left_on is not None and effective_on > employment.left_on
    ):
        raise ValidationError({"effective_on": "转正生效日须落在该次任用期间内。"})
    if change_reason is not None and (not isinstance(change_reason, str) or len(change_reason.strip()) > 4000):
        raise ValidationError({"change_reason": "转正说明须为不超过 4000 字的文本。"})
    reason = change_reason.strip() or None if change_reason is not None else None
    current = _assignment_on(employment, effective_on)
    if employment.regularized_on is not None:
        if (
            employment.regularized_on == effective_on and current.change_type_code == Assignment.ChangeType.REGULARIZE
            and current.change_reason == reason
        ):
            return current
        raise ValidationError({"effective_on": "该次任用已有转正登记。"})
    if current.employment_type_code != Assignment.EmploymentType.PROBATION:
        raise ValidationError({"employment_type_code": "转正须引用该业务日已确认的试用任职。"})
    if current.valid_from == effective_on:
        raise ValidationError({"effective_on": "该日已有任职起点，请核对同日变更。"})
    if employment.assignments.filter(status_code=RecordStatus.CONFIRMED, valid_from__gt=effective_on).exclude(
        employment_type_code=Assignment.EmploymentType.REGULAR,
    ).exists():
        raise ValidationError({"effective_on": "生效日之后存在其他非正式任职段，请先核对任职顺序。"})

    stop = current.valid_to
    if employment.left_on is not None and employment.left_on < date.max:
        leave_stop = employment.left_on + timedelta(days=1)
        stop = min(stop, leave_stop) if stop is not None else leave_stop
    # 原任职的名称与岗位资料是业务快照，转正只改变用工分类与任职起点。
    snapshot = {
        field: getattr(current, field) for field in (
            "department_id", "department_name_snapshot", "position_id", "position_name",
            "job_title", "grade_code", "position_grade_level", "manager_employee_id",
        )
    }
    current.valid_to = effective_on
    current.updated_by_id = actor_id
    current.save(update_fields=["valid_to", "updated_by", "updated_at"])
    assignment = Assignment(
        **snapshot, employment=employment, valid_from=effective_on, valid_to=stop,
        employment_type_code=Assignment.EmploymentType.REGULAR, change_type_code=Assignment.ChangeType.REGULARIZE,
        change_reason=reason, status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now(),
        confirmed_by_id=actor_id, created_by_id=actor_id, updated_by_id=actor_id,
    )
    assignment.full_clean()
    assignment.save(force_insert=True)
    employment.regularized_on = effective_on
    employment.updated_by_id = actor_id
    employment.save(update_fields=["regularized_on", "updated_by", "updated_at"])
    return assignment


@transaction.atomic
def leave_employment(
    *,
    employment_id: int,
    left_on: date,
    leave_reason: str | None = None,
    actor_id: int | None = None,
) -> Employment:
    """保存最后在职日，并在次日关闭对应的任职段。"""

    _business_date(left_on, "left_on")
    employment = _lock_employment(employment_id)
    if left_on < employment.hired_on or left_on == date.max:
        raise ValidationError({"left_on": "离职日须不早于入职日，并可计算次日。"})
    if employment.left_on is not None:
        if employment.left_on == left_on and (
            leave_reason is None or leave_reason == employment.leave_reason
        ):
            return employment
        raise ValidationError({"left_on": "该任用已有离职记录，请核对历史变更。"})

    end = left_on + timedelta(days=1)
    if employment.assignments.filter(
        status_code=RecordStatus.CONFIRMED, valid_from__gte=end
    ).exists():
        raise ValidationError({"left_on": "离职日之后仍有已确认任职，请先核对。"})
    current = _assignment_on(employment, left_on)
    if current.valid_to != end:
        current.valid_to = end
        current.updated_by_id = actor_id
        current.save(update_fields=["valid_to", "updated_by", "updated_at"])

    employment.left_on = left_on
    employment.leave_reason = leave_reason
    employment.updated_by_id = actor_id
    employment.full_clean()
    employment.save(
        update_fields=["left_on", "leave_reason", "updated_by", "updated_at"]
    )
    return employment
