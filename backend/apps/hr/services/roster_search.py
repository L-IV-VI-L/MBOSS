"""按基准日组合查询在职任用及已离职历史。"""

from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Q, Subquery

from apps.hr.models import Assignment, Employment, RecordStatus
from apps.hr.services.employee_numbers import is_generated_number
from apps.hr.services.achievement_sources import OPTION_LIMIT, list_achievement_options
from apps.hr.services.employment import _business_date, _effective_assignments, get_roster
from apps.org.models import Department
from apps.pm.models import ConfirmationStatus, Project, ProjectMember


PAGE_SIZE = 20


def dated_project_membership(project_id, as_of, *, employee_key="employee_id"):
    """通过当日确认的项目级或直播间成员关系识别品牌关联。"""
    rows = ProjectMember.objects.filter(
        project_id=project_id,
        employee_id=OuterRef(employee_key),
        status_code=ConfirmationStatus.CONFIRMED,
        valid_from__lte=as_of,
        project__starts_on__lte=as_of,
    ).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=as_of),
        Q(project__ends_on__isnull=True) | Q(project__ends_on__gte=as_of),
    )
    # 项目结束日仍有效，成员及房间关系的 valid_to 为排他日。
    room_scope = Q(
        project_room__project_id=F("project_id"),
        project_room__status_code=ConfirmationStatus.CONFIRMED,
        project_room__valid_from__lte=as_of,
    ) & (Q(project_room__valid_to__isnull=True) | Q(project_room__valid_to__gt=as_of))
    return rows.exclude(project__status_code=Project.Status.ENDED, project__ends_on__isnull=True).filter(
        Q(project_room__isnull=True) | room_scope
    )


def search_roster(
    *, as_of, search="", department_id=None, position_id=None, grade_min=None,
    grade_max=None, project_id=None, hired_from=None, hired_to=None, page=1, employment_state="ACTIVE",
):
    """在职按基准日，已离职按各次任用的最后在职日查询业务归属。"""
    _business_date(as_of, "as_of")
    if employment_state not in {"ACTIVE", "LEFT"}:
        raise ValidationError({"employment_state": "请选择在职或已离职。"})
    if type(page) is not int or page < 1:
        raise ValidationError({"page": "页码须为正整数。"})
    if hired_from is not None and hired_to is not None and hired_from > hired_to:
        raise ValidationError({"hired_to": "入职截止日须等于或晚于起始日。"})
    if grade_min is not None and grade_max is not None and grade_min > grade_max:
        raise ValidationError({"grade_max": "最高岗级须等于或高于最低岗级。"})

    left = employment_state == "LEFT"
    if left:
        # 末日包含在原任用内，离职名单从下一天开始，且保留每次离职任用。
        records = Employment.objects.filter(
            status_code=RecordStatus.CONFIRMED, left_on__lt=as_of,
        ).select_related("employee").order_by("employee__full_name", "employee_id", "id")
        effective_day = OuterRef("left_on")
    else:
        records = get_roster(as_of=as_of)
        effective_day = as_of
    if search:
        number = Q(employee_no__iexact=search) if is_generated_number(search) else Q(employee_no__icontains=search)
        records = records.filter(Q(employee__full_name__icontains=search) | number)
    hired_filters = {
        key: value for key, value in {"hired_on__gte": hired_from, "hired_on__lte": hired_to}.items()
        if value is not None
    }
    records = records.filter(**hired_filters)
    assignment_filters = {
        key: value for key, value in {
            "department_id": department_id,
            "position_id": position_id,
            "position_grade_level__gte": grade_min,
            "position_grade_level__lte": grade_max,
        }.items() if value is not None
    }
    if assignment_filters or left:
        assignments = _effective_assignments(effective_day).filter(employment_id=OuterRef("pk")).order_by("pk")
    if assignment_filters:
        # 所有任职条件来自同一个有效快照，有歧义时不能用筛选项替代正式更正。
        records = records.filter(Exists(assignments.filter(**assignment_filters)), ~Exists(assignments[1:2]))
    if project_id is not None:
        records = records.filter(Exists(dated_project_membership(project_id, effective_day)))

    total = records.count()
    page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
    start = (page - 1) * PAGE_SIZE
    if left:
        # 只读取本页精确命中的任职快照，历史缺失或重叠时保持未确定。
        records = records.annotate(
            exit_assignment_id=Subquery(assignments.values("pk")[:1]),
            exit_assignment_ambiguous=Exists(assignments[1:2]),
        )
    window = list(records[start:start + PAGE_SIZE])
    if left:
        snapshots = Assignment.objects.in_bulk({
            row.exit_assignment_id for row in window if row.exit_assignment_id and not row.exit_assignment_ambiguous
        })
        for row in window:
            snapshot = snapshots.get(row.exit_assignment_id) if not row.exit_assignment_ambiguous else None
            row.effective_assignments = [snapshot] if snapshot is not None else []
    return {"records": window, "total": total, "page": page, "page_size": PAGE_SIZE}


def list_roster_filter_options(*, kind, query=""):
    """读取历史可用目录，停用项仍可通过名称或编码查找。"""
    if kind in {"project", "position"}:
        return list_achievement_options(kind=kind, query=query)
    if kind != "department":
        raise ValidationError({"kind": "请选择部门、岗位或品牌项目目录。"})
    rows = Department.objects.filter(Q(name__icontains=query) | Q(code__icontains=query)).order_by("name", "pk")
    values = list(rows.values_list("pk", "name", "code")[:OPTION_LIMIT + 1])
    return {
        "items": [{"id": pk, "label": f"{name} · {code}"} for pk, name, code in values[:OPTION_LIMIT]],
        "has_more": len(values) > OPTION_LIMIT,
    }
