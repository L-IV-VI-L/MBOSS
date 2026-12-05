"""人工登记违规事实、确认责任及记录转 HR 的处理建议。"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.hr.models import Employee
from apps.pm.models import ConfirmationStatus, LiveParticipant, LiveSession, ProjectMember
from apps.pm.services.live_fact_versions import with_current_live_participants, with_current_live_sessions
from apps.pm.services.metrics import CONFIRMED, DRAFT, INCOMPLETE, _digest, _next_revision, _optional_text, _require_latest, _time
from apps.pm.services.operations import MANAGEMENT_ROLE_NAMES, _decimal, _get, _mark_confirmed, _project_lock, _required_text, _validate_times
from apps.pm.violations_models import Violation, ViolationParty


def _violation_scope(project, session_id, occurred_at):
    business_date = timezone.localdate(occurred_at, timezone.get_default_timezone())
    if business_date < project.starts_on or (project.ends_on is not None and business_date > project.ends_on):
        raise ValidationError("违规发生日须在品牌项目有效期间内。")
    if session_id is None:
        return None
    session = _get(LiveSession.objects, "session_id", pk=session_id, project_room__project=project)
    if (session.status_code == CONFIRMED and not _session_is_current(session.pk)) or (
        session.revision_no > 1 and session.status_code != CONFIRMED
    ):
        raise ValidationError("所引实播已有确认更正，请核对当前实播。")
    if (
        session.status_code == ConfirmationStatus.VOID or occurred_at < session.actual_start_at
        or (session.actual_end_at is not None and occurred_at >= session.actual_end_at)
    ):
        raise ValidationError("违规时刻须在所引用的实播时段内。")
    return session


@transaction.atomic
def record_violation(*, project_id, occurred_at, level_code, source_record_key, source_version_key, session_id=None,
                     occurrence_count=None, description=None, assessment_point=None, action_code=None, stop_duration_minutes=None,
                     restriction_ends_at=None, treatment_note=None, source_reference=None, source_file_id=None,
                     source_system_code="MANUAL", source_line_key="ROOT", supersedes_id=None, correction_reason=None,
                     actor_id=None):
    """登记人工选择的等级及实际处理，保留重复提交和事实修订依据。"""

    _validate_times(occurred_at, restriction_ends_at, "restriction_ends_at")
    if type(level_code) is int:
        level_code = str(level_code)
    if level_code not in Violation.Level.values:
        raise ValidationError("请选择 1～6 级违规。")
    if action_code is not None and action_code not in Violation.Action.values:
        raise ValidationError("请选择已定义的实际处理类型。")
    if stop_duration_minutes is not None and (type(stop_duration_minutes) is not int or not 0 <= stop_duration_minutes < 2**31):
        raise ValidationError("停播时长须为非负整分钟数。")

    project = _project_lock(project_id)
    identity = {
        "source_system_code": _required_text(source_system_code, "source_system_code", 32).upper(),
        "source_record_key": _required_text(source_record_key, "source_record_key", 128),
        "source_line_key": _required_text(source_line_key, "source_line_key", 64),
    }
    key = _digest([value.casefold() for value in identity.values()])
    identity["source_version_key"] = _required_text(source_version_key, "source_version_key", 64)
    details = {
        "project_id": project.pk, "session_id": session_id, "occurred_at": occurred_at, "level_code": level_code,
        "description": _optional_text(description, "description", 4000),
        "assessment_point": _optional_text(assessment_point, "assessment_point", 128), "action_code": action_code,
        "stop_duration_minutes": stop_duration_minutes, "restriction_ends_at": restriction_ends_at,
        "treatment_note": _optional_text(treatment_note, "treatment_note", 4000),
        "source_reference": _optional_text(source_reference, "source_reference", 255), "source_file_id": source_file_id,
        "correction_reason": _optional_text(correction_reason, "correction_reason", 4000),
    }
    # 早期原单从未记录次数，省略时沿用原指纹，旧来源可以安全重送。
    if occurrence_count is not None:
        if type(occurrence_count) is not int or not 1 <= occurrence_count < 2**31:
            raise ValidationError({"occurrence_count": "违规次数须为正整数。"})
        details["occurrence_count"] = occurrence_count
    fingerprint = _digest({
        **details, "occurred_at": _time(occurred_at), "restriction_ends_at": _time(restriction_ends_at), "supersedes": supersedes_id,
    })
    existing = Violation.objects.filter(**identity).first()
    if existing:
        if existing.source_fingerprint != fingerprint:
            raise ValidationError("同一来源版本已登记，内容变化请提交修订。")
        return existing
    _violation_scope(project, session_id, occurred_at)
    previous, revision_no = _next_revision(Violation.objects.filter(violation_key=key), supersedes_id, correction_reason)
    if previous and previous.project_id != project.pk:
        raise ValidationError("同一事实版本链须保留原品牌项目归属。")
    has_evidence = details["description"] or details["source_reference"] or source_file_id
    violation, created = Violation.objects.get_or_create(**identity, defaults={
        **details, "violation_key": key, "revision_no": revision_no, "supersedes": previous,
        "source_fingerprint": fingerprint, "status_code": DRAFT if has_evidence else INCOMPLETE,
        "created_by_id": actor_id, "updated_by_id": actor_id,
    })
    if not created and violation.source_fingerprint != fingerprint:
        raise ValidationError("同一来源版本已登记，内容变化请提交修订。")
    return violation


def _locked_violation(violation_id):
    reference = _get(Violation.objects.only("project_id"), "violation_id", pk=violation_id)
    project = _project_lock(reference.project_id)
    return project, _get(Violation.objects.select_for_update(), "violation_id", pk=violation_id)


def _session_is_current(session_id):
    return with_current_live_sessions(LiveSession.objects.filter(pk=session_id)).exists()


def _participant_is_current(participant_id):
    return with_current_live_participants(LiveParticipant.objects.filter(pk=participant_id)).exists()


def violation_live_evidence_is_current(party):
    """旧违规与责任可按编号回看，新采用须核对其实际实播依据。"""
    if party.live_participant_id:
        return _participant_is_current(party.live_participant_id)
    session_id = party.violation.session_id
    if not session_id:
        return True
    # 兼容早期在初版实播待确认时登记的违规事实。
    initial_pending = LiveSession.objects.filter(pk=session_id, revision_no=1, status_code__in=(DRAFT, INCOMPLETE))
    return _session_is_current(session_id) or initial_pending.exists()


@transaction.atomic
def confirm_violation(violation_id, *, actor_id=None, graded_review=False):
    """确认该版事实，等级本身不产生处理结果或工资扣款。"""

    project, violation = _locked_violation(violation_id)
    if violation.status_code == CONFIRMED:
        return violation
    if violation.grading_rule_id and (not graded_review or not actor_id or actor_id == violation.created_by_id):
        raise ValidationError("请由另一人通过班次违规复核入口核对累计及分级。")
    if violation.status_code != DRAFT:
        raise ValidationError("违规记录缺少可确认的事实说明或来源。")
    _require_latest(Violation.objects.filter(violation_key=violation.violation_key), violation)
    _violation_scope(project, violation.session_id, violation.occurred_at)
    return _mark_confirmed(violation, actor_id)


def _responsibility_evidence(violation, employee_id, member_id, live_participant_id):
    if live_participant_id is not None:
        participant = _get(LiveParticipant.objects, "live_participant_id", pk=live_participant_id, employee_id=employee_id)
        if (
            not violation.session_id or participant.session_id != violation.session_id or participant.status_code != CONFIRMED
            or participant.left_at is None or not participant.joined_at <= violation.occurred_at < participant.left_at
            or member_id not in (None, participant.member_id)
        ):
            raise ValidationError("参与段须与违规实播、人员、成员及发生时刻一致，并已确认。")
        member_id = participant.member_id
    if member_id is None:
        return None
    member = _get(ProjectMember.objects, "member_id", pk=member_id, project_id=violation.project_id, employee_id=employee_id)
    business_date = timezone.localdate(violation.occurred_at, timezone.get_default_timezone())
    if (
        member.status_code != CONFIRMED or business_date < member.valid_from
        or (member.valid_to is not None and business_date >= member.valid_to)
    ):
        raise ValidationError("人员关系须在违规发生日已确认且有效。")
    if violation.session_id:
        room_id = violation.session.project_room_id
        if member.project_room_id != room_id and not (
            member.project_room_id is None and member.role_code in {"PROJECT_LEAD", *MANAGEMENT_ROLE_NAMES}
        ):
            raise ValidationError("责任成员须属该场直播间或具有已确认项目管理关系。")
    return member


def _current_confirmed_violation(violation):
    if violation.status_code != CONFIRMED or Violation.objects.filter(
        violation_key=violation.violation_key, revision_no__gt=violation.revision_no, status_code=CONFIRMED,
    ).exists():
        raise ValidationError("确认责任须引用当前已确认的违规事实版本。")


@transaction.atomic
def record_violation_party(*, violation_id, employee_id, responsibility_code, responsibility_note=None, member_id=None,
                           live_participant_id=None, hr_effect_code="UNRESOLVED", proposed_deduction_amount=None,
                           performance_cancel_scope=None, supersedes_id=None, correction_reason=None, actor_id=None):
    """登记一份显式责任结论和待 HR 复核的建议。"""

    _, violation = _locked_violation(violation_id)
    _get(Employee.objects.select_for_update(), "employee_id", pk=employee_id)
    if responsibility_code not in ViolationParty.Responsibility.values or hr_effect_code not in ViolationParty.HREffect.values:
        raise ValidationError("请选择有效的责任状态和人事处理建议。")
    note = _optional_text(responsibility_note, "responsibility_note", 4000)
    cancel_scope = _optional_text(performance_cancel_scope, "performance_cancel_scope", 4000)
    deduction = _decimal(proposed_deduction_amount, "proposed_deduction_amount", 18, 2)
    review_types = {ViolationParty.HREffect.PERFORMANCE_REVIEW, ViolationParty.HREffect.WAGE_REVIEW}
    if deduction is not None and (deduction < 0 or hr_effect_code not in review_types):
        raise ValidationError("扣款建议须为非负金额，并标记为待绩效或工资复核。")
    if cancel_scope and hr_effect_code != ViolationParty.HREffect.PERFORMANCE_REVIEW:
        raise ValidationError("取消业绩范围只用于待绩效复核的建议。")
    if responsibility_code == ViolationParty.Responsibility.NONE and (deduction is not None or cancel_scope):
        raise ValidationError("无责任不能同时提交扣款或取消业绩建议。")
    member = _responsibility_evidence(violation, employee_id, member_id, live_participant_id)
    details = {
        "member": member, "live_participant_id": live_participant_id, "responsibility_code": responsibility_code,
        "responsibility_note": note, "hr_effect_code": hr_effect_code,
        "proposed_deduction_amount": deduction, "performance_cancel_scope": cancel_scope,
    }
    query = ViolationParty.objects.filter(violation=violation, employee_id=employee_id)
    existing = query.filter(**details).order_by("-revision_no").first()
    if existing and (supersedes_id is None or existing.supersedes_id == supersedes_id):
        return existing
    if violation.session_id and violation.session.status_code == CONFIRMED and not _session_is_current(violation.session_id):
        raise ValidationError("所引实播已有确认更正，请核对当前实播。")
    if live_participant_id and not _participant_is_current(live_participant_id):
        raise ValidationError("所引参与段已有确认更正，请核对当前参与段。")
    previous, revision_no = _next_revision(query, supersedes_id, correction_reason)
    pending = not member or not note or responsibility_code == ViolationParty.Responsibility.UNRESOLVED
    return ViolationParty.objects.create(
        violation=violation, employee_id=employee_id, revision_no=revision_no, supersedes=previous,
        correction_reason=correction_reason, status_code=INCOMPLETE if pending else DRAFT,
        created_by_id=actor_id, updated_by_id=actor_id, **details,
    )


@transaction.atomic
def confirm_violation_party(party_id, *, actor_id=None):
    """确认责任依据，保存人事建议供下游单独审核。"""

    reference = _get(ViolationParty.objects.only("violation_id"), "party_id", pk=party_id)
    _, violation = _locked_violation(reference.violation_id)
    party = _get(ViolationParty.objects.select_for_update(), "party_id", pk=party_id)
    if party.status_code == CONFIRMED:
        return party
    if party.status_code != DRAFT:
        raise ValidationError("责任待补齐有效归属及确认依据。")
    _current_confirmed_violation(violation)
    if not violation_live_evidence_is_current(party):
        raise ValidationError("违规责任采用的实播依据已有确认更正，请重新核对。")
    _require_latest(ViolationParty.objects.filter(violation=violation, employee_id=party.employee_id), party)
    if not _responsibility_evidence(violation, party.employee_id, party.member_id, party.live_participant_id):
        raise ValidationError("缺少可复核的责任人员业务关系。")
    return _mark_confirmed(party, actor_id)
