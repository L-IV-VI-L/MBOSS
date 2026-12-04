"""右栏支付金额按个人实际参与段归属，部门经理逐版确认后提供给 HR。"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef

from apps.pm.models import DutyGsvDecision, DutyReading, DutyReview
from . import duty_readings, duty_tasks
from .operations import _project_lock
from .self_gsv import StaleEntry, participants
from apps.rbac.services.policy import PolicyDenied


ACTION = "confirm_duty_gsv"
METRIC = DutyReading.Metric.PAY_WITH_ANOMALIES


def eligible_reviews():
    """对两端版本和参播事实一起检查。更正后旧读数仍可回查，但不可再做新的计薪依据。"""
    accepted = (DutyReading.State.SINGLE, DutyReading.State.CONFIRMED)
    query = DutyReview.objects.filter(
        start_version__metric=METRIC, end_version__metric=METRIC,
        start_version__status__in=accepted, end_version__status__in=accepted,
        start_version__point_id=F("task__start_id"), end_version__point_id=F("task__end_id"),
        participant_id__in=participants().order_by().values("pk"),
    )
    for side in ("start", "end"):
        newer = DutyReading.objects.filter(point_id=OuterRef(f"{side}_version__point_id"),
                                           revision__gt=OuterRef(f"{side}_version__revision"))
        query = query.filter(~Exists(newer))
    return query


def confirmed():
    """HR、月台账共用的有效确认集，每个已核准个人实际段保留一个采用版本。"""
    return DutyGsvDecision.objects.filter(approved=True, review_id__in=eligible_reviews().order_by().values("pk"))


@transaction.atomic
def decide(context, review_id, approved, reason):
    """以已核准的物理版本作为办理标识，锁内验权限、来源与重送内容。"""
    origin = DutyReview.objects.filter(pk=review_id).values_list("task__key", flat=True).first()
    if not origin:
        raise PolicyDenied()
    task = duty_tasks.task_for(origin)
    duty_tasks.require_task(context, task, ACTION)
    _project_lock(task.member.project_id)
    task = duty_tasks.task_for(origin)
    duty_tasks.require_task(context, task, ACTION)
    review = eligible_reviews().select_related("participant", "start_version", "end_version").filter(pk=review_id).first()
    if not review:
        raise StaleEntry()
    actor = context.current_user()
    start, end = review.start_version, review.end_version
    if actor.pk in (start.author_id, start.checked_by_id, end.author_id, end.checked_by_id):
        raise PolicyDenied()
    if not any(duty_readings.reviewable_participants(context, participants().filter(pk=review.participant_id))):
        raise PolicyDenied()
    reason = duty_readings.note_text(reason)
    if not approved and not reason:
        raise ValidationError("请填写退回原因，便于员工核对截图并更正。")
    row, created = DutyGsvDecision.objects.get_or_create(review=review, defaults={
        "approved": approved, "reason": reason, "amount": end.amount - start.amount, "manager": actor})
    if not created and (row.approved != approved or row.reason != reason or row.manager_id != actor.pk):
        raise StaleEntry()
    return row
