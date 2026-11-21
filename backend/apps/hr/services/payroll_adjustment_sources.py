"""供计薪经办人查阅和选择可复核的工资级调整来源。"""

from datetime import datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone

from apps.hr.models import Employment, RecordStatus
from apps.hr.payroll_models import PayrollAdjustment
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.services.payroll_versions import effective_payroll_records
from apps.hr.special_event_models import SpecialEvent
from apps.pm.models import ConfirmationStatus, LiveParticipant, LiveSession
from apps.pm.services.live_fact_versions import with_current_live_participants, with_current_live_sessions
from apps.pm.violations_models import Violation, ViolationParty
from kit.money import fmt


CONFIRMED = RecordStatus.CONFIRMED


def special_label(event):
    return f"{event.get_event_type_code_display()} · {event.source_record_key} · V{event.revision_no}"


def violation_label(party):
    violation = party.violation
    return (f"{violation.project.name} · {violation.source_record_key} · 违规 V{violation.revision_no} · "
            f"责任 V{party.revision_no}")


def _with_available_violation_live_evidence(parties):
    # 与违规确认服务保持相同口径：已确认参与段还要求其父场次是当前确认版。
    session = LiveSession.objects.filter(pk=OuterRef("violation__session_id"))
    original_unfinished = session.filter(revision_no=1, status_code__in=(ConfirmationStatus.DRAFT, ConfirmationStatus.INCOMPLETE))
    return parties.filter(
        Q(live_participant_id__isnull=False) | Q(violation__session_id__isnull=True)
        | Exists(with_current_live_sessions(session)) | Exists(original_unfinished),
        Q(live_participant_id__isnull=True) | Exists(with_current_live_participants(
            LiveParticipant.objects.filter(pk=OuterRef("live_participant_id")),
        )),
    )


def linked_adjustment_needs_review():
    """标记存在上游确认更正或已从绩效路径采用的工资调整。"""
    newer_special = SpecialEvent.objects.filter(
        status_code=CONFIRMED, event_key=OuterRef("special_event__event_key"), revision_no__gt=OuterRef("special_event__revision_no"),
    )
    adopted_special = PerformanceItem.objects.filter(
        status_code=CONFIRMED, employment_id=OuterRef("employment_id"), special_event__event_key=OuterRef("special_event__event_key"),
    )
    newer_violation = Violation.objects.filter(
        status_code=CONFIRMED, violation_key=OuterRef("violation_party__violation__violation_key"),
        revision_no__gt=OuterRef("violation_party__violation__revision_no"),
    )
    newer_party = ViolationParty.objects.filter(
        status_code=CONFIRMED, violation_id=OuterRef("violation_party__violation_id"),
        employee_id=OuterRef("violation_party__employee_id"), revision_no__gt=OuterRef("violation_party__revision_no"),
    )
    has_party = Q(violation_party_id__isnull=False)
    evidence_current = Exists(_with_available_violation_live_evidence(ViolationParty.objects.filter(pk=OuterRef("violation_party_id"))))
    return Exists(newer_special) | Exists(adopted_special) | Exists(newer_violation) | Exists(newer_party) | (has_party & ~evidence_current)


def list_payroll_adjustment_sources(*, employment_id, period_month, limit):
    """只返回适用任用的当前确认事实，以及可替换的未计薪调整版本。"""
    job = Employment.objects.filter(pk=employment_id, status_code=CONFIRMED).first()
    if job is None:
        raise ValidationError("请选择已确认的员工任用。")
    adjustments = PayrollAdjustment.objects.filter(employment=job)
    consumed = adjustments.filter(payroll_lines__payroll_record_id__in=effective_payroll_records("gross"))
    special_lookup = {"special_event__event_key": OuterRef("event_key")}
    events = SpecialEvent.objects.filter(status_code=CONFIRMED, beneficiary_employment=job, period_month=period_month).filter(
        ~Exists(SpecialEvent.objects.filter(status_code=CONFIRMED, event_key=OuterRef("event_key"), revision_no__gt=OuterRef("revision_no"))),
        ~Exists(PerformanceItem.objects.filter(status_code=CONFIRMED, employment=job, **special_lookup)),
        ~Exists(consumed.filter(**special_lookup)),
    ).annotate(previous_id=Subquery(adjustments.filter(**special_lookup).order_by("-revision_no").values("pk")[:1]))

    # 责任按发生日匹配任用，允许在本期核定此前尚未计薪的事项。
    end = (period_month.replace(day=28) + timedelta(days=4)).replace(day=1)
    if job.left_on:
        end = min(end, job.left_on + timedelta(days=1))
    business_timezone = timezone.get_default_timezone()
    start_time = timezone.make_aware(datetime.combine(job.hired_on, time.min), business_timezone)
    end_time = timezone.make_aware(datetime.combine(end, time.min), business_timezone)
    violation_lookup = {"violation_party__violation__violation_key": OuterRef("violation__violation_key")}
    parties = ViolationParty.objects.filter(
        employee_id=job.employee_id, status_code=CONFIRMED, violation__status_code=CONFIRMED,
        hr_effect_code=ViolationParty.HREffect.WAGE_REVIEW,
        responsibility_code__in=(ViolationParty.Responsibility.PRIMARY, ViolationParty.Responsibility.SHARED),
        violation__occurred_at__gte=start_time, violation__occurred_at__lt=end_time,
    ).filter(
        ~Exists(Violation.objects.filter(status_code=CONFIRMED, violation_key=OuterRef("violation__violation_key"),
                                         revision_no__gt=OuterRef("violation__revision_no"))),
        ~Exists(ViolationParty.objects.filter(status_code=CONFIRMED, employee_id=job.employee_id,
                                              violation_id=OuterRef("violation_id"), revision_no__gt=OuterRef("revision_no"))),
        ~Exists(consumed.filter(**violation_lookup)),
    ).select_related("violation__project").annotate(
        previous_id=Subquery(adjustments.filter(**violation_lookup).order_by("-revision_no").values("pk")[:1]),
    )
    parties = _with_available_violation_live_evidence(parties)
    return {
        "special": [{"id": item.pk, "label": special_label(item), "date": item.occurred_on,
                     "suggested_amount": fmt(item.manual_amount) if item.manual_amount is not None else None,
                     "previous_id": item.previous_id} for item in events.order_by("-occurred_on", "-pk")[:limit]],
        "violations": [{"id": item.pk, "label": violation_label(item), "previous_id": item.previous_id,
                        "date": timezone.localdate(item.violation.occurred_at, business_timezone),
                        "suggested_amount": fmt(item.proposed_deduction_amount) if item.proposed_deduction_amount is not None else None}
                       for item in parties.order_by("-violation__occurred_at", "-pk")[:limit]],
    }
