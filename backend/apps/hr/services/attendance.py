"""录入、确认和查询月度出勤输入，保留原始证据及更正链。"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import IntegrityError, transaction
from django.db.models import Exists, Max, OuterRef, Prefetch
from django.utils import timezone

from apps.hr.attendance_models import AttendanceEvidence, AttendanceMonth
from apps.hr.models import Assignment, Employee, Employment, RecordStatus
from .attendance_ownership import month_department
from apps.pm.models import LiveParticipant, Project
from apps.pm.services.live_fact_versions import with_current_live_participants


SOURCE_KEYS = ("source_system_code", "source_record_key", "source_version_key", "source_line_key")
MANUAL_SOURCES = {"MANUAL", "IMPORT"}
LIVE_EVIDENCE_PAGE_SIZE = 50
LIVE_EVIDENCE_RELATIONS = ("session__project_version", "session__project_room__room", "member")
LIVE_EVIDENCE_REVIEW = "出勤采用的实播场次或参与段已更正，请重新选择当前确认的实播证据。"


class AttendanceLiveEvidenceError(ValidationError):
    """只在新采用或确认草稿时拒绝过时的物理实播引用。"""

    def __init__(self, participant_id=None):
        super().__init__(LIVE_EVIDENCE_REVIEW, code="attendance_live_evidence_changed")
        self.participant_id = participant_id


@dataclass(frozen=True, slots=True)
class AttendanceSource:
    """调用方保存并重用原始来源标识，修订提供新版本。"""

    system_code: str
    record_key: str
    version_key: str
    line_key: str = "ROOT"
    reference: str | None = None
    file_id: int | None = None


@dataclass(frozen=True, slots=True)
class AttendanceEvidenceInput:
    """来源时段与显式确认计薪单位分别提供。"""

    business_date: date
    source: AttendanceSource
    live_participant_id: int | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_seconds: int | None = None
    credited_units: Decimal | str | int | None = None
    conversion_rule_snapshot: str | None = None


def _id(value, field):
    if type(value) is not int or value <= 0:
        raise ValidationError({field: "记录标识不合法。"})
    return value


def _month(value):
    if type(value) is not date or value.day != 1:
        raise ValidationError({"period_month": "核算月须为当月第一天。"})
    return value


def _text(value, field, maximum=None):
    if not isinstance(value, str) or not value.strip() or (maximum and len(value.strip()) > maximum):
        raise ValidationError({field: "请填写符合长度要求的非空文本。"})
    return value.strip()


def _optional_text(value, field, maximum=None):
    return None if value is None else _text(value, field, maximum)


def _source(value, *, month=False):
    if not isinstance(value, AttendanceSource):
        raise ValidationError({"source": "请提供来源系统、记录、版本及来源行。"})
    system_code = _text(value.system_code, "source_system_code", 32)
    allowed = MANUAL_SOURCES | {"FEISHU_SIM"}
    if not month:
        allowed |= {"PM", "HR", "FINANCE"}
    if system_code not in allowed:
        raise ValidationError({"source_system_code": "该来源系统不适用于此出勤记录。"})
    return {
        "source_system_code": system_code,
        "source_record_key": _text(value.record_key, "source_record_key", 128),
        "source_version_key": _text(value.version_key, "source_version_key", 64),
        "source_line_key": _text(value.line_key, "source_line_key", 64),
        "source_reference": _optional_text(value.reference, "source_reference", 255),
        "source_file_id": _id(value.file_id, "source_file_id") if value.file_id is not None else None,
    }


def _units(value, field, *, signed=False):
    """出勤单位保留三位小数精度，明确区分缺失和零。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        raise ValidationError({field: "请使用十进制字符串、整数或 Decimal。"})
    try:
        units = Decimal(value)
        DecimalValidator(8, 3)(units)
    except (InvalidOperation, ValidationError) as exc:
        raise ValidationError({field: "计薪单位数值无效或超出精度。"}) from exc
    if not signed and units < 0:
        raise ValidationError({field: "出勤汇总单位不能为负。"})
    return units


def _employment(employee_id, employment_id, period_month):
    """核对已确认任用与核算月交集，离职日仍在任用期间。"""
    employments = Employment.objects.filter(
        pk=_id(employment_id, "employment_id"), status_code=RecordStatus.CONFIRMED,
    )
    if employee_id is not None:
        employments = employments.filter(employee_id=employee_id)
    employment = employments.first()
    last_day = period_month.replace(day=monthrange(period_month.year, period_month.month)[1])
    if employment is None or employment.hired_on > last_day or (
        employment.left_on is not None and employment.left_on < period_month
    ):
        raise ValidationError({"employment_id": "请选择该员工在核算月内的已确认任用。"})
    return employment


def _check_day(day, period_month, employment):
    if type(day) is not date or day.replace(day=1) != period_month:
        raise ValidationError({"business_date": "依据业务日须位于核算月内。"})
    if employment is not None and (
        day < employment.hired_on or (employment.left_on is not None and day > employment.left_on)
    ):
        raise ValidationError({"business_date": "依据业务日不在所选任用期间内。"})


def _confirmed_live_participants(employee_id):
    return with_current_live_participants(LiveParticipant.objects.filter(
        employee_id=employee_id, left_at__isnull=False, duration_seconds__isnull=False,
    ))


def attendance_live_project_ids(attendance_ids):
    """工资等调用方在取得员工锁之前，合并需锁定的项目。"""
    return set(AttendanceEvidence.objects.filter(
        attendance_month_id__in=attendance_ids, live_participant_id__isnull=False,
    ).values_list("live_participant__session__project_room__project_id", flat=True))


def _lock_live_projects(project_ids):
    if project_ids:
        list(Project.objects.select_for_update().filter(pk__in=project_ids).order_by("pk").values_list("pk", flat=True))


def _stale_live_evidence():
    # 冻结的业务日和时段也须与物理引用一致，手工依据不受实播换版影响。
    source = _confirmed_live_participants(OuterRef("attendance_month__employee_id")).filter(
        pk=OuterRef("live_participant_id"), session__business_date=OuterRef("business_date"),
        joined_at=OuterRef("started_at"), left_at=OuterRef("ended_at"), duration_seconds=OuterRef("duration_seconds"),
    )
    return AttendanceEvidence.objects.filter(live_participant_id__isnull=False).filter(~Exists(source))


def attendance_live_evidence_needs_review(attendance_id_field):
    """构造按出勤物理版本检查实播证据的查询表达式。"""
    return Exists(_stale_live_evidence().filter(attendance_month_id=OuterRef(attendance_id_field)))


def stale_attendance_live_participant_ids(attendance_id):
    return list(_stale_live_evidence().filter(attendance_month_id=attendance_id).values_list("live_participant_id", flat=True))


def stale_attendance_ids(attendance_ids):
    return set(_stale_live_evidence().filter(attendance_month_id__in=attendance_ids).values_list("attendance_month_id", flat=True))


def assert_attendance_live_evidence_current(record):
    """校验将被新确认或采用的实播证据，历史记录读取不调用。"""
    if _stale_live_evidence().filter(attendance_month=record).exists():
        raise AttendanceLiveEvidenceError()


def _original_times(item, employee_id, frozen):
    if item.live_participant_id is None:
        return item.started_at, item.ended_at, item.duration_seconds
    participant_id = _id(item.live_participant_id, "live_participant_id")
    if frozen is not None and frozen.live_participant_id == participant_id:
        original = (frozen.started_at, frozen.ended_at, frozen.duration_seconds)
        business_date = frozen.business_date
    else:
        participant = _confirmed_live_participants(employee_id).select_related("session").filter(pk=participant_id).first()
        if participant is None:
            if LiveParticipant.objects.filter(pk=participant_id, employee_id=employee_id).exists():
                raise AttendanceLiveEvidenceError(participant_id)
            raise ValidationError({"live_participant_id": "请选择该员工已确认的实际直播参与段。"})
        original = (participant.joined_at, participant.left_at, participant.duration_seconds)
        business_date = participant.session.business_date
    supplied = (item.started_at, item.ended_at, item.duration_seconds)
    if item.business_date != business_date or any(
        value is not None and value != snapshot for value, snapshot in zip(supplied, original)
    ):
        raise ValidationError({"live_participant_id": "直播依据的归属日、时段和时长须与原始事实一致。"})
    return original


def _evidence_data(items, *, employee_id, period_month, employment=None, frozen=()):
    """保存真实时段，计薪单位只来自录入或导入的确认值。"""
    if not isinstance(items, (list, tuple)):
        raise ValidationError({"evidence": "依据须以明细列表提交。"})
    snapshots = []
    seen_sources = set()
    seen_participants = set()
    for index, item in enumerate(items):
        if not isinstance(item, AttendanceEvidenceInput):
            raise ValidationError({"evidence": "依据明细格式不合法。"})
        _check_day(item.business_date, period_month, employment)
        source = _source(item.source)
        source_key = tuple(source[key] for key in SOURCE_KEYS)
        if source_key in seen_sources:
            raise ValidationError({"evidence": "同一出勤版本中存在重复来源行。"})
        seen_sources.add(source_key)
        participant_id = item.live_participant_id
        if participant_id is not None:
            _id(participant_id, "live_participant_id")
            if participant_id in seen_participants:
                raise ValidationError({"live_participant_id": "同一出勤版本不能重复引用同一直播参与段。"})
            seen_participants.add(participant_id)
        if source["source_system_code"] == "PM" and participant_id is None:
            raise ValidationError({"live_participant_id": "PM 来源须关联实际直播参与段。"})
        started_at, ended_at, duration_seconds = _original_times(
            item, employee_id, frozen[index] if index < len(frozen) else None
        )
        if any(value is not None and (not isinstance(value, datetime) or timezone.is_naive(value))
               for value in (started_at, ended_at)):
            raise ValidationError({"started_at": "原始时刻须包含时区。"})
        if started_at is not None and ended_at is not None and ended_at <= started_at:
            raise ValidationError({"ended_at": "结束时刻须晚于开始时刻。"})
        if duration_seconds is not None and (type(duration_seconds) is not int or duration_seconds < 0):
            raise ValidationError({"duration_seconds": "原始时长须为非负整数秒。"})
        units = _units(item.credited_units, "credited_units", signed=True)
        reason = _optional_text(item.conversion_rule_snapshot, "conversion_rule_snapshot")
        if units is not None and (reason is None or (units < 0 and item.source.system_code not in MANUAL_SOURCES)):
            raise ValidationError({"conversion_rule_snapshot": "已录入计薪单位须说明依据，负数仅用于人工调整。"})
        snapshots.append({
            **source,
            "line_no": index + 1,
            "business_date": item.business_date,
            "live_participant_id": participant_id,
            "started_at": started_at,
            "ended_at": ended_at,
            "duration_seconds": duration_seconds,
            "credited_units": units,
            "conversion_rule_snapshot": reason,
        })
    return snapshots


def _assert_replay(record, values, supersedes_id, snapshots, saved_evidence):
    """相同来源版本只有内容完全相符时才视为重送。"""
    same_record = record.supersedes_id == supersedes_id and all(
        getattr(record, key) == value for key, value in values.items()
    )
    same_lines = len(saved_evidence) == len(snapshots) and all(
        all(getattr(saved, key) == value for key, value in snapshot.items())
        for saved, snapshot in zip(saved_evidence, snapshots)
    )
    if not same_record or not same_lines:
        raise ValidationError({"source_version_key": "该来源版本已登记，内容更正须使用新版本。"})


def _previous_version(month_records, employment_id, supersedes_id, reason):
    heads = month_records.filter(revisions__isnull=True)
    previous = heads.filter(employment_id=employment_id).first()
    if previous is None and employment_id is not None and supersedes_id is not None:
        # 未分配任用的待补齐记录可以经显式更正确认归属。
        previous = heads.filter(pk=supersedes_id, employment__isnull=True, status_code=RecordStatus.INCOMPLETE).first()
    if (previous.pk if previous else None) != supersedes_id:
        raise ValidationError({"supersedes_id": "请引用同一核算月和任用的最新出勤版本。"})
    if previous is not None and previous.status_code == RecordStatus.CONFIRMED and reason is None:
        raise ValidationError({"adjustment_reason": "更正已确认出勤时须填写原因。"})
    return previous


def _confirm(record, actor_id):
    if record.status_code == RecordStatus.CONFIRMED:
        return record
    if (
        record.status_code != RecordStatus.DRAFT or record.revisions.exists()
        or record.employment_id is None or record.unit_code == AttendanceMonth.Unit.UNRESOLVED
        or record.required_units is None or record.credited_units is None
    ):
        raise ValidationError({"attendance_month_id": "请选择资料齐全且尚未替代的出勤版本。"})
    employment = _employment(record.employee_id, record.employment_id, record.period_month)
    for day in record.evidence.values_list("business_date", flat=True):
        _check_day(day, record.period_month, employment)
    assert_attendance_live_evidence_current(record)
    record.status_code = RecordStatus.CONFIRMED
    record.confirmed_at = timezone.now()
    record.confirmed_by_id = actor_id
    record.updated_by_id = actor_id
    record.save(update_fields=["status_code", "confirmed_at", "confirmed_by", "updated_by", "updated_at"])
    return record


def _prepare_attendance_month(
    *, employee_id, period_month, source, employment_id=None, required_units=None, credited_units=None,
    unit_code=AttendanceMonth.Unit.UNRESOLVED, rest_units=None, evidence=(), supersedes_id=None,
    adjustment_reason=None, remark=None, actor_id=None, lock_employee=False,
):
    """校验来源、任用及版本并生成待保存对象；预检调用时仅执行查询。"""
    period_month = _month(period_month)
    employee_id = _id(employee_id, "employee_id")
    if employment_id is not None:
        _id(employment_id, "employment_id")
    if supersedes_id is not None:
        _id(supersedes_id, "supersedes_id")
    if unit_code not in AttendanceMonth.Unit.values:
        raise ValidationError("出勤单位不合法。")
    employees = Employee.objects.select_for_update() if lock_employee else Employee.objects.all()
    if not employees.filter(pk=employee_id).exists():
        raise ValidationError({"employee_id": "员工不存在。"})
    # 同一员工的任用变更和出勤修订共享员工行锁。
    values = {
        **_source(source, month=True),
        "employee_id": employee_id,
        "employment_id": employment_id,
        "period_month": period_month,
        "unit_code": unit_code,
        "required_units": _units(required_units, "required_units"),
        "credited_units": _units(credited_units, "credited_units"),
        "rest_units": _units(rest_units, "rest_units"),
        "adjustment_reason": _optional_text(adjustment_reason, "adjustment_reason"),
        "remark": _optional_text(remark, "remark"),
    }
    identity = AttendanceMonth.objects.filter(**{key: values[key] for key in SOURCE_KEYS})
    existing = identity.first()
    saved_evidence = list(existing.evidence.all()) if existing is not None else []
    employment = None
    if existing is None and employment_id is not None:
        employment = _employment(employee_id, employment_id, period_month)
    snapshots = _evidence_data(
        evidence, employee_id=employee_id, period_month=period_month, employment=employment, frozen=saved_evidence
    )
    if existing is not None:
        _assert_replay(existing, values, supersedes_id, snapshots, saved_evidence)
        return existing, snapshots, identity, True

    month_records = AttendanceMonth.objects.filter(employee_id=employee_id, period_month=period_month)
    previous = _previous_version(month_records, employment_id, supersedes_id, values["adjustment_reason"])
    last_revision = month_records.aggregate(last=Max("revision_no"))["last"] or 0
    complete = (
        employment is not None and unit_code != AttendanceMonth.Unit.UNRESOLVED
        and values["required_units"] is not None and values["credited_units"] is not None
    )
    record = AttendanceMonth(
        **values,
        department_id=month_department(Assignment, employment, period_month),
        revision_no=last_revision + 1,
        supersedes=previous,
        status_code=RecordStatus.DRAFT if complete else RecordStatus.INCOMPLETE,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    record.full_clean(validate_constraints=False)
    return record, snapshots, identity, False


@transaction.atomic
def record_attendance_month(
    *, employee_id, period_month, source, employment_id=None, required_units=None, credited_units=None,
    unit_code=AttendanceMonth.Unit.UNRESOLVED, rest_units=None, evidence=(), supersedes_id=None,
    adjustment_reason=None, remark=None, confirm=False, actor_id=None,
):
    """记录明确输入；资料缺项保留待补齐，更正另存一版并保留原依据。"""
    if type(confirm) is not bool:
        raise ValidationError("出勤确认参数不合法。")
    # PM 修订确认和 HR 证据新采用在项目行上串行，之后才取得员工锁。
    participant_ids = {
        item.live_participant_id for item in evidence
        if isinstance(item, AttendanceEvidenceInput) and type(item.live_participant_id) is int and item.live_participant_id > 0
    } if isinstance(evidence, (list, tuple)) else set()
    if participant_ids:
        _lock_live_projects(set(LiveParticipant.objects.filter(pk__in=participant_ids).values_list(
            "session__project_room__project_id", flat=True,
        )))
    record, snapshots, identity, replayed = _prepare_attendance_month(
        employee_id=employee_id, period_month=period_month, source=source, employment_id=employment_id,
        required_units=required_units, credited_units=credited_units, unit_code=unit_code, rest_units=rest_units,
        evidence=evidence, supersedes_id=supersedes_id, adjustment_reason=adjustment_reason, remark=remark,
        actor_id=actor_id, lock_employee=True,
    )
    if replayed:
        return _confirm(record, actor_id) if confirm else record
    try:
        with transaction.atomic():
            record.save(force_insert=True)
    except IntegrityError as exc:
        if identity.exists():
            raise ValidationError({"source_version_key": "该来源版本已登记，内容更正须使用新版本。"}) from exc
        raise
    for snapshot in snapshots:
        line = AttendanceEvidence(attendance_month=record, created_by_id=actor_id, updated_by_id=actor_id, **snapshot)
        line.full_clean()
        line.save(force_insert=True)
    return _confirm(record, actor_id) if confirm else record


@transaction.atomic
def confirm_attendance_month(attendance_month_id, *, actor_id=None):
    """确认现有资料齐全的版本，重复确认返回原结果。"""
    record_id = _id(attendance_month_id, "attendance_month_id")
    employee_id = AttendanceMonth.objects.filter(pk=record_id).values_list("employee_id", flat=True).first()
    if employee_id is None:
        raise ValidationError({"attendance_month_id": "出勤版本不存在。"})
    _lock_live_projects(attendance_live_project_ids([record_id]))
    Employee.objects.select_for_update().get(pk=employee_id)
    return _confirm(AttendanceMonth.objects.get(pk=record_id), actor_id)


def list_attendance_months(*, period_month, employee_id=None, employment_id=None):
    """查询当月输入和版本历史，按任用过滤时保留各自证据。"""
    queryset = AttendanceMonth.objects.filter(period_month=_month(period_month))
    if employee_id is not None:
        queryset = queryset.filter(employee_id=_id(employee_id, "employee_id"))
    if employment_id is not None:
        queryset = queryset.filter(employment_id=_id(employment_id, "employment_id"))
    return queryset.select_related("employee", "employment").prefetch_related("evidence").order_by(
        "employee_id", "-revision_no"
    )


def list_attendance_live_evidence(*, period_month, employment_id, cursor=None):
    """按任用及业务归属日列出可采用的确认实播，游标为上一页最后一个参与段标识。"""
    period_month = _month(period_month)
    employment = _employment(None, employment_id, period_month)
    first_day = max(period_month, employment.hired_on)
    last_day = period_month.replace(day=monthrange(period_month.year, period_month.month)[1])
    if employment.left_on is not None:
        last_day = min(last_day, employment.left_on)
    rows = _confirmed_live_participants(employment.employee_id).filter(
        session__business_date__range=(first_day, last_day),
    )
    if cursor is not None:
        rows = rows.filter(pk__gt=_id(cursor, "cursor"))
    # 先按员工、任用有效业务日过滤，再取一条额外记录判断是否还有下一页。
    window = list(rows.select_related(*LIVE_EVIDENCE_RELATIONS).order_by("pk")[:LIVE_EVIDENCE_PAGE_SIZE + 1])
    items = window[:LIVE_EVIDENCE_PAGE_SIZE]
    return items, items[-1].pk if len(window) > LIVE_EVIDENCE_PAGE_SIZE else None


def get_attendance_evidence_version(attendance_month_id):
    """查询指定出勤版本及冻结证据，包含已被更正替代的历史。"""
    lines = AttendanceEvidence.objects.select_related(*(f"live_participant__{relation}" for relation in LIVE_EVIDENCE_RELATIONS))
    return AttendanceMonth.objects.prefetch_related(Prefetch("evidence", queryset=lines)).filter(
        pk=_id(attendance_month_id, "attendance_month_id"),
    ).first()
