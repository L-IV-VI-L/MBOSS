"""按本人的实际参与段登记班次违规，冻结采用的规则及独立复核时的累计。"""
from datetime import datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Sum
from django.utils import timezone

from apps.hr.models import Employee
from apps.pm.models import LiveParticipant, LiveSession
from apps.pm.violations_models import Violation, ViolationParty, ViolationRule
from .live_fact_versions import with_current_live_participants, with_current_live_sessions
from .operations import _project_lock, _required_text
from .violations import confirm_violation, confirm_violation_party, record_violation, record_violation_party


RULE_KEYS = ("window_days", "repeat_count", "major_stop_minutes", "long_stop_days", "boundary_level")
SOURCE = "MBOSS_SHIFT_VIOLATION"


def current_rule(*, persist=False):
    """未配置时显示同一套初始值，首次登记或发布规则时将 V1 落库。"""
    latest = ViolationRule.objects.order_by("-revision_no").first()
    if latest:
        return latest
    defaults = {"change_reason": "初始规则"}
    if persist:
        return ViolationRule.objects.get_or_create(revision_no=1, defaults=defaults)[0]
    return ViolationRule(revision_no=1, **defaults)


def rule_values(rule):
    return {key: getattr(rule, key) for key in ("revision_no", *RULE_KEYS)}


def integer(value, minimum, maximum, label):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValidationError(f"{label}须为 {minimum} 至 {maximum} 的整数。")
    return value


@transaction.atomic
def publish_rule(base_revision, values, actor):
    """锁住初版作为固定串行点。两人同时改规则不能覆盖彼此的新版本。"""
    current_rule(persist=True)
    ViolationRule.objects.select_for_update().get(revision_no=1)
    latest = current_rule()
    previous = integer(base_revision, 1, 2**31 - 1, "原规则版本")
    cleaned = dict(values)
    for key, minimum, maximum in (("window_days", 1, 3660), ("repeat_count", 2, 65535),
                                  ("major_stop_minutes", 1, 3660 * 1440), ("long_stop_days", 1, 3660)):
        integer(cleaned[key], minimum, maximum, key)
    if cleaned["boundary_level"] not in ("5", "6") or cleaned["major_stop_minutes"] >= cleaned["long_stop_days"] * 1440:
        raise ValidationError("长期分界须晚于五级起点，恰好分界时请选择五级或六级。")
    cleaned["change_reason"] = _required_text(cleaned["change_reason"], "change_reason", 255)
    if latest.revision_no == previous + 1 and latest.created_by_id == actor and all(
        getattr(latest, key) == value for key, value in cleaned.items()
    ):
        return latest
    if latest.revision_no != previous:
        raise ValidationError("规则已更新，请重新核对当前版本。")
    return ViolationRule.objects.create(revision_no=previous + 1, created_by_id=actor, **cleaned)


def cumulative(rule, employee_id, point, occurred_at, count, *, excluding=None):
    """含发生当日向前数自然日。按人、考核点汇总各项目已确认责任，只取每条事实的有效版本。"""
    local_day = timezone.localdate(occurred_at, timezone.get_default_timezone())
    since = datetime.combine(local_day - timedelta(days=rule.window_days - 1), time.min,
                             tzinfo=timezone.get_default_timezone())
    newer_fact = Violation.objects.filter(violation_key=OuterRef("violation__violation_key"),
        revision_no__gt=OuterRef("violation__revision_no"), status_code="CONFIRMED")
    newer_party = ViolationParty.objects.filter(violation_id=OuterRef("violation_id"), employee_id=employee_id,
        revision_no__gt=OuterRef("revision_no"), status_code="CONFIRMED")
    history = ViolationParty.objects.filter(employee_id=employee_id, responsibility_code__in=("PRIMARY", "SHARED"),
        status_code="CONFIRMED", violation__status_code="CONFIRMED", violation__assessment_point=point,
        violation__occurred_at__gte=since, violation__occurred_at__lte=occurred_at).filter(~Exists(newer_fact), ~Exists(newer_party))
    history = history.filter(
        Q(violation__session__isnull=True) | Q(violation__session_id__in=with_current_live_sessions(LiveSession.objects.all()).values("pk")),
        Q(live_participant__isnull=True) | Q(live_participant_id__in=with_current_live_participants(LiveParticipant.objects.all()).values("pk")),
    )
    if excluding:
        history = history.exclude(violation__violation_key=excluding)
    return (history.aggregate(total=Sum("violation__occurrence_count"))["total"] or 0) + count


def grade(rule, action, minutes, count):
    if action == Violation.Action.STOP_STREAM:
        integer(minutes, 1, 2**31 - 1, "停播分钟数")
        boundary = rule.long_stop_days * 1440
        if minutes == boundary:
            return rule.boundary_level
        if minutes > boundary:
            return "6"
        return "5" if minutes >= rule.major_stop_minutes else "3"
    if minutes is not None:
        raise ValidationError("只有停播可填写停播分钟数。")
    if action == Violation.Action.WARNING:
        return "2" if count >= rule.repeat_count else "1"
    levels = {"REMOVE_LINK": "4", "CANCEL_PERFORMANCE": "5", "TARGETED": "6"}
    if action not in levels:
        raise ValidationError("请选择实际处理。")
    return levels[action]


@transaction.atomic
def enter_violation(participant, values, actor, key, prior=None):
    """锁项目和员工，复用事实与责任版本服务。重送返回同一事实和责任。"""
    project_id = participant.session.project_room.project_id
    _project_lock(project_id)
    Employee.objects.select_for_update().get(pk=participant.employee_id)
    point = _required_text(values["assessment_point"], "assessment_point", 128)
    count = integer(values["occurrence_count"], 1, 2**31 - 1, "本次次数")
    stamp = values["occurred_at"]
    if not participant.joined_at <= stamp < participant.left_at or not with_current_live_participants(
        type(participant).objects.filter(pk=participant.pk)
    ).exists():
        raise ValidationError("请选择覆盖发生时刻的当前已确认实播参与段。")
    if prior and (not prior.grading_rule_id or prior.session_id != participant.session_id):
        raise ValidationError("更正须引用同一场次的登记原单。")
    source_key = prior.source_record_key if prior else key
    version = key if prior else "1"
    existing = Violation.objects.filter(source_system_code=SOURCE, source_record_key=source_key,
                                        source_version_key=version).first()
    rule = existing.grading_rule if existing else current_rule(persist=True)
    total = cumulative(rule, participant.employee_id, point, stamp, count, excluding=prior.violation_key if prior else None)
    initial_level = grade(rule, values["action_code"], values.get("stop_duration_minutes"),
                          existing.registered_count if existing else total)
    row = record_violation(project_id=project_id, session_id=participant.session_id, occurred_at=stamp,
        occurrence_count=count, assessment_point=point, level_code=initial_level,
        source_system_code=SOURCE, source_record_key=source_key, source_version_key=version,
        description=_required_text(values["description"], "description", 4000), action_code=values["action_code"],
        source_reference=_required_text(values["source_reference"], "source_reference", 255),
        stop_duration_minutes=values.get("stop_duration_minutes"), supersedes_id=prior.pk if prior else None,
        correction_reason=values.get("correction_reason"), actor_id=actor)
    if existing:
        if existing.registered_participant_id != participant.pk:
            raise ValidationError("同一提交的责任人已变化。")
        return row
    row.grading_rule, row.registered_count, row.cumulative_count = rule, total, total
    row.registered_participant = participant
    row.save(update_fields=("grading_rule", "registered_count", "cumulative_count", "registered_participant"))
    # 单据仅确认本段的违规事实。HR 若需核对工资或取消业绩，另办明确的处理原单。
    record_violation_party(violation_id=row.pk, employee_id=participant.employee_id, live_participant_id=participant.pk,
        responsibility_code="PRIMARY", responsibility_note=row.description, hr_effect_code="NONE", actor_id=actor)
    return row


def review_basis(row, party):
    total = cumulative(row.grading_rule, party.employee_id, row.assessment_point, row.occurred_at, row.occurrence_count,
                       excluding=row.violation_key)
    return {"count": total, "level": grade(row.grading_rule, row.action_code, row.stop_duration_minutes, total)}


@transaction.atomic
def review_violation(row, actor, decision, note, expected):
    """两个不同账号办理。核对期间累计若变化，须重新打开确认，采用结果写回原版。"""
    _project_lock(row.project_id)
    row = Violation.objects.select_for_update().get(pk=row.pk)
    if actor == row.created_by_id or decision not in ("confirm", "return") or not row.grading_rule_id:
        raise ValidationError("须由另一位获授权的经办人选择复核结果。")
    note = _required_text(note, "review_note", 1000)
    target = "CONFIRMED" if decision == "confirm" else "VOID"
    party = row.parties.select_related("employee").get(live_participant_id=row.registered_participant_id, revision_no=1)
    if party.employee.account_id == actor:
        raise ValidationError("本人的责任原单须由另一人复核。")
    if row.status_code == target and row.updated_by_id == actor and row.remark == note:
        return row
    if row.status_code != "DRAFT" or Violation.objects.filter(violation_key=row.violation_key, revision_no__gt=row.revision_no).exists():
        raise ValidationError("请核对最新的待复核原单。")
    Employee.objects.select_for_update().get(pk=party.employee_id)
    if decision == "return":
        row.status_code, row.void_reason, row.remark, row.updated_by_id = "VOID", note, note, actor
        row.save(update_fields=("status_code", "void_reason", "remark", "updated_by", "updated_at"))
        return row
    basis = review_basis(row, party)
    if not isinstance(expected, dict) or type(expected.get("count")) is not int or expected != basis:
        raise ValidationError("累计或等级已变化，请重新核对。")
    row.level_code, row.cumulative_count, row.remark = basis["level"], basis["count"], note
    row.save(update_fields=("level_code", "cumulative_count", "remark"))
    confirmed = confirm_violation(row.pk, actor_id=actor, graded_review=True)
    confirm_violation_party(party.pk, actor_id=actor)
    return confirmed
