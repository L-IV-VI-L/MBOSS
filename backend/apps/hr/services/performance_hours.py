"""按实播业务月读取参与段，在工资采用前复核冻结的物理版本。"""

from django.db.models import Exists, OuterRef

from apps.hr.performance_input_models import PerformanceInputParticipant
from apps.pm.models import LiveParticipant
from apps.pm.services.live_fact_versions import with_current_live_participants
from .monthly_roi import _other_employment
from .project_achievements import live_seconds


LIVE_SECONDS = "personal_live_seconds"
PARTICIPANT_FIELDS = ("id", "member_id", "employee_id", "role_code", "session_id", "status_code", "joined_at", "left_at")


def month_participants(employee_id, role_code, room_id, start, end):
    return with_current_live_participants(LiveParticipant.objects.filter(
        employee_id=employee_id, role_code=role_code, session__project_room_id=room_id,
        session__business_date__gte=start, session__business_date__lt=end,
    ))


def hours_evidence(member, job_id, start, end):
    participants = list(month_participants(member.employee_id, member.role_code, member.project_room_id, start, end)
                        .annotate(ambiguous=Exists(_other_employment(job_id))).order_by("pk"))
    ids = [p.pk for p in participants]
    if not participants or any(p.ambiguous or p.member_id != member.pk or p.left_at is None
                               or p.duration_seconds is None for p in participants):
        return ids, None
    return ids, live_seconds(participants)


def changed_hours_sources():
    frozen = PerformanceInputParticipant.objects.filter(performance_input_id=OuterRef("pk"))
    current = month_participants(OuterRef("employee_id"), OuterRef("member_plan__role_code"),
                                 OuterRef("member_plan__project_room_id"), OuterRef("business_period_start"),
                                 OuterRef("business_period_end"))
    retained = with_current_live_participants(LiveParticipant.objects.filter(pk=OuterRef("participant_id")))
    used = PerformanceInputParticipant.objects.filter(performance_input_id=OuterRef(OuterRef("pk")),
                                                      participant_id=OuterRef("pk"))
    uncovered = current.filter(~Exists(used) | Exists(_other_employment(OuterRef(OuterRef("employment_id")))))
    return Exists(frozen) & (Exists(frozen.filter(~Exists(retained))) | Exists(uncovered))
