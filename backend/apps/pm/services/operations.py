"""项目人员、实播与月度指标的事务操作。"""

from calendar import monthrange
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
import json

from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import DecimalValidator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.utils import timezone
from kit import money

from apps.hr.models import Employee
from apps.pm.models import (
    ConfirmationStatus,
    LiveParticipant,
    LiveSession,
    MonthlyMetric,
    Project,
    ProjectMember,
    ProjectRoom,
    ProjectVersion,
    Shift,
)
from apps.pm.services.live_fact_versions import with_current_live_participants, with_current_live_sessions
from apps.pm.services.member_limits import check_project_capacity


ROOM_ROLE_NAMES = {
    "HOST": "主播",
    "CONTROL": "场控",
    "CONTENT": "内容",
    "OPERATOR": "运营",
    "PM": "PM",
}
ASSIGNABLE_ROOM_ROLES = {code: name for code, name in ROOM_ROLE_NAMES.items() if code != "PM"}
MANAGEMENT_ROLE_NAMES = {
    "PROJECT_MANAGER": "项目经理",
    "MANAGER": "部门经理",
    "GENERAL_MANAGER": "总经理",
    "DEPUTY_GENERAL_MANAGER": "副总经理",
}


def _get(query, field, **criteria):
    """将不存在的业务引用统一转换为可回显的字段错误。"""
    try:
        return query.get(**criteria)
    except ObjectDoesNotExist as exc:
        raise ValidationError({field: "记录不存在或不属于当前业务范围。"}) from exc


def _required_text(value, field, maximum):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ValidationError({field: f"请填写不超过 {maximum} 字的非空值。"})
    return value.strip()


def _decimal(value, field, digits, places):
    """保留确认数值及其精度，区分缺失与明确的零。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        raise ValidationError({field: "数值请使用十进制字符串、整数或 Decimal。"})
    try:
        result = Decimal(value)
        DecimalValidator(digits, places)(result)
    except (InvalidOperation, ValidationError) as exc:
        raise ValidationError({field: "数值无效或超出允许精度。"}) from exc
    return result


def _validate_dates(start, end):
    if type(start) is not date or (end is not None and (type(end) is not date or end <= start)):
        raise ValidationError({"valid_to": "生效区间必须使用日期，截止日期须晚于起始日期。"})


def _validate_times(start, end, end_field):
    if not isinstance(start, datetime) or timezone.is_naive(start):
        raise ValidationError({end_field: "开始时刻须包含时区。"})
    if end is not None and (
        not isinstance(end, datetime) or timezone.is_naive(end) or end <= start
    ):
        raise ValidationError({end_field: "结束时刻须包含时区且晚于开始时刻。"})


def _validate_day_scope(start, end, valid_from, valid_to, field):
    if start < valid_from or (valid_to is not None and (start >= valid_to or end is None or end > valid_to)):
        raise ValidationError({field: "所选生效期间不在该关系的有效范围内。"})


def _validate_time_scope(start, end, valid_from, valid_to, field):
    zone = timezone.get_default_timezone()
    earliest = datetime.combine(valid_from, time.min, tzinfo=zone)
    latest = datetime.combine(valid_to, time.min, tzinfo=zone) if valid_to is not None else None
    if start < earliest or (latest is not None and (start >= latest or (end is not None and end > latest))):
        raise ValidationError({field: "记录时段不在该关系的有效范围内。"})


def _project_lock(project_id):
    """同一品牌的人员与实播写入共用项目父锁，批处理也先办理当天已到期的转部门。"""
    project = _get(Project.objects.select_for_update(), "project_id", pk=project_id)
    from .department_transfers import Status, apply_project_due
    if project.department_transfers.filter(status_code=Status.APPROVED,effective_on__lte=timezone.localdate()).exists():
        apply_project_due(project.pk)
        project.refresh_from_db()
    return project


def _locked_room(project_room_id):
    relation = _get(ProjectRoom.objects.only("project_id"), "project_room_id", pk=project_room_id)
    project = _project_lock(relation.project_id)
    return _get(ProjectRoom.objects.select_for_update(), "project_room_id", pk=project_room_id, project=project)


def _locked_session(session_id):
    reference = _get(LiveSession.objects.select_related("project_room"), "session_id", pk=session_id)
    _project_lock(reference.project_room.project_id)
    return _get(LiveSession.objects.select_related("project_room", "project_version"), "session_id", pk=session_id)


def _mark_confirmed(record, actor_id, fields=()):
    record.status_code = ConfirmationStatus.CONFIRMED
    record.confirmed_at = timezone.now()
    record.confirmed_by_id = actor_id
    record.updated_by_id = actor_id
    record.save(update_fields=(
        *fields, "status_code", "confirmed_at", "confirmed_by", "updated_by", "updated_at",
    ))
    return record


@transaction.atomic
def record_project_member(
    *, project_id, employee_id, role_code, valid_from, project_room_id=None, valid_to=None, actor_id=None,
):
    """确认项目层管理角色或实际直播间角色，允许同一人在不同房间承担同名角色。"""
    _validate_dates(valid_from, valid_to)
    project = _project_lock(project_id)
    _get(Employee.objects.select_for_update(), "employee_id", pk=employee_id)
    role_names = MANAGEMENT_ROLE_NAMES if project_room_id is None else ROOM_ROLE_NAMES
    role_code = _required_text(role_code, "role_code", 32)
    if role_code not in role_names:
        raise ValidationError({"role_code": "业务角色须与项目层管理范围或直播间范围匹配。"})
    if role_code == "PROJECT_MANAGER" and valid_to is None and project.ends_on is not None:
        valid_to = project.ends_on + timedelta(days=1)
        _validate_dates(valid_from, valid_to)
    if valid_from < project.starts_on:
        raise ValidationError({"valid_from": "成员起始日期不在项目期间内。"})
    if project.ends_on is not None and (valid_to is None or valid_to - timedelta(days=1) > project.ends_on):
        raise ValidationError({"valid_to": "项目已经有结束日期，成员区间须落在项目期间内。"})
    if project_room_id is not None:
        room = _get(
            ProjectRoom.objects.select_for_update(),
            "project_room_id",
            pk=project_room_id,
            project=project,
            status_code=ConfirmationStatus.CONFIRMED,
        )
        _validate_day_scope(valid_from, valid_to, room.valid_from, room.valid_to, "project_room_id")

    relations = ProjectMember.objects.filter(
        project=project, employee_id=employee_id, role_code=role_code, project_room_id=project_room_id,
    )
    current = relations.filter(valid_from=valid_from).first()
    if current is not None:
        if current.valid_to == valid_to and current.status_code == ConfirmationStatus.CONFIRMED:
            return current
        raise ValidationError({"valid_from": "同一范围已有相同起始日期的人员角色关系。"})
    if project_room_id is not None and role_code not in ASSIGNABLE_ROOM_ROLES:
        raise ValidationError("PM 是品牌项目的负责人，请从项目人员名单调整。")
    if role_code == "PROJECT_MANAGER":
        if project.status_code != Project.Status.ONGOING:
            raise ValidationError("已结束的项目不能新增项目经理任期。")
        from .management_team import check_manager
        check_manager(project, employee_id, valid_from, valid_to)
    overlaps = relations.filter(status_code=ConfirmationStatus.CONFIRMED).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=valid_from)
    )
    if valid_to is not None:
        overlaps = overlaps.filter(valid_from__lt=valid_to)
    if overlaps.exists():
        raise ValidationError({"valid_from": "同一范围的人员角色生效期间发生重叠。"})

    check_project_capacity([employee_id], project.pk, valid_from, valid_to)
    return ProjectMember.objects.create(
        project=project,
        project_room_id=project_room_id,
        employee_id=employee_id,
        role_code=role_code,
        role_name_snapshot=role_names[role_code],
        valid_from=valid_from,
        valid_to=valid_to,
        status_code=ConfirmationStatus.CONFIRMED,
        confirmed_by_id=actor_id,
        confirmed_at=timezone.now(),
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )


def _session_bounds(room, start, end):
    if room.status_code != ConfirmationStatus.CONFIRMED:
        raise ValidationError({"project_room_id": "项目直播间关联须已确认。"})
    _validate_times(start, end, "actual_end_at")
    _validate_time_scope(start, end, room.valid_from, room.valid_to, "project_room_id")


def _elapsed_seconds(start, end):
    elapsed = end - start
    return elapsed.days * 86400 + elapsed.seconds


def _project_version_at(project_id, moment):
    """实播以实际开始时刻定位项目归属版本。"""
    versions = ProjectVersion.timeline.filter(project_id=project_id, effective_from_at__lte=moment).filter(
        Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=moment),
    )
    matches = list(versions[:2])
    if len(matches) != 1:
        raise ValidationError({"actual_start_at": "实播开始时刻须对应一版有效项目归属。"})
    return matches[0]


def _current_session(session):
    return with_current_live_sessions(LiveSession.objects.filter(pk=session.pk)).exists()


def _discard_unconfirmed_revision(record):
    """删除未采用的更正草稿，允许经办人按原确认版本重填。"""
    if not record.supersedes_id or record.status_code != ConfirmationStatus.DRAFT:
        raise ValidationError("只可撤销未确认的实播更正草稿。")
    if record.__class__.objects.filter(supersedes=record).exists():
        raise ValidationError("该草稿已被后续更正引用。")
    try:
        record.delete()
    except ProtectedError as exc:
        raise ValidationError("该草稿存在关联记录，须先复核关联来源。") from exc


@transaction.atomic
def discard_live_session_revision(session_id):
    _discard_unconfirmed_revision(_locked_session(session_id))


@transaction.atomic
def discard_live_participant_revision(participant_id):
    reference = _get(LiveParticipant.objects.only("session_id"), "participant_id", pk=participant_id)
    session = _locked_session(reference.session_id)
    _discard_unconfirmed_revision(_get(session.participants, "participant_id", pk=participant_id))


def _current_participants_and_open_facts(session):
    """重叠校验含初版待处理事实，更正草稿在确认前不占用新时段。"""
    confirmed = with_current_live_participants(session.participants.all())
    open_facts = session.participants.filter(
        revision_no=1, status_code__in=(ConfirmationStatus.DRAFT, ConfirmationStatus.INCOMPLETE),
    )
    return confirmed | open_facts


@transaction.atomic
def record_live_session(
    *, project_room_id, session_key, actual_start_at, actual_end_at=None,
    business_date=None, execution_note=None, planned_shift_id=None, actor_id=None,
):
    """保存实际直播事实，业务日由录入方按其口径确认。"""
    from apps.pm.services.business_days import invalidate_no_live_reviews

    key = _required_text(session_key, "session_key", 64)
    if business_date is not None and type(business_date) is not date:
        raise ValidationError({"business_date": "业务日须为日期。"})
    room = _locked_room(project_room_id)
    _session_bounds(room, actual_start_at, actual_end_at)
    if planned_shift_id is not None:
        _get(Shift.objects, "planned_shift_id", pk=planned_shift_id, project_room=room)
    existing = LiveSession.objects.filter(session_key=key, revision_no=1).first()
    if existing is not None:
        if (
            existing.project_room_id == room.id
            and existing.planned_shift_id == planned_shift_id
            and existing.actual_start_at == actual_start_at
            and (actual_end_at is None or existing.actual_end_at == actual_end_at)
            and (business_date is None or existing.business_date == business_date)
            and existing.execution_note == execution_note
        ):
            return existing
        raise ValidationError({"session_key": "该实播标识已对应其他内容。"})
    project_version = _project_version_at(room.project_id, actual_start_at)
    try:
        with transaction.atomic():
            session = LiveSession.objects.create(
                project_room=room,
                project_version=project_version,
                planned_shift_id=planned_shift_id,
                session_key=key,
                business_date=business_date,
                actual_start_at=actual_start_at,
                actual_end_at=actual_end_at,
                execution_note=execution_note,
                created_by_id=actor_id,
                updated_by_id=actor_id,
            )
    except IntegrityError as exc:
        # 不同项目使用不同父锁，全局实播键冲突由唯一约束兜底。
        if LiveSession.objects.select_for_update().filter(session_key=key).exists():
            raise ValidationError({"session_key": "该实播标识已对应其他内容。"}) from exc
        raise
    invalidate_no_live_reviews(session)
    return session


@transaction.atomic
def revise_live_session(session_id, *, actual_start_at, actual_end_at, business_date, correction_reason, actor_id=None):
    """登记同一品牌直播间的新版本，原事实和下游的物理编号继续保留。"""
    previous = _locked_session(session_id)
    reason = _required_text(correction_reason, "correction_reason", 2000)
    if type(business_date) is not date or actual_end_at is None:
        raise ValidationError({"business_date": "更正实播须提供业务日及完整实际时段。"})
    _session_bounds(previous.project_room, actual_start_at, actual_end_at)
    values = {
        "actual_start_at": actual_start_at, "actual_end_at": actual_end_at,
        "business_date": business_date, "correction_reason": reason,
    }
    candidate = LiveSession.objects.filter(supersedes=previous).first()
    if candidate:
        if all(getattr(candidate, field) == value for field, value in values.items()):
            return candidate
        raise ValidationError({"session_id": "此版本已有更正，请先核对该更正记录。"})
    if not _current_session(previous):
        raise ValidationError({"session_id": "请选择当前已确认的实播版本。"})
    if all(getattr(previous, field) == value for field, value in values.items() if field != "correction_reason"):
        raise ValidationError({"correction_reason": "请更正业务日或实播时段。"})
    return LiveSession.objects.create(
        **values, project_room=previous.project_room, planned_shift_id=previous.planned_shift_id,
        project_version=_project_version_at(previous.project_room.project_id, actual_start_at),
        session_key=previous.session_key, revision_no=previous.revision_no + 1, supersedes=previous,
        execution_note=previous.execution_note, created_by_id=actor_id, updated_by_id=actor_id,
    )


@transaction.atomic
def confirm_live_session(session_id, *, actual_end_at=None, business_date=None, actor_id=None):
    """确认直播事实并保存实际秒数，参与人另行确认其归属。"""
    from apps.pm.services.business_days import invalidate_no_live_reviews
    from apps.pm.services.operating_rollups import invalidate_rollups_for_live_session

    session = _locked_session(session_id)
    end = actual_end_at if actual_end_at is not None else session.actual_end_at
    day = business_date if business_date is not None else session.business_date
    if session.status_code == ConfirmationStatus.CONFIRMED:
        if end == session.actual_end_at and day == session.business_date:
            return session
        raise ValidationError({"session_id": "已确认实播需经更正流程调整。"})
    if session.status_code == ConfirmationStatus.VOID:
        raise ValidationError({"session_id": "已作废实播不能确认。"})
    if end is None or type(day) is not date:
        raise ValidationError({"business_date": "确认实播须提供结束时刻及业务日。"})
    _session_bounds(session.project_room, session.actual_start_at, end)
    if session.supersedes_id:
        if not _current_session(session.supersedes) or (end, day) != (session.actual_end_at, session.business_date):
            raise ValidationError({"session_id": "请核对当前实播及已登记的更正草稿。"})
        if _project_version_at(session.project_room.project_id, session.actual_start_at).pk != session.project_version_id:
            raise ValidationError({"actual_start_at": "草稿采用的项目归属已变化，请重新核对。"})
    if session.participants.exclude(status_code=ConfirmationStatus.VOID).filter(
        Q(joined_at__gte=end) | Q(left_at__gt=end)
    ).exists():
        raise ValidationError({"actual_end_at": "已有实际参与事实超出所选实播结束时刻。"})
    session.actual_end_at = end
    session.business_date = day
    session.duration_seconds = _elapsed_seconds(session.actual_start_at, end)
    _mark_confirmed(session, actor_id, ("actual_end_at", "business_date", "duration_seconds"))
    if session.supersedes_id:
        invalidate_rollups_for_live_session(session.supersedes)
    invalidate_no_live_reviews(session)
    return session


def _participant_bounds(session, employee_id, role_code, start, end, exclude_id=None):
    _validate_times(start, end, "left_at")
    if start < session.actual_start_at or (
        session.actual_end_at is not None
        and (start >= session.actual_end_at or (end is not None and end > session.actual_end_at))
    ):
        raise ValidationError({"joined_at": "参与时段须位于实际直播时段内。"})
    others = _current_participants_and_open_facts(session).filter(employee_id=employee_id, role_code=role_code)
    others = others.exclude(pk=exclude_id)
    others = others.filter(Q(left_at__isnull=True) | Q(left_at__gt=start))
    if end is not None:
        others = others.filter(joined_at__lt=end)
    if others.exists():
        raise ValidationError({"joined_at": "同一员工在该场次同一角色的参与时段重叠。"})


def _participant_membership(session, member_id, employee_id, role_code, start, end):
    member = _get(
        ProjectMember.objects,
        "member_id",
        pk=member_id,
        project_room_id=session.project_room_id,
        project_id=session.project_room.project_id,
        employee_id=employee_id,
        role_code=role_code,
        status_code=ConfirmationStatus.CONFIRMED,
    )
    _validate_time_scope(start, end, member.valid_from, member.valid_to, "member_id")
    return member


def _share_value(value):
    share = _decimal(value, "performance_share", 12, 8)
    if share is not None and not Decimal("0") <= share <= Decimal("1"):
        raise ValidationError({"performance_share": "实际份额须在 0 和 1 之间。"})
    return share


@transaction.atomic
def record_live_participant(
    *, session_id, employee_id, role_code, joined_at, left_at=None,
    member_id=None, performance_share=None, actor_id=None,
):
    """先保存实播参与事实，缺少房间角色关系时等待补齐。"""
    role_code = _required_text(role_code, "role_code", 32)
    if role_code not in ROOM_ROLE_NAMES:
        raise ValidationError({"role_code": "请选择可参与实播的直播间角色。"})
    session = _locked_session(session_id)
    if session.status_code == ConfirmationStatus.VOID:
        raise ValidationError({"session_id": "已作废实播不能记录参与人。"})
    _get(Employee.objects.select_for_update(), "employee_id", pk=employee_id)
    share = _share_value(performance_share)
    _validate_times(joined_at, left_at, "left_at")
    exact = session.participants.filter(
        employee_id=employee_id, role_code=role_code, joined_at=joined_at,
    )
    current = _current_participants_and_open_facts(session).filter(pk__in=exact.values("pk")).first()
    matching = exact.filter(revision_no=1) | exact.filter(pk=getattr(current, "pk", None))
    if member_id is not None:
        matching = matching.filter(member_id=member_id)
    if left_at is not None:
        matching = matching.filter(left_at=left_at)
    if share is not None:
        matching = matching.filter(performance_share=share)
    replay = matching.order_by("revision_no", "pk").first()
    if replay is not None:
        return replay
    if current is not None:
        raise ValidationError({"joined_at": "相同参与记录的内容发生冲突。"})
    confirmed = session.status_code == ConfirmationStatus.CONFIRMED
    if (confirmed and not _current_session(session)) or (session.supersedes_id and not confirmed):
        raise ValidationError({"session_id": "请在当前确认的实播版本登记参与段。"})
    _participant_bounds(session, employee_id, role_code, joined_at, left_at)
    if member_id is not None:
        _participant_membership(session, member_id, employee_id, role_code, joined_at, left_at)
    status = ConfirmationStatus.DRAFT if member_id is not None else ConfirmationStatus.INCOMPLETE
    return LiveParticipant.objects.create(
        session=session,
        employee_id=employee_id,
        role_code=role_code,
        joined_at=joined_at,
        left_at=left_at,
        member_id=member_id,
        performance_share=share,
        status_code=status,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )


def _check_host_shares(session, participant, end, share, *, exclude_id=None):
    """按实际重叠时段核对已确认主播份额，不给剩余份额自动分配。"""
    if participant.role_code != "HOST" or share is None:
        return
    start = participant.joined_at
    others = with_current_live_participants(session.participants.all()).filter(
        role_code="HOST",
        joined_at__lt=end,
        left_at__gt=start,
        performance_share__isnull=False,
    ).exclude(pk=exclude_id or participant.pk)
    shares = list(others.values_list("joined_at", "left_at", "performance_share"))
    checkpoints = {start, *(other_start for other_start, _, _ in shares if other_start > start)}
    if any(
        share + sum(value for other_start, other_end, value in shares if other_start <= point < other_end)
        > Decimal("1")
        for point in checkpoints
    ):
        raise ValidationError({"performance_share": "同一实播重叠期间的主播份额超过 100%。"})


@transaction.atomic
def revise_live_participant(participant_id, *, member_id, joined_at, left_at, performance_share=None,
                            correction_reason, actor_id=None):
    """登记同场次的角色关系、人员或实际时段更正。"""
    reference = _get(LiveParticipant.objects.only("session_id"), "participant_id", pk=participant_id)
    session = _locked_session(reference.session_id)
    previous = _get(session.participants, "participant_id", pk=participant_id)
    reason = _required_text(correction_reason, "correction_reason", 2000)
    if left_at is None:
        raise ValidationError({"left_at": "更正参与段须提供完整时段。"})
    _validate_times(joined_at, left_at, "left_at")
    member = _get(ProjectMember.objects, "member_id", pk=member_id)
    values = {
        "employee_id": member.employee_id, "role_code": member.role_code, "member_id": member.pk,
        "joined_at": joined_at, "left_at": left_at, "performance_share": _share_value(performance_share),
        "correction_reason": reason,
    }
    candidate = session.participants.filter(supersedes=previous).first()
    if candidate:
        if all(getattr(candidate, field) == value for field, value in values.items()):
            return candidate
        raise ValidationError({"participant_id": "此参与段已有更正，请先核对该更正记录。"})
    if not with_current_live_participants(session.participants.filter(pk=previous.pk)).exists():
        raise ValidationError({"participant_id": "请选择当前已确认的参与段。"})
    if all(getattr(previous, field) == value for field, value in values.items() if field != "correction_reason"):
        raise ValidationError({"correction_reason": "请更正参与人、角色、时段或份额。"})
    _participant_membership(session, member.pk, member.employee_id, member.role_code, joined_at, left_at)
    _participant_bounds(session, member.employee_id, member.role_code, joined_at, left_at, exclude_id=previous.pk)
    return LiveParticipant.objects.create(
        **values, session=session, participant_key=previous.participant_key,
        revision_no=previous.revision_no + 1, supersedes=previous, replacement_reason=previous.replacement_reason,
        created_by_id=actor_id, updated_by_id=actor_id,
    )


@transaction.atomic
def confirm_live_participant(participant_id, *, member_id=None, left_at=None, performance_share=None, actor_id=None):
    """核对已确认实播、员工房间角色和实际参与时段后确认参与事实。"""
    reference = _get(LiveParticipant.objects.only("session_id"), "participant_id", pk=participant_id)
    session = _locked_session(reference.session_id)
    participant = _get(session.participants, "participant_id", pk=participant_id)
    selected_member = member_id if member_id is not None else participant.member_id
    end = left_at if left_at is not None else participant.left_at
    share = _share_value(performance_share) if performance_share is not None else participant.performance_share
    if participant.status_code == ConfirmationStatus.CONFIRMED:
        if (selected_member, end, share) == (participant.member_id, participant.left_at, participant.performance_share):
            return participant
        raise ValidationError({"participant_id": "已确认参与事实需经更正流程调整。"})
    if participant.status_code == ConfirmationStatus.VOID or not _current_session(session):
        raise ValidationError({"participant_id": "确认参与人须引用已确认实播和有效的参与记录。"})
    if selected_member is None or end is None:
        raise ValidationError({"member_id": "确认参与人须提供房间角色关系和实际结束时刻。"})
    if participant.supersedes_id:
        previous = with_current_live_participants(session.participants.filter(pk=participant.supersedes_id))
        if not previous.exists() or (selected_member, end, share) != (
            participant.member_id, participant.left_at, participant.performance_share,
        ):
            raise ValidationError({"participant_id": "请核对当前参与段及已登记的更正草稿。"})
        # 与 HR 出勤、计薪的来源校验按同一顺序串行化。
        employee_ids = {participant.employee_id, participant.supersedes.employee_id}
        list(Employee.objects.select_for_update().filter(pk__in=employee_ids).order_by("pk").values_list("pk", flat=True))
    _participant_bounds(
        session, participant.employee_id, participant.role_code, participant.joined_at, end,
        exclude_id=participant.supersedes_id or participant.pk,
    )
    _participant_membership(
        session, selected_member, participant.employee_id, participant.role_code, participant.joined_at, end,
    )
    _check_host_shares(session, participant, end, share, exclude_id=participant.supersedes_id)
    participant.member_id = selected_member
    participant.left_at = end
    participant.performance_share = share
    participant.duration_seconds = _elapsed_seconds(participant.joined_at, end)
    return _mark_confirmed(participant, actor_id, ("member", "left_at", "performance_share", "duration_seconds"))


def _metric_manifest(value):
    if not isinstance(value, dict):
        raise ValidationError({"input_manifest": "经营输入清单须为 JSON 对象。"})
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValidationError({"input_manifest": "经营输入清单含无效 JSON 值。"}) from exc
    return json.loads(encoded), sha256(encoded.encode("utf-8")).hexdigest()


def _current_metric(query):
    return query.filter(status_code=ConfirmationStatus.CONFIRMED).order_by("-revision_no").first()


def monthly_refund_rate(gmv, gsv, confirmation_note):
    """同一版月报的确认退后销售额与支付成交额反算比例。缺依据或金额不可比时留空。"""
    if gmv is None or gsv is None or not isinstance(confirmation_note, str) or not confirmation_note.strip():
        return None
    if gmv <= 0 or not 0 <= gsv <= gmv:
        return None
    # 两个 DECIMAL(22,6) 值相除可能极接近第九位的舍入边界，先保留足够精度再舍入一次。
    with localcontext() as ctx:
        ctx.prec = 48
        rate = money.div(money.sub(gmv, gsv), gmv, quantize=False)
        return Decimal(money.fmt(rate, 8))


@transaction.atomic
def record_monthly_metric(
    *, project_id, project_version_id, period_month, source_system_code, source_record_key,
    source_version_key, source_line_key, live_duration_seconds, input_manifest, total_gmv=None,
    total_ad_spend=None, final_gsv=None, implied_refund_rate=None, source_reference=None,
    gsv_confirmation_note=None, actor_id=None,
):
    """按同版 GMV 与有依据的最终 GSV 推算退款率，保留缺失金额和来源版本。"""
    if type(period_month) is not date or period_month.day != 1:
        raise ValidationError({"period_month": "业务月份须以当月第一天表示。"})
    unknown_duration = live_duration_seconds is None and source_system_code == MonthlyMetric.BRAND_STATEMENT
    if not unknown_duration and (type(live_duration_seconds) is not int or not 0 <= live_duration_seconds <= 2147483647):
        raise ValidationError({"live_duration_seconds": "实播时长须为可存储的非负整秒。"})
    project = _project_lock(project_id)
    version = _get(ProjectVersion.objects, "project_version_id", pk=project_version_id, project=project)
    zone = timezone.get_default_timezone()
    month_start = datetime.combine(period_month, time.min, tzinfo=zone)
    last_day = period_month.replace(day=monthrange(period_month.year, period_month.month)[1])
    month_end = datetime.combine(last_day, time.max, tzinfo=zone)
    if version.effective_from_at > month_end or (
        version.effective_to_at is not None and version.effective_to_at <= month_start
    ):
        raise ValidationError({"project_version_id": "项目归属版本与指标月份不相交。"})
    manifest, digest = _metric_manifest(input_manifest)
    source = {
        "source_system_code": _required_text(source_system_code, "source_system_code", 32),
        "source_record_key": _required_text(source_record_key, "source_record_key", 128),
        "source_version_key": _required_text(source_version_key, "source_version_key", 64),
        "source_line_key": _required_text(source_line_key, "source_line_key", 64),
    }
    facts = {
        "project_version_id": version.pk,
        "source_reference": (
            _required_text(source_reference, "source_reference", 255) if source_reference is not None else None
        ),
        "total_gmv": _decimal(total_gmv, "total_gmv", 22, 6),
        "total_ad_spend": _decimal(total_ad_spend, "total_ad_spend", 22, 6),
        "final_gsv": _decimal(final_gsv, "final_gsv", 22, 6),
        "implied_refund_rate": _decimal(implied_refund_rate, "implied_refund_rate", 12, 8),
        "live_duration_seconds": live_duration_seconds,
        "input_manifest": manifest,
        "input_manifest_digest": digest,
        "gsv_confirmation_note": gsv_confirmation_note,
    }
    derived_rate = monthly_refund_rate(facts["total_gmv"], facts["final_gsv"], gsv_confirmation_note)
    supplied_rate = facts["implied_refund_rate"]
    if supplied_rate is None:
        facts["implied_refund_rate"] = derived_rate
    revisions = MonthlyMetric.objects.filter(project=project, period_month=period_month)
    previous_submission = revisions.filter(**source).first()
    if previous_submission is not None:
        # 旧版未自动写入推算率。相同来源重送仍返回原单，不修改历史快照。
        if supplied_rate is None and previous_submission.implied_refund_rate is None:
            facts["implied_refund_rate"] = None
        if all(getattr(previous_submission, name) == value for name, value in facts.items()):
            return previous_submission
        raise ValidationError({"source_version_key": "相同来源版本的月度指标内容发生冲突。"})
    if supplied_rate is not None and derived_rate is not None and supplied_rate != derived_rate:
        raise ValidationError({"implied_refund_rate": "退款率与本版 GMV、最终 GSV 的计算结果不一致。"})
    if version.superseded_for_attribution:
        raise ValidationError({"project_version_id": "该归属已由转部门提报更正，请选择当前有效的项目版本。"})
    latest = revisions.order_by("-revision_no").first()
    return MonthlyMetric.objects.create(
        project=project,
        period_month=period_month,
        revision_no=latest.revision_no + 1 if latest is not None else 1,
        supersedes=_current_metric(revisions),
        created_by_id=actor_id,
        updated_by_id=actor_id,
        **source,
        **facts,
    )


@transaction.atomic
def confirm_monthly_metric(metric_id, *, actor_id=None):
    """确认月度指标版本，在项目锁内校验当前有效版本，避免并行确认分叉。"""
    reference = _get(MonthlyMetric.objects.only("project_id"), "metric_id", pk=metric_id)
    project = _project_lock(reference.project_id)
    metric = _get(MonthlyMetric.objects, "metric_id", pk=metric_id, project=project)
    if metric.status_code == ConfirmationStatus.CONFIRMED:
        return metric
    if metric.status_code == ConfirmationStatus.VOID:
        raise ValidationError({"metric_id": "已作废的月度指标不能确认。"})
    if metric.project_version.superseded_for_attribution:
        raise ValidationError({"metric_id": "草稿的项目归属已经更正，请按有效版本重新登记。"})
    current = _current_metric(MonthlyMetric.objects.filter(project=project, period_month=metric.period_month))
    if current is not None and (metric.supersedes_id != current.pk or metric.revision_no <= current.revision_no):
        raise ValidationError({"metric_id": "月度指标已有更新版本，请从当前版本重新登记更正。"})
    if metric.source_system_code != MonthlyMetric.BRAND_STATEMENT:
        # 后续汇总可更新实播数据。品牌已确认的 GSV 只能由另一张品牌更正单替换。
        brand = project.monthly_metrics.filter(period_month=metric.period_month, status_code=ConfirmationStatus.CONFIRMED,
            source_system_code=MonthlyMetric.BRAND_STATEMENT).order_by("-revision_no").first()
        if brand and (metric.source_system_code != "PM_ROLLUP" or (brand.final_gsv, brand.gsv_confirmation_note)
                      != (metric.final_gsv, metric.gsv_confirmation_note)):
            raise ValidationError("请采用该月最新的品牌方对账单。")
    if metric.source_system_code == "PM_ROLLUP":
        # 只对由区间汇总生成的新草稿重核清单，保留人工录入的确认行为。
        from apps.pm.services.operating_rollups import verify_monthly_operating_rollup

        verify_monthly_operating_rollup(project, metric, current)
    return _mark_confirmed(metric, actor_id)

