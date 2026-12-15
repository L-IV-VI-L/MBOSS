"""项目归属、直播间及人员关系、收费条款和项目月度目标。"""

from calendar import monthrange
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import (
    ConfirmationStatus, HealthCode, LiveSession, MonthlyTarget, Project, ProjectMember, ProjectRoom,
    ProjectTerms, Shift,
)
from apps.pm.project_lifecycle_models import TargetBreakdown
from apps.pm.services.business_days import active_live_sessions
from apps.pm.services.member_limits import check_project_capacity
from apps.pm.services.operations import _get, _mark_confirmed, _project_lock, _required_text, _validate_times
from apps.pm.services.projects import _fingerprint, _ids, _number, lock_available_project_rooms


CONFIRMED = ConfirmationStatus.CONFIRMED
VOID = ConfirmationStatus.VOID
UNCHANGED = object()
DAY_WEIGHT_VERSION = "PM_DAY_WEIGHT_V1"
CALENDAR_RULE = "EFFECTIVE_CALENDAR_DAYS_V1"
SCOPE_WEIGHT_VERSION = "PM_SCOPE_WEIGHT_V1"
SPLIT_METRICS = (("GSV", "target_gsv", 6), ("SETTLEMENT", "target_settlement", 2))
WEIGHT_SCOPES = (TargetBreakdown.Scope.ROOM, TargetBreakdown.Scope.EMPLOYEE)
MAX_SCOPE_WEIGHTS = 100
BREAKDOWN_FIELDS = ("target_scope_code", "business_date", "member_id", "project_room_id", "metric_code", "target_value", "weight", "basis_note")


class StaleBudgetSuggestion(ValidationError):
    """生成建议时使用的项目期间、目标值或目标版本已变化。"""


def _day(value, field):
    if type(value) is not date or value == date.max:
        raise ValidationError({field: "请填写有效的业务日期。"})
    return value


def _today():
    return timezone.localdate(timezone=timezone.get_default_timezone())


def _midnight(day):
    return datetime.combine(day, time.min, tzinfo=timezone.get_default_timezone())


def _optional(value, field, maximum=4000):
    return _required_text(value, field, maximum) if value not in (None, "") else None


def _amount(value, field, digits=22, places=6):
    return _number(value, field, digits, places) if value is not None else None


def _exclusive_end(project):
    return project.ends_on + timedelta(days=1) if project.ends_on is not None else None


def _available_day(project, effective_on):
    _day(effective_on, "effective_on")
    if project.status_code != Project.Status.ONGOING or effective_on < project.starts_on or (
        project.ends_on is not None and effective_on > project.ends_on
    ):
        raise ValidationError("该业务日期不在存续项目的有效范围内。")


def _current_version(project, expected_revision_no):
    if type(expected_revision_no) is not int or expected_revision_no != project.current_revision_no:
        raise ValidationError("项目已变更，请重新读取当前版本。")
    return _get(project.versions, "project_id", revision_no=expected_revision_no, effective_to_at__isnull=True)


def _append_version(project, current, effective_at, reason, actor_id, changes):
    if effective_at <= current.effective_from_at:
        raise ValidationError("新版本的生效时刻须晚于当前版本开始时刻。")
    # 健康灯不调整排班归属。其他变更仍须保护采用此前任一项目版本的未来业务。
    if changes.keys() != {"health_code"}:
        if active_live_sessions(LiveSession.objects.filter(project_version__project=project, actual_start_at__gte=effective_at)).exists():
            raise ValidationError("已有实播采用当前项目归属，请先核对变更生效时刻。")
        if Shift.objects.filter(project_version__project=project, planned_start_at__gte=effective_at).exclude(status_code=Shift.Status.CANCELLED).exists():
            raise ValidationError("已有排班采用当前项目归属，请先核对相关排班和变更时刻。")
    # 历史归属及属性留在旧行，仅补齐其排他截止时刻。
    current.effective_to_at = effective_at
    current.updated_by_id = actor_id
    current.save(update_fields=("effective_to_at", "updated_by", "updated_at"))
    for field, value in changes.items():
        setattr(project, field, value)
    project.current_revision_no += 1
    project.updated_by_id = actor_id
    project.save(update_fields=(*changes, "current_revision_no", "updated_by", "updated_at"))
    return project.versions.create(
        revision_no=project.current_revision_no, effective_from_at=effective_at,
        department=project.department, department_name_snapshot=project.department.name,
        project_name_snapshot=project.name, project_status_code=project.status_code,
        health_code=project.health_code, grade_code=project.grade_code, assessment_note=project.assessment_note,
        change_reason=reason, recorded_at=timezone.now(), created_by_id=actor_id, updated_by_id=actor_id,
    )


@transaction.atomic
def revise_project(*, project_id, expected_revision_no, effective_at, change_reason, name=UNCHANGED,
                   department_id=UNCHANGED, health_code=UNCHANGED, grade_code=UNCHANGED,
                   assessment_note=UNCHANGED, actor_id=None):
    """登记显式生效的项目属性变更，并固定历史部门归属。"""

    _validate_times(effective_at, None, "effective_at")
    if effective_at > timezone.now():
        raise ValidationError("项目属性生效时刻不能晚于登记时刻。")
    reason = _required_text(change_reason, "change_reason", 4000)
    project = _project_lock(project_id)
    _available_day(project, timezone.localdate(effective_at, timezone.get_default_timezone()))
    current = _current_version(project, expected_revision_no)
    changes = {}
    if name is not UNCHANGED:
        changes["name"] = _required_text(name, "name", 128)
    if department_id is not UNCHANGED:
        changes["department"] = _get(Department.objects.filter(is_active=True), "department_id", pk=department_id)
    if health_code is not UNCHANGED:
        if health_code is not None and health_code not in HealthCode.values:
            raise ValidationError("请选择已定义的健康度。")
        changes["health_code"] = health_code
    if grade_code is not UNCHANGED:
        changes["grade_code"] = _optional(grade_code, "grade_code", 32)
    if assessment_note is not UNCHANGED:
        changes["assessment_note"] = _optional(assessment_note, "assessment_note")
    if not changes or all(getattr(project, field) == value for field, value in changes.items()):
        raise ValidationError("请提交至少一项实际变更。")
    return _append_version(project, current, effective_at, reason, actor_id, changes)


def _cut_relation(row, cutoff, reason, actor_id, *, reason_field=None):
    """截短曾有效的关系，保留未开始即撤回的记录。"""

    fields = ["updated_by", "updated_at"]
    if row.valid_from >= cutoff:
        row.status_code = VOID
        row.void_reason = reason
        fields.extend(("status_code", "void_reason"))
    else:
        row.valid_to = cutoff
        fields.append("valid_to")
    if reason_field:
        existing = getattr(row, reason_field)
        setattr(row, reason_field, f"{existing}\n{reason}" if existing else reason)
        fields.append(reason_field)
    row.updated_by_id = actor_id
    row.save(update_fields=fields)


def _crosses_cutoff(query, cutoff):
    return active_live_sessions(query).filter(Q(actual_end_at__isnull=True) | Q(actual_end_at__gt=cutoff)).exists()


def _cut_room(room, cutoff, reason, actor_id):
    boundary = _midnight(cutoff)
    if _crosses_cutoff(room.live_sessions, boundary) or room.shifts.exclude(status_code=Shift.Status.CANCELLED).filter(
        planned_end_at__gt=boundary,
    ).exists():
        raise ValidationError("直播间仍有跨截止时刻的排班或实播，请先核对相关记录。")
    for member in room.members.exclude(status_code=VOID).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=cutoff)):
        _cut_relation(member, cutoff, reason, actor_id, reason_field="exit_reason")
    _cut_relation(room, cutoff, reason, actor_id, reason_field="change_reason")


def _active(query, effective_on):
    return query.filter(status_code=CONFIRMED, valid_from__lte=effective_on).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=effective_on),
    )


@transaction.atomic
def replace_project_rooms(*, project_id, effective_on, room_ids, change_reason, actor_id=None):
    """按所选业务日调整已确认直播间集合，保留以前的直播间关系。"""

    project = _project_lock(project_id)
    _available_day(project, effective_on)
    reason = _required_text(change_reason, "change_reason", 4000)
    selected = set(_ids(room_ids, "直播间", 20))
    active = {row.room_id: row for row in _active(project.room_links, effective_on)}
    added = selected - active.keys()
    if added:
        lock_available_project_rooms(
            added, starts_on=effective_on, ends_before=_exclusive_end(project), project_id=project.pk,
        )
    if added and project.room_links.filter(room_id__in=added, valid_from=effective_on).exists():
        raise ValidationError("同日已记录过该房间关联，请另选适用日期并核对原记录。")
    if project.room_links.filter(status_code=CONFIRMED, valid_from__gt=effective_on).exists():
        raise ValidationError("已有随后生效的房间安排，请先核对该安排。")
    for room_id in active.keys() - selected:
        _cut_room(active[room_id], effective_on, reason, actor_id)
    now = timezone.now()
    ProjectRoom.objects.bulk_create([
        ProjectRoom(project=project, room_id=room_id, valid_from=effective_on, valid_to=_exclusive_end(project),
                    change_reason=reason, status_code=CONFIRMED, confirmed_at=now,
                    created_by_id=actor_id, updated_by_id=actor_id, confirmed_by_id=actor_id)
        for room_id in sorted(added)
    ])
    return list(_active(project.room_links, effective_on).order_by("room_id"))


@transaction.atomic
def replace_project_roster(*, project_id, effective_on, leader_id, host_ids, change_reason, actor_id=None):
    """调整项目负责人和项目主播名单，场次人员和直播间角色各自维护。"""

    project = _project_lock(project_id)
    _available_day(project, effective_on)
    reason = _required_text(change_reason, "change_reason", 4000)
    _ids([leader_id], "负责人", 1)
    hosts = _ids(host_ids, "主播", 5)
    from .management_team import check_lead
    check_lead(project, leader_id, effective_on, _exclusive_end(project))
    selected = {("PROJECT_LEAD", leader_id), *(("HOST", employee_id) for employee_id in hosts)}
    roster = project.members.filter(project_room__isnull=True, role_code__in=("PROJECT_LEAD", "HOST"))
    active = {(row.role_code, row.employee_id): row for row in _active(roster, effective_on)}
    if roster.filter(status_code=CONFIRMED, valid_from__gt=effective_on).exists():
        raise ValidationError("已有随后生效的项目人员安排，请先核对该安排。")
    added = selected - active.keys()
    employees = {employee_id for _, employee_id in added}
    available = Employee.objects.select_for_update().filter(pk__in=employees, record_state_code=Employee.State.ACTIVE)
    if set(available.order_by("pk").values_list("pk", flat=True)) != employees:
        raise ValidationError("新增的项目人员中有不可用档案。")
    for key in active.keys() - selected:
        _cut_relation(active[key], effective_on, reason, actor_id, reason_field="exit_reason")
    check_project_capacity(employees, project.pk, effective_on, _exclusive_end(project))
    now = timezone.now()
    ProjectMember.objects.bulk_create([
        ProjectMember(project=project, employee_id=employee_id, role_code=role,
                      role_name_snapshot="项目负责人" if role == "PROJECT_LEAD" else "主播",
                      valid_from=effective_on, valid_to=_exclusive_end(project), join_reason=reason, status_code=CONFIRMED,
                      confirmed_at=now, confirmed_by_id=actor_id, created_by_id=actor_id, updated_by_id=actor_id)
        for role, employee_id in sorted(added)
    ])
    return list(_active(roster, effective_on).order_by("role_code", "employee_id"))


@transaction.atomic
def end_project(*, project_id, expected_revision_no, ends_on, change_reason, actor_id=None):
    """结束项目并关闭相关有效期间，保留末个业务日及既有事实。"""

    project = _project_lock(project_id)
    _available_day(project, ends_on)
    if ends_on > _today():
        raise ValidationError("实际结束日期不能晚于登记日期。")
    reason = _required_text(change_reason, "change_reason", 4000)
    current = _current_version(project, expected_revision_no)
    cutoff = ends_on + timedelta(days=1)
    boundary = _midnight(cutoff)
    if _crosses_cutoff(LiveSession.objects.filter(project_room__project=project), boundary) or Shift.objects.filter(
        project_room__project=project, planned_end_at__gt=boundary,
    ).exclude(status_code=Shift.Status.CANCELLED).exists():
        raise ValidationError("项目仍有跨结束日期的排班或实播，请先核对相关记录。")
    ongoing = Q(valid_to__isnull=True) | Q(valid_to__gt=cutoff)
    for room in project.room_links.exclude(status_code=VOID).filter(ongoing):
        _cut_room(room, cutoff, reason, actor_id)
    for relation in project.members.exclude(status_code=VOID).filter(project_room__isnull=True).filter(ongoing):
        _cut_relation(relation, cutoff, reason, actor_id, reason_field="exit_reason")
    for terms in project.terms_versions.exclude(status_code=VOID).filter(ongoing):
        _cut_relation(terms, cutoff, reason, actor_id)
    return _append_version(project, current, boundary, reason, actor_id, {
        "status_code": Project.Status.ENDED, "ends_on": ends_on,
    })


@transaction.atomic
def revise_project_terms(*, project_id, effective_on, terms_reference, base_service_fee=None,
                         cooperation_mode_code="UNRESOLVED", commission_kind_code="UNRESOLVED", settlement_rate=None,
                         commission_rate=None, commission_amount=None, commission_note=None, invoice_tax_rate=None,
                         actor_id=None, replace_effective_segment=False):
    """追加收费条款。按既有期间调整单项时，保留后续确认的条款边界。"""

    project = _project_lock(project_id)
    _available_day(project, effective_on)
    if cooperation_mode_code not in ProjectTerms.CooperationMode.values or commission_kind_code not in ProjectTerms.CommissionKind.values:
        raise ValidationError("请选择已知的合作模式和佣金类型。")
    reference = _required_text(terms_reference, "terms_reference", 4000)
    commission = {"RATE": _amount(commission_rate, "commission_rate", 12, 8),
                  "AMOUNT": _amount(commission_amount, "commission_amount", 18, 2),
                  "TEXT": _optional(commission_note, "commission_note")}
    if any(value is not None for kind, value in commission.items() if kind != commission_kind_code) or (
        commission_kind_code != "UNRESOLVED" and commission[commission_kind_code] is None
    ):
        raise ValidationError("佣金值须与明确选择的类型一致。")
    active = list(_active(project.terms_versions, effective_on)[:2])
    confirmed = project.terms_versions.filter(status_code=CONFIRMED)
    if len(active) > 1 or (not replace_effective_segment and confirmed.filter(valid_from__gte=effective_on).exists()):
        raise ValidationError("该日期与已确认的条款起点冲突，请先核对原条款。")
    valid_to = _exclusive_end(project)
    if replace_effective_segment:
        next_start = confirmed.filter(valid_from__gt=effective_on).order_by("valid_from").values_list("valid_from", flat=True).first()
        ends = [value for value in (valid_to, active[0].valid_to if active else None, next_start) if value]
        valid_to = min(ends) if ends else None
    if active:
        _cut_relation(active[0], effective_on, reference, actor_id)
    latest = project.terms_versions.aggregate(number=Max("revision_no"))["number"] or 0
    return project.terms_versions.create(
        valid_from=effective_on, valid_to=valid_to, revision_no=latest + 1,
        cooperation_mode_code=cooperation_mode_code, terms_reference=reference, commission_kind_code=commission_kind_code,
        base_service_fee=_amount(base_service_fee, "base_service_fee", 18, 2),
        settlement_rate=_amount(settlement_rate, "settlement_rate", 12, 8), commission_rate=commission["RATE"],
        commission_amount=commission["AMOUNT"], commission_note=commission["TEXT"],
        invoice_tax_rate=_amount(invoice_tax_rate, "invoice_tax_rate", 12, 8),
        status_code=CONFIRMED, confirmed_at=timezone.now(), confirmed_by_id=actor_id,
        created_by_id=actor_id, updated_by_id=actor_id,
    )


def _breakdown(project, month, rows, *, validate_sources=True):
    if not isinstance(rows, list) or len(rows) > 366:
        raise ValidationError("手工分解须为不超过 366 条的明细列表。")
    result = []
    identities, member_checks, room_checks = set(), set(), set()
    last_day = month.replace(day=monthrange(month.year, month.month)[1])
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict) or row.keys() - set(BREAKDOWN_FIELDS):
            raise ValidationError("目标分解明细格式无效。")
        scope, metric = row.get("target_scope_code"), row.get("metric_code")
        if scope not in TargetBreakdown.Scope.values or metric not in TargetBreakdown.Metric.values:
            raise ValidationError("请选择明确的分解范围和指标。")
        business_day, member_id, project_room_id = (row.get(field) for field in ("business_date", "member_id", "project_room_id"))
        needs_day = scope in (TargetBreakdown.Scope.DAY, TargetBreakdown.Scope.EMPLOYEE_DAY)
        needs_member = scope in (TargetBreakdown.Scope.EMPLOYEE, TargetBreakdown.Scope.EMPLOYEE_DAY)
        needs_room = scope == TargetBreakdown.Scope.ROOM
        if (business_day is not None) != needs_day or (member_id is not None) != needs_member or (project_room_id is not None) != needs_room:
            raise ValidationError("业务日、成员和直播间字段须符合所选的分解范围。")
        if needs_day and not month <= _day(business_day, "business_date") <= last_day:
            raise ValidationError("分解日期须在目标月份内。")
        if validate_sources and needs_day and (business_day < project.starts_on or (project.ends_on and business_day > project.ends_on)):
            raise ValidationError("分解日期须属于该项目的实际期间。")
        if needs_member:
            _ids([member_id], "项目成员", 1)
            check = (member_id, business_day)
            if validate_sources and check not in member_checks:
                members = project.members.filter(pk=member_id, status_code=CONFIRMED, valid_from__lte=business_day or last_day)
                if not members.filter(Q(valid_to__isnull=True) | Q(valid_to__gt=business_day or month)).exists():
                    raise ValidationError("所选成员在对应日期或月份没有有效项目关系。")
                member_checks.add(check)
        if needs_room:
            _ids([project_room_id], "项目直播间", 1)
            if validate_sources and project_room_id not in room_checks:
                rooms = project.room_links.filter(pk=project_room_id, status_code=CONFIRMED, valid_from__lte=last_day)
                if not rooms.filter(Q(valid_to__isnull=True) | Q(valid_to__gt=month)).exists():
                    raise ValidationError("所选直播间在对应月份没有有效项目关系。")
                room_checks.add(project_room_id)
        key = (scope, business_day, member_id, project_room_id, metric)
        if key in identities:
            raise ValidationError("同一范围及指标不能重复登记分解值。")
        identities.add(key)
        note = _optional(row.get("basis_note"), "basis_note")
        value = _amount(row.get("target_value"), "target_value", 18 if metric == "SETTLEMENT" else 22, 2 if metric == "SETTLEMENT" else 6)
        weight = _amount(row.get("weight"), "weight", 12, 8)
        if value is None and not note:
            raise ValidationError("未确定分解值时须保留待核对依据。")
        result.append({"line_no": index, "target_scope_code": scope, "business_date": business_day, "member_id": member_id,
                       "project_room_id": project_room_id,
                       "metric_code": metric, "target_value": value, "weight": weight, "basis_note": note})
    return result


def _budget_month(project, period_month):
    month = _day(period_month, "period_month")
    if month.day != 1:
        raise ValidationError("月份须用当月首日表示。")
    last_day = month.replace(day=monthrange(month.year, month.month)[1])
    if project.starts_on > last_day or (project.ends_on is not None and project.ends_on < month):
        raise ValidationError("目标月份须与项目有效期有重叠。")
    return month


def _budget_values(target_gsv, target_settlement, target_roi):
    return {"target_gsv": _amount(target_gsv, "target_gsv"), "target_roi": _amount(target_roi, "target_roi"),
            "target_settlement": _amount(target_settlement, "target_settlement", 18, 2)}


def _budget_value_snapshot(values):
    return {field: format(value, ".6f") if value is not None else None for field, value in values.items()}


def _date_text(value):
    if not isinstance(value, str):
        raise ValidationError("请选择有效业务日。")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ValidationError("请选择有效业务日。") from None
    if day.isoformat() != value:
        raise ValidationError("请选择有效业务日。")
    return _day(day, "business_date")


def _project_period(project):
    return {"starts_on": project.starts_on.isoformat(), "ends_on": project.ends_on.isoformat() if project.ends_on else None}


def _weighted_amounts(values, weights, tail):
    """在两种最小金额单位上守恒，尾差进入经办人明确选定的对象。"""
    defined = [(metric, field, places) for metric, field, places in SPLIT_METRICS if values[field] is not None]
    if not defined:
        raise ValidationError("权重拆分须提供月度 GSV 或结款目标。")
    units_by_object = {key: int(weight.scaleb(8)) for key, weight in weights.items()}
    total = sum(units_by_object.values())
    display = {key: {"weight": format(weight, ".8f"), "target_gsv": None, "target_settlement": None,
                     "gsv_tail": None, "settlement_tail": None} for key, weight in weights.items()}
    lines = []
    for metric, field, places in defined:
        # 整数除法先向下取整，避免用近似小数比例损失来源最小单位。
        units = int(values[field].scaleb(places))
        portions = {key: units * unit // total for key, unit in units_by_object.items()}
        remainder = units - sum(portions.values())
        portions[tail] += remainder
        for key, portion in portions.items():
            amount = Decimal(portion).scaleb(-places)
            adjustment = Decimal(remainder if key == tail else 0).scaleb(-places)
            display[key][field] = format(amount, f".{places}f")
            display[key][f"{metric.lower()}_tail"] = format(adjustment, f".{places}f")
            lines.append((key, metric, amount))
    return display, lines, format(Decimal(total).scaleb(-8), ".8f")


def _day_weight_basis(basis):
    if not isinstance(basis, dict) or basis.keys() != {"day_weights", "tail_day"}:
        raise ValidationError("请明确填写业务日权重及尾差归属。")
    rows = basis["day_weights"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 31:
        raise ValidationError("请选择一至 31 个业务日并逐日填写权重。")
    tail_day = _date_text(basis["tail_day"])
    weights = {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"business_date", "weight"}:
            raise ValidationError("每条权重须包含一个业务日和一个权重。")
        day = _date_text(row["business_date"])
        weight = _amount(row["weight"], "业务日权重", 12, 8)
        if day in weights or weight is None or weight <= 0:
            raise ValidationError("业务日须唯一，权重须大于零。")
        weights[day] = weight
    if tail_day not in weights:
        raise ValidationError("尾差只能归入明确选定的一个权重业务日。")
    normalized = {"tail_day": tail_day.isoformat(),
                  "day_weights": [{"business_date": day.isoformat(), "weight": format(weights[day], ".8f")} for day in sorted(weights)]}
    return normalized, weights, tail_day


def _day_weight_result(project, month, values, base_target_id, basis):
    basis_snapshot, weights, tail_day = _day_weight_basis(basis)
    last_day = month.replace(day=monthrange(month.year, month.month)[1])
    first_valid = max(month, project.starts_on)
    last_valid = min(last_day, project.ends_on or last_day)
    days = sorted(weights)
    if days[0] < first_valid or days[-1] > last_valid:
        raise ValidationError("业务日须属于项目有效期间。")
    evidence = {"version": DAY_WEIGHT_VERSION, "project_id": project.pk, "period_month": month.isoformat(),
                "project_period": _project_period(project), "base_target_id": base_target_id,
                "values": _budget_value_snapshot(values), "basis": basis_snapshot}
    result_rows, portions, total_weight = _weighted_amounts(values, {day: weights[day] for day in days}, tail_day)
    breakdowns = [{"target_scope_code": TargetBreakdown.Scope.DAY, "business_date": day, "metric_code": metric,
                   "target_value": amount, "weight": weights[day], "basis_note": "业务日权重拆分"} for day, metric, amount in portions]
    return {
        "version": DAY_WEIGHT_VERSION, "basis": basis_snapshot, "digest": _fingerprint(evidence),
        "days": [{"business_date": day.isoformat(), **result_rows[day]} for day in days],
        "target_roi": evidence["values"]["target_roi"], "total_weight": total_weight,
    }, evidence, breakdowns


@transaction.atomic
def suggest_day_weight_targets(*, project_id, period_month, day_weights, tail_day,
                               target_gsv=None, target_settlement=None, target_roi=None):
    """按指定业务日权重预览建议，保持月度目标和分解明细只读。"""

    project = _project_lock(project_id)
    month = _budget_month(project, period_month)
    values = _budget_values(target_gsv, target_settlement, target_roi)
    base = project.monthly_targets.filter(period_month=month).order_by("-revision_no").values_list("pk", flat=True).first()
    basis = {"day_weights": day_weights, "tail_day": tail_day}
    return _day_weight_result(project, month, values, base, basis)[0]


def _adopt_day_weight(project, month, values, base_target_id, adoption):
    if not isinstance(adoption, dict) or adoption.keys() != {"basis", "digest"}:
        raise ValidationError("请先预览并采用服务器生成的目标建议。")
    result, evidence, rows = _day_weight_result(project, month, values, base_target_id, adoption["basis"])
    if adoption["digest"] != result["digest"]:
        raise StaleBudgetSuggestion("目标建议依据已变化，请重新预览。")
    return {"digest": result["digest"], "evidence": evidence}, rows


def _intersect_days(first, last, relation):
    """把左闭右开的业务关系截在实际可采用的月份，展示含首尾的业务日。"""
    start = max(first, relation.valid_from)
    end = min(last, relation.valid_to - timedelta(days=1)) if relation.valid_to is not None else last
    return (start, end) if start <= end else None


def _period_evidence(relation, overlap):
    return {"valid_from": relation.valid_from.isoformat(), "valid_to": relation.valid_to.isoformat() if relation.valid_to else None,
            "overlap_from": overlap[0].isoformat(), "overlap_through": overlap[1].isoformat()}


def _scope_weight_candidates(project, month):
    first = max(month, project.starts_on)
    month_end = month.replace(day=monthrange(month.year, month.month)[1])
    last = min(month_end, project.ends_on or month_end)
    rooms, members, room_periods = [], [], {}
    if first > last:
        return {"room_options": rooms, "member_options": members}
    active_rooms = project.room_links.filter(status_code=CONFIRMED, valid_from__lte=last).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=first),
    ).select_related("room").order_by("room__room_code", "valid_from", "pk")
    for link in active_rooms:
        overlap = _intersect_days(first, last, link)
        room_periods[link.pk] = overlap
        rooms.append({"object_id": link.pk, "project_room_id": link.pk, "room_id": link.room_id, "room_name": link.room.name,
                      "label": f"{link.room.name} · {link.room.room_code}", **_period_evidence(link, overlap)})
    active_members = project.members.filter(status_code=CONFIRMED, valid_from__lte=last).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=first),
    ).select_related("employee", "project_room__room").order_by("employee__full_name", "valid_from", "pk")
    for member in active_members:
        room = member.project_room
        room_days = room_periods.get(room.pk) if room else (first, last)
        overlap = _intersect_days(*room_days, member) if room_days else None
        if overlap is None:
            continue
        label = f"{member.employee.full_name} · {member.role_name_snapshot}"
        if room:
            label = f"{label} · {room.room.name}"
        members.append({"object_id": member.pk, "member_id": member.pk, "employee_id": member.employee_id,
                        "employee_name": member.employee.full_name, "role_code": member.role_code,
                        "role_name": member.role_name_snapshot, "project_room_id": member.project_room_id, "label": label,
                        "room_valid_from": room.valid_from.isoformat() if room else None,
                        "room_valid_to": room.valid_to.isoformat() if room and room.valid_to else None,
                        **_period_evidence(member, overlap)})
    return {"room_options": rooms, "member_options": members}


@transaction.atomic
def get_scope_weight_candidates(*, project_id, period_month):
    """列出品牌月内可选的关系及其明确重叠期间，选择和权重均由经办人决定。"""
    project = _project_lock(project_id)
    return _scope_weight_candidates(project, _budget_month(project, period_month))


def _scope_weight_basis(basis):
    if not isinstance(basis, dict) or basis.keys() != {"scope_code", "weights", "tail_id"} or basis["scope_code"] not in WEIGHT_SCOPES:
        raise ValidationError("请选择直播间或项目人员分解，并明确对象权重和尾差归属。")
    rows = basis["weights"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_SCOPE_WEIGHTS:
        raise ValidationError(f"每个维度须选择一至 {MAX_SCOPE_WEIGHTS} 个对象并逐项填写权重。")
    tail = _ids([basis["tail_id"]], "尾差归属", 1)[0]
    weights = {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"object_id", "weight"}:
            raise ValidationError("每条权重须包含一个对象和一个权重。")
        key = _ids([row["object_id"]], "分解对象", 1)[0]
        weight = _amount(row["weight"], "对象权重", 12, 8)
        if key in weights or weight is None or weight <= 0:
            raise ValidationError("分解对象须唯一，权重须大于零。")
        weights[key] = weight
    if tail not in weights:
        raise ValidationError("尾差只能归入明确选定的一个权重对象。")
    return {"scope_code": basis["scope_code"], "tail_id": tail,
            "weights": [{"object_id": key, "weight": format(weights[key], ".8f")} for key in sorted(weights)]}


def _scope_weight_result(project, month, values, base_target_id, basis):
    basis = _scope_weight_basis(basis)
    scope = basis["scope_code"]
    is_room = scope == TargetBreakdown.Scope.ROOM
    choices = _scope_weight_candidates(project, month)["room_options" if is_room else "member_options"]
    candidates = {row["object_id"]: row for row in choices}
    weights = {row["object_id"]: Decimal(row["weight"]) for row in basis["weights"]}
    if weights.keys() - candidates.keys():
        raise ValidationError("所选房间或成员须属于本品牌，并与本月项目有效期间相交。")
    selected = [candidates[key] for key in weights]
    identities = {row["room_id" if is_room else "employee_id"] for row in selected}
    if len(identities) != len(weights):
        raise ValidationError("同一直播间或同一员工的多条关系只能采用一条，避免重复分解。")
    amounts, portions, total_weight = _weighted_amounts(values, weights, basis["tail_id"])
    items = [{**row, **amounts[row["object_id"]]} for row in selected]
    evidence = {"version": SCOPE_WEIGHT_VERSION, "project_id": project.pk, "period_month": month.isoformat(),
                "project_period": _project_period(project), "base_target_id": base_target_id,
                "values": _budget_value_snapshot(values), "basis": basis, "items": items}
    # 名称只用于冻结展示。人员更名不改变采用的关系、有效期间或拆分金额。
    digest_items = [{field: value for field, value in row.items() if field not in {"label", "room_name", "employee_name"}} for row in items]
    digest = _fingerprint({**evidence, "items": digest_items})
    reference = "project_room_id" if is_room else "member_id"
    note = "直播间权重拆分" if is_room else "项目人员权重拆分"
    breakdowns = [{"target_scope_code": scope, reference: key, "metric_code": metric, "target_value": amount,
                   "weight": weights[key], "basis_note": note} for key, metric, amount in portions]
    result = {"version": SCOPE_WEIGHT_VERSION, "scope_code": scope, "basis": basis, "digest": digest, "items": items,
              "target_roi": evidence["values"]["target_roi"], "total_weight": total_weight}
    return result, evidence, breakdowns


@transaction.atomic
def suggest_scope_weight_targets(*, project_id, period_month, scope_code, weights, tail_id,
                                 target_gsv=None, target_settlement=None, target_roi=None):
    """为直播间或人员维度分别预览一份完整的金额分解。"""
    project = _project_lock(project_id)
    month = _budget_month(project, period_month)
    values = _budget_values(target_gsv, target_settlement, target_roi)
    base = project.monthly_targets.filter(period_month=month).order_by("-revision_no").values_list("pk", flat=True).first()
    return _scope_weight_result(project, month, values, base, {"scope_code": scope_code, "weights": weights, "tail_id": tail_id})[0]


def _normalize_scope_adoptions(adoptions):
    if adoptions is None:
        return []
    if not isinstance(adoptions, list) or len(adoptions) > len(WEIGHT_SCOPES):
        raise ValidationError("每个维度只能采用一份目标建议。")
    result = {}
    for row in adoptions:
        if not isinstance(row, dict) or row.keys() != {"basis", "digest"}:
            raise ValidationError("请先预览并采用服务器生成的目标建议。")
        basis = _scope_weight_basis(row["basis"])
        scope = basis["scope_code"]
        if scope in result:
            raise ValidationError("每个维度只能采用一份目标建议。")
        result[scope] = {"basis": basis, "digest": _required_text(row["digest"], "digest", 64)}
    return [result[scope] for scope in WEIGHT_SCOPES if scope in result]


def _adopt_scope_weight(project, month, values, base_target_id, adoption):
    try:
        result, evidence, rows = _scope_weight_result(project, month, values, base_target_id, adoption["basis"])
    except ValidationError as error:
        raise StaleBudgetSuggestion("对象或有效期间已变化，请重新查询并预览权重建议。") from error
    if adoption["digest"] != result["digest"]:
        raise StaleBudgetSuggestion("目标建议依据已变化，请重新预览。")
    return {"digest": result["digest"], "evidence": evidence}, rows


def _breakdown_payload(entries):
    # 原手工和业务日清单没有房间列，保持原 JSON 及重放格式。
    return [
        {field: format(value, ".8f") if field in ("weight", "target_value") and value is not None
         else value.isoformat() if field == "business_date" and value is not None else value
         for field, value in entry.items() if field != "project_room_id" or value is not None}
        for entry in entries
    ]


def _scope_weight_request(project, month, values, supersedes_id, manual, day_adoption, scope_adoptions):
    """原请求可在来源后来更正时重放，规范化时仅比较提交的内容。"""
    day_request = None
    if day_adoption is not None:
        if not isinstance(day_adoption, dict) or day_adoption.keys() != {"basis", "digest"}:
            raise ValidationError("请先预览并采用服务器生成的目标建议。")
        day_request = {"basis": _day_weight_basis(day_adoption["basis"])[0], "digest": day_adoption["digest"]}
    return {
        "values": _budget_value_snapshot(values), "supersedes_id": supersedes_id,
        "manual_breakdowns": _breakdown_payload(_breakdown(project, month, manual, validate_sources=False)),
        "day_weight_suggestion": day_request, "scope_weight_suggestions": scope_adoptions,
    }


@transaction.atomic
def record_monthly_target(*, project_id, period_month, request_key, target_gsv=None, target_settlement=None, target_roi=None,
                          breakdowns=None, day_weight_suggestion=None, scope_weight_suggestions=None,
                          supersedes_id=None, change_reason=None, actor_id=None, split_by_calendar=False):
    """填报月度目标，保留原始输入与分解规则。正式工作台按月内有效自然日均分。"""

    project = _project_lock(project_id)
    month = _day(period_month, "period_month")
    if month.day != 1:
        raise ValidationError("月份须用当月首日表示。")
    key = _required_text(request_key, "request_key", 64)
    reason = _optional(change_reason, "change_reason")
    values = _budget_values(target_gsv, target_settlement, target_roi)
    manual = [] if breakdowns is None else breakdowns
    scope_adoptions = _normalize_scope_adoptions(scope_weight_suggestions)
    scope_request = _scope_weight_request(project, month, values, supersedes_id, manual, day_weight_suggestion, scope_adoptions) if scope_adoptions else None
    prior_request = project.monthly_targets.filter(original_budget_payload__request_key=key).first()
    if split_by_calendar:
        if manual or day_weight_suggestion is not None or scope_adoptions or any(v is None for v in values.values()):
            raise ValidationError("按自然日分解时，请填写 GSV、结款和 ROI 三项目标。")
        # 同键重送返回已经冻结的日期和金额，即使项目期间后来变更。
        if prior_request is not None:
            saved = prior_request.original_budget_payload
            if (saved.get("calendar_rule") != CALENDAR_RULE or saved["values"] != _budget_value_snapshot(values)
                    or prior_request.period_month != month or prior_request.supersedes_id != supersedes_id
                    or prior_request.change_reason != reason):
                raise ValidationError("该提交标识已用于另一份项目月度目标。")
            return prior_request
    if prior_request is not None and "scope_weight_request" in prior_request.original_budget_payload:
        if (prior_request.period_month != month or prior_request.original_budget_payload["scope_weight_request"] != scope_request
                or prior_request.change_reason != reason):
            raise ValidationError("该请求已登记，内容改变须提交新的版本。")
        return prior_request
    _budget_month(project, month)
    entries = _breakdown(project, month, manual)
    if any(entry["target_scope_code"] == TargetBreakdown.Scope.ROOM for entry in entries):
        raise ValidationError("直播间目标须采用已预览的权重建议。")
    adopted, adopted_scopes, generated = None, [], []
    if split_by_calendar:
        first = max(month, project.starts_on)
        last = month.replace(day=monthrange(month.year, month.month)[1])
        last = min(last, project.ends_on or last)
        basis = {"tail_day": last.isoformat(), "day_weights": [
            {"business_date": (first + timedelta(days=offset)).isoformat(), "weight": "1"}
            for offset in range((last - first).days + 1)
        ]}
        result, evidence, generated = _day_weight_result(project, month, values, supersedes_id, basis)
        adopted = {"digest": result["digest"], "evidence": evidence}
    elif day_weight_suggestion is not None:
        adopted, generated = _adopt_day_weight(project, month, values, supersedes_id, day_weight_suggestion)
    for adoption in scope_adoptions:
        scope, rows = _adopt_scope_weight(project, month, values, supersedes_id, adoption)
        adopted_scopes.append(scope)
        generated.extend(rows)
    if generated:
        weighted_keys = {(row["target_scope_code"], row["metric_code"]) for row in generated}
        if any((row["target_scope_code"], row["metric_code"]) in weighted_keys for row in entries):
            raise ValidationError("同一维度、同一指标只能采用权重建议或手工登记。")
        entries = _breakdown(project, month, generated + manual)
    if not any(value is not None for value in values.values()):
        raise ValidationError("请登记至少一项明确的月度目标。")
    if any(values[f"target_{entry['metric_code'].lower()}"] is None for entry in entries if entry["target_value"] is not None):
        raise ValidationError("登记分解值前须提供该指标的月度目标。")
    payload = {"source": "SCOPE_WEIGHT" if adopted_scopes else "DAY_WEIGHT" if adopted else "MANUAL",
               "request_key": key, "supersedes_id": supersedes_id, "values": _budget_value_snapshot(values),
               "breakdowns": _breakdown_payload(entries)}
    if split_by_calendar:
        payload["calendar_rule"] = CALENDAR_RULE
    if adopted:
        payload["day_weight_suggestion"] = adopted
    if adopted_scopes:
        payload["scope_weight_suggestions"] = adopted_scopes
        payload["scope_weight_request"] = scope_request
    if prior_request is not None:
        if prior_request.period_month != month or prior_request.original_budget_payload != payload or prior_request.change_reason != reason:
            raise ValidationError("该请求已登记，内容改变须提交新的版本。")
        return prior_request
    latest = project.monthly_targets.filter(period_month=month).order_by("-revision_no").first()
    if (adopted or adopted_scopes) and (latest.pk if latest else None) != supersedes_id:
        raise StaleBudgetSuggestion("目标版本已更新，请重新查询并预览。")
    if (latest.pk if latest else None) != supersedes_id or (latest is not None and not reason):
        raise ValidationError("更正月度目标时，请指定当前目标版本并填写原因。")
    target = project.monthly_targets.create(
        period_month=month, revision_no=latest.revision_no + 1 if latest else 1, supersedes=latest,
        submitted_on=_today(), original_budget_payload=payload, change_reason=reason,
        decomposition_rule_version=SCOPE_WEIGHT_VERSION if adopted_scopes else DAY_WEIGHT_VERSION if adopted else None,
        created_by_id=actor_id, updated_by_id=actor_id, **values,
    )
    TargetBreakdown.objects.bulk_create([
        TargetBreakdown(monthly_target=target, created_by_id=actor_id, updated_by_id=actor_id, **entry) for entry in entries
    ])
    return target


@transaction.atomic
def confirm_monthly_target(target_id, *, actor_id=None):
    """确认月度目标，重验最新版本采用的权重建议与存储明细。"""

    reference = _get(MonthlyTarget.objects.only("project_id"), "target_id", pk=target_id)
    project = _project_lock(reference.project_id)
    target = _get(project.monthly_targets, "target_id", pk=target_id)
    if target.status_code == CONFIRMED:
        return target
    if target.status_code != ConfirmationStatus.DRAFT or project.monthly_targets.filter(
        period_month=target.period_month, revision_no__gt=target.revision_no,
    ).exists():
        raise ValidationError("仅可确认该月最新的月度目标草稿。")
    lines = list(target.breakdowns.order_by("line_no").values(*BREAKDOWN_FIELDS))
    values = _budget_values(target.target_gsv, target.target_settlement, target.target_roi)
    adopted = target.original_budget_payload.get("day_weight_suggestion")
    if adopted is not None:
        if adopted["evidence"]["project_period"] != _project_period(project):
            raise StaleBudgetSuggestion("项目有效期间已变化，请更正月度目标并重新生成建议。")
        _, generated = _adopt_day_weight(project, target.period_month, values, target.supersedes_id,
                                         {"basis": adopted["evidence"]["basis"], "digest": adopted["digest"]})
        _verify_weighted_breakdowns(project, target.period_month, generated, lines)
    for scope in target.original_budget_payload.get("scope_weight_suggestions", []):
        _, generated = _adopt_scope_weight(project, target.period_month, values, target.supersedes_id,
                                           {"basis": scope["evidence"]["basis"], "digest": scope["digest"]})
        _verify_weighted_breakdowns(project, target.period_month, generated, lines)
    for row in lines:
        if row["target_value"] is not None:
            row["target_value"] = row["target_value"].normalize()
    _breakdown(project, target.period_month, lines)
    return _mark_confirmed(target, actor_id)


def _verify_weighted_breakdowns(project, month, generated, lines):
    """确认时核对冻结建议重算后的同维度、同指标明细。"""
    expected = [{key: row[key] for key in BREAKDOWN_FIELDS} for row in _breakdown(project, month, generated)]
    keys = {(row["target_scope_code"], row["metric_code"]) for row in expected}
    actual = [row for row in lines if (row["target_scope_code"], row["metric_code"]) in keys]
    if actual != expected:
        raise StaleBudgetSuggestion("目标分解与已采用建议不一致，请更正月度目标。")
