"""在项目写锁内留存支付读数、交接双方结论与独立运营核准。"""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.pm.models import DutyPoint, DutyReading, DutyReview, PersonalGsvImage
from apps.pm.services import duty_tasks as tasks
from apps.pm.services.operations import _project_lock
from apps.pm.services.self_gsv import StaleEntry, participants, reading
from apps.rbac.services.policy import PolicyDenied


def versions(point_id):
    if not point_id:
        return []
    return list(DutyReading.objects.filter(point_id=point_id).select_related("image").defer(
        "image__content").order_by("-revision"))


def linked(point_id):
    if not point_id:
        return []
    return list(tasks.query_tasks().filter(Q(start_id=point_id) | Q(end_id=point_id)))


def paired(task, point_id):
    return next((row for row in linked(point_id) if row.pk != task.pk), None)


def note_text(value):
    if not isinstance(value, str) or len(value) > 255:
        raise ValidationError("备注最长 255 字。")
    return value.strip()


def fields(data, task):
    try:
        at = parse_datetime(data["at"]) if isinstance(data.get("at"), str) else None
    except (ValueError, OverflowError):
        at = None
    if not at or timezone.is_naive(at) or timezone.localdate(at) not in tasks.observation_days(task):
        raise ValidationError("实际时间须带时区并位于班次业务日或次日。")
    value = reading(data.get("amount"))
    if value is None or data.get("metric") not in DutyReading.Metric.values:
        raise ValidationError("请核对罗盘原始指标和金额。")
    return at, DutyReading.Metric(data["metric"]), value, note_text(data.get("note", ""))


def actual_candidates(task):
    origin = tasks.original_day(task)
    days = {task.business_date, task.business_date - timedelta(days=1), origin, origin - timedelta(days=1)}
    return participants().filter(employee_id=task.member.employee_id, member_id=task.member_id,
                                 role_code=task.member.role_code, session__project_room_id=task.member.project_room_id,
                                 session__business_date__in=days)


def same_session(task, peer, side, at):
    if not peer:
        return True
    a, b = ("joined_at", "left_at") if side == "start" else ("left_at", "joined_at")
    first = set(actual_candidates(task).filter(**{a: at}).values_list("session_id", flat=True))
    second = set(actual_candidates(peer).filter(**{b: at}).values_list("session_id", flat=True))
    if first and second:
        return bool(first & second)
    if not task.shift_id or not peer.shift_id:
        # 未核准的顶班只能与现场同期的计划人员交接；同场实播事实可证明实际提前或延时。
        for job in (task, peer):
            if job.shift_id and not job.planned_start_at <= at <= job.planned_end_at:
                return False
            if not job.shift_id and timezone.localdate(at) not in tasks.observation_days(job):
                return False
    return True


def persist(task):
    if not task.pk:
        task.save(force_insert=True)


def persist_side(task, side, point):
    setattr(task, side, point)
    task.save(update_fields=(side,))


def chronology(task, side, at):
    opposite = task.end_id if side == "start" else task.start_id
    if opposite:
        current = versions(opposite)[0]
        if side == "start" and at >= current.at or side == "end" and at <= current.at:
            raise ValidationError("离场时刻必须晚于接班时刻。")


def write(context, data, image):
    """只凭本人的计划/有效成员关系写当前端点；并发重送在同一项目锁内裁决。"""
    key = data.get("task_key")
    task = tasks.task_for(key)
    tasks.require_task(context, task, "create")
    _project_lock(task.member.project_id)
    task = tasks.task_for(key)
    tasks.require_task(context, task, "create")
    actor = context.current_user()
    side = data.get("side")
    if side not in ("start", "end"):
        raise ValidationError("请选择接班或交班。")
    opposite = "end" if side == "start" else "start"
    at, metric, amount, note = fields(data, task)
    chronology(task, side, at)
    point = getattr(task, side)
    peer = paired(task, point.pk) if point else None
    peer_key = data.get("peer_key")
    if peer_key:
        if peer and peer.key != peer_key:
            raise StaleEntry()
        if not peer:
            peer = tasks.task_for(peer_key)
            if peer.shift_id and peer.pk and not tasks.roster().filter(
                    shift_id=peer.shift_id, member_id=peer.member_id,
                    shift__current_revision_no=peer.shift_revision).exists():
                raise StaleEntry()
        if (side not in tasks.complementary_sides(task, peer)
            or not peer.shift_id and not peer.pk or peer.member.employee.account_id is None):
            raise PolicyDenied()
        peer_point_id = getattr(peer, opposite + "_id")
        if peer_point_id and peer_point_id != getattr(point, "pk", None):
            raise StaleEntry()
    if peer:
        chronology(peer, opposite, at)
        if not same_session(task, peer, side, at):
            raise ValidationError("交接双方实播场次不一致。")
    old = versions(point.pk)[0] if point else None
    expected = data["expected_revision"]
    shared_before = bool(old and old.status != DutyReading.State.SINGLE)
    unchanged = old and (old.at, old.metric, old.amount, old.note) == (at, metric, amount, note) and (
        not image or image["sha256"] == old.image.sha256
    ) and bool(peer) == shared_before
    if unchanged and old.author_task_id == task.pk:
        if expected in (old.revision - 1, old.revision):
            return old
        if expected == 0 and old.revision == 2 and old.status == DutyReading.State.DISPUTED:
            return old
    # 双方在另一人的首次登记到达前各填了一次。金额、指标或时刻有差异时，
    # 两份事实都留存，等待更正。任何已看过旧版本的写入仍须按版本校验。
    competing = (old and peer and old.author_task_id != task.pk and expected == 0
                 and old.revision == 1 and old.status == DutyReading.State.PENDING and image
                 and (old.at, old.metric, old.amount) != (at, metric, amount))
    if not competing and expected != (old.revision if old else 0):
        raise StaleEntry()
    if old and not competing and not note:
        raise ValidationError("更正读数时请填写原因。")
    if not image and not old:
        raise ValidationError("首次登记必须提供截图。")
    persist(task)
    if peer:
        persist(peer)
    if not point:
        point = DutyPoint.objects.create()
        persist_side(task, side, point)
    if peer and getattr(peer, opposite + "_id") != point.pk:
        persist_side(peer, opposite, point)
    original = PersonalGsvImage.objects.create(**image) if image else old.image
    if competing:
        return DutyReading.objects.create(
            point=point, revision=old.revision + 1, at=at, metric=metric.value, metric_name=metric.label,
            amount=amount, image=original, author=actor, author_task=task, note=note,
            status=DutyReading.State.DISPUTED, checked_by=actor, checked_at=timezone.now(),
            check_note="两人分别登记的指标、金额或时刻有差异，请核对两份原图后更正。",
        )
    return DutyReading.objects.create(
        point=point, revision=expected + 1, at=at, metric=metric.value, metric_name=metric.label,
        amount=amount, image=original, author=actor, author_task=task, note=note,
        status=DutyReading.State.PENDING if peer else DutyReading.State.SINGLE,
    )


def acknowledge(context, reading_id, expected, decision, note):
    """只有共同交接点的另一名员工可核对当前版本。"""
    record = DutyReading.objects.select_related("author_task__member").filter(pk=reading_id).first()
    if not record:
        raise PolicyDenied()
    uid = context.current_user().pk
    other = next((task for task in linked(record.point_id) if task.member.employee.account_id == uid), None)
    if not other or other.pk == record.author_task_id or record.author_id == uid:
        raise PolicyDenied()
    tasks.require_task(context, other, "create")
    _project_lock(other.member.project_id)
    current = versions(record.point_id)[0]
    if current.pk != record.pk or current.revision != expected:
        raise StaleEntry()
    task_id = other.pk
    other = next((task for task in linked(record.point_id)
                  if task.pk == task_id and task.member.employee.account_id == uid), None)
    if not other:
        raise PolicyDenied()
    tasks.require_task(context, other, "create")
    note = note_text(note)
    if decision not in ("confirm", "dispute") or decision == "dispute" and not note:
        raise ValidationError("有差异时请填写说明。")
    status = DutyReading.State.CONFIRMED if decision == "confirm" else DutyReading.State.DISPUTED
    if current.status == status and current.checked_by_id == uid and current.check_note == note:
        return current
    if current.status != DutyReading.State.PENDING:
        raise StaleEntry()
    current.status, current.checked_by_id, current.checked_at, current.check_note = status, uid, timezone.now(), note
    current.save(update_fields=("status", "checked_by", "checked_at", "check_note"))
    return current


def issue_for(start, end):
    if not start or not end:
        return "待补接班或离场读数"
    if any(row.status == DutyReading.State.DISPUTED for row in (start, end)):
        return "交接双方有差异，请更正后重新核对"
    if any(row.status == DutyReading.State.PENDING for row in (start, end)):
        return "待交接对方核对"
    if start.metric != end.metric:
        return "接班与离场所用指标不同，请核对原图"
    if end.amount < start.amount:
        return "离场累计低于接班累计，请核对是否同一场次"
    return ""


def matching(task, start, end):
    """两端须属于同场同人同角色的真实参与段，与已关联的交接对方场次一致。"""
    rows = actual_candidates(task).filter(joined_at=start.at, left_at=end.at,
                                          session__project_version__department_id=task.project_version.department_id)
    for side, point_id, boundary in (("start", task.start_id, start), ("end", task.end_id, end)):
        peer = paired(task, point_id)
        if peer:
            other_field = "left_at" if side == "start" else "joined_at"
            peer_rows = actual_candidates(peer).filter(**{other_field: boundary.at})
            rows = rows.filter(session_id__in=peer_rows.values("session_id"))
    return rows.order_by("pk")


SOURCE = "pm.participant"
SOURCE_FIELDS = ("id", "session_id", "member_id", "employee_id", "role_code", "joined_at", "left_at", "status_code")


def reviewable_participants(context, candidates):
    """运营办理同时需要实际参播源单的对象范围和查证所需的明文字段。"""
    scoped = context.scope(SOURCE, "view").filter(candidates)
    for row in scoped:
        states = context.read_fields(SOURCE, "view", row)
        if all(states.get(key) == "PLAIN" for key in SOURCE_FIELDS):
            yield row


def review(context, key, participant_id, start_revision, end_revision):
    """独立经办人在读数及实播事实都有效时核准归属，同一实播段只采用一次。"""
    task = tasks.task_for(key)
    tasks.require_task(context, task, "review")
    _project_lock(task.member.project_id)
    task = tasks.task_for(key)
    tasks.require_task(context, task, "review")
    start_history, end_history = versions(task.start_id), versions(task.end_id)
    if not start_history or not end_history:
        raise StaleEntry()
    start, end = start_history[0], end_history[0]
    if context.current_user().pk in (start.author_id, end.author_id, start.checked_by_id, end.checked_by_id):
        raise PolicyDenied()
    if (start.revision, end.revision) != (start_revision, end_revision) or issue_for(start, end):
        raise StaleEntry()
    row = next(reviewable_participants(context, matching(task, start, end).filter(pk=participant_id)), None)
    if not row:
        raise StaleEntry()
    # 场次或实际参与人更正可产生新的确认源单，旧版的历史核准仅留作追溯。
    newer_start = DutyReading.objects.filter(point_id=OuterRef("start_version__point_id"),
                                             revision__gt=OuterRef("start_version__revision"))
    newer_end = DutyReading.objects.filter(point_id=OuterRef("end_version__point_id"),
                                           revision__gt=OuterRef("end_version__revision"))
    occupied = DutyReview.objects.filter(participant=row).exclude(task=task).filter(~Exists(newer_start), ~Exists(newer_end))
    if occupied.exists():
        raise StaleEntry()
    adopted, _ = DutyReview.objects.get_or_create(
        task=task, participant=row, start_version=start, end_version=end, defaults={"reviewer": context.current_user()})
    if task.business_date != row.session.business_date:
        task.business_date = row.session.business_date
        task.save(update_fields=("business_date",))
    return adopted
