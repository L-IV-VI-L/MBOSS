"""解析计划时段内单一已确认任用及连续任职段，并生成供复核的来源摘要。"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import zip_longest
import json

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from apps.hr.models import Assignment, Employee, Employment, RecordStatus
from apps.pm.services.operations import ROOM_ROLE_NAMES


BLOCKED_CODES = {"EMPLOYMENT_NOT_COVERED", "EMPLOYMENT_MULTIPLE", "ASSIGNMENT_NOT_COVERED", "ASSIGNMENT_MULTIPLE"}
ASSIGNMENT_IDENTITY = (
    "assignment_id", "assignment_valid_from", "department_id", "department_name", "position_id", "position_name",
    "employment_type_code",
)


class StaffingReviewError(ValidationError):
    """返回已重新核对的人员来源，以便经办人补正计划或确认新来源。"""

    def __init__(self, staffing_review):
        self.staffing_review = staffing_review
        super().__init__({"participants": "班次人员任用或任职需要重新核对。"})


@dataclass(frozen=True)
class StaffingScope:
    """冻结摘要绑定具体品牌直播间、计划时间、班次基线和所选参与人。"""

    project_room_id: int
    start: datetime
    end: datetime
    rows: list
    shift_id: int | None = None
    base_revision_no: int = 0

    def days(self):
        zone = timezone.get_default_timezone()
        first = self.start.astimezone(zone).date()
        last = (self.end.astimezone(UTC) - timedelta(microseconds=1)).astimezone(zone).date()
        return first, last


def lock_schedule_employees(employee_ids):
    """项目锁之后按员工主键顺序锁定，与 HR 任用写入串行。"""
    employee_ids = set(employee_ids)
    locked = Employee.objects.select_for_update().filter(pk__in=employee_ids).order_by("pk")
    if set(locked.values_list("pk", flat=True)) != employee_ids:
        raise ValidationError({"participants": "所选员工不存在。"})


def load_staffing_sources(scopes):
    """批量读取覆盖候选窗口的已确认资料，班次分别匹配自己的实际计划时段。"""
    employments, assignments = defaultdict(list), defaultdict(list)
    if not scopes:
        return {}, employments, assignments
    bounds = [scope.days() for scope in scopes]
    earliest = min(first for first, _ in bounds)
    latest = max(last for _, last in bounds)
    people = {row["employee_id"] for scope in scopes for row in scope.rows}
    names = dict(Employee.objects.filter(pk__in=people).values_list("pk", "full_name"))
    appointments = Employment.objects.filter(
        employee_id__in=people, hired_on__lte=latest, status_code=RecordStatus.CONFIRMED,
    ).filter(Q(left_on__isnull=True) | Q(left_on__gte=earliest))
    for row in appointments:
        employments[row.employee_id].append(row)
    job_periods = Assignment.objects.filter(
        employment__in=appointments, valid_from__lte=latest, status_code=RecordStatus.CONFIRMED,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=earliest))
    for row in job_periods:
        assignments[row.employment_id].append(row)
    return names, employments, assignments


def _identity(row, name):
    return {
        "employee_id": row["employee_id"], "employee_name": name, "member_id": row["member_id"],
        "role_code": row["role_code"], "role_name": ROOM_ROLE_NAMES.get(row["role_code"], row["role_code"]),
    }


def _assignment_source(job):
    return {
        "assignment_id": job.pk, "assignment_valid_from": job.valid_from.isoformat(),
        "assignment_valid_to": job.valid_to.isoformat() if job.valid_to else None,
        "department_id": job.department_id, "department_name": job.department_name_snapshot,
        "position_id": job.position_id, "position_name": job.position_name, "employment_type_code": job.employment_type_code,
    }


def _appointment_source(employee_id, first, last, employments, assignments):
    # 离职日仍在职。即便两次任用在日历上相接，也须分别处理，不能视为同一任用。
    appointments = [row for row in employments[employee_id]
                    if row.hired_on <= last and (row.left_on is None or row.left_on >= first)]
    if len(appointments) > 1:
        return None, "EMPLOYMENT_MULTIPLE"
    appointment = appointments[0] if appointments else None
    if appointment is None or appointment.hired_on > first or (appointment.left_on is not None and appointment.left_on < last):
        return None, "EMPLOYMENT_NOT_COVERED"
    jobs = sorted((row for row in assignments[appointment.pk]
                   if row.valid_from <= last and (row.valid_to is None or row.valid_to > first)),
                  key=lambda row: (row.valid_from, row.pk))
    if not jobs or jobs[0].valid_from > first:
        return None, "ASSIGNMENT_NOT_COVERED"
    # 同任用内已确认的调岗可横跨午夜。左闭右开期间必须恰好相接，缺日或重叠都需要先核对。
    for prior, following in zip(jobs, jobs[1:]):
        if prior.valid_to is None or prior.valid_to > following.valid_from:
            return None, "ASSIGNMENT_MULTIPLE"
        if prior.valid_to < following.valid_from:
            return None, "ASSIGNMENT_NOT_COVERED"
    final_day = jobs[-1].valid_to
    if final_day is not None and final_day <= last:
        return None, "ASSIGNMENT_NOT_COVERED"
    job_sources = [_assignment_source(job) for job in jobs]
    proof = {
        "employment_id": appointment.pk, "employment_hired_on": appointment.hired_on.isoformat(),
        "employment_left_on": appointment.left_on.isoformat() if appointment.left_on else None,
        **job_sources[0],
    }
    if len(job_sources) > 1:
        proof["assignments"] = job_sources
    return proof, None


def _change_issue(previous, source, first):
    if previous is None:
        return "LEGACY_BASELINE_MISSING", first.isoformat()
    if any(previous.get(key) != source[key] for key in ("employment_id", "employment_hired_on")):
        return "EMPLOYMENT_CHANGED", source["employment_hired_on"]
    # 班次后的结束边界可变化。覆盖当次计划的段数及各段身份和业务快照仍须一致。
    for old, new in zip_longest(previous.get("assignments", [previous]), source.get("assignments", [source])):
        if old is None or new is None or any(old.get(key) != new[key] for key in ASSIGNMENT_IDENTITY):
            return "ASSIGNMENT_CHANGED", (new or old)["assignment_valid_from"]
    return None, None


def _fingerprint(scope, participants):
    sources = [{key: value for key, value in row.items() if key not in {"employee_name", "role_name"}} for row in participants]
    packed = [scope.shift_id, scope.base_revision_no, scope.project_room_id,
              scope.start.astimezone(UTC).isoformat(), scope.end.astimezone(UTC).isoformat(), sources]
    return sha256(json.dumps(packed, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def check_staffing(scope, baseline, retained_employee_ids, sources):
    """区分已对齐、可明确复核的变动和缺乏完整覆盖的阻断。"""
    names, employments, assignments = sources
    first, last = scope.days()
    previous = {row["employee_id"]: row for row in (baseline or {}).get("participants", [])}
    participants, issues = [], []
    for row in scope.rows:
        employee_id = row["employee_id"]
        identity = _identity(row, names.get(employee_id))
        source, problem = _appointment_source(employee_id, first, last, employments, assignments)
        effective_on = first.isoformat()
        if source:
            participants.append({**identity, **source})
            if employee_id in retained_employee_ids:
                problem, effective_on = _change_issue(previous.get(employee_id), source, first)
        if problem:
            issues.append({**identity, "code": problem, "effective_on": effective_on})
    blocked = any(issue["code"] in BLOCKED_CODES for issue in issues)
    return {
        "status_code": "BLOCKED" if blocked else "REVIEW_REQUIRED" if issues else "CLEAR",
        "fingerprint": None if blocked else _fingerprint(scope, participants), "issues": issues, "participants": participants,
    }


def freeze_staffing(review, *, mode, reason, reviewed_at):
    """仅将实际采用的 HR 来源和本次经办证据写入班次历史。"""
    return {
        "mode": mode, "fingerprint": review["fingerprint"], "reason": reason, "reviewed_at": reviewed_at.isoformat(),
        "participants": review["participants"],
    }
