"""组装本人当班、共享交接与运营核准视图，金额投影沿用登记字段权限。"""

from datetime import timedelta
from decimal import Decimal

from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone

from apps.pm.models import DutyReading
from apps.pm.self_gsv_declaration import FIELDS, RESOURCE
from apps.pm.services import duty_tasks as tasks
from apps.pm.services import duty_readings as readings
from apps.pm.services import duty_gsv
from apps.rbac.services.policy import PolicyDenied


def reading_view(row, task, can_write, peer_name):
    author = row.author_task_id == task.pk
    peer_name = peer_name if row.status != DutyReading.State.SINGLE else ""
    return dict(id=row.pk, revision=row.revision, at=row.at, metric=row.metric, metric_name=row.metric_name,
                amount=format(row.amount, "f"), unit=row.unit,
                image_url=reverse("pm-duty-image", args=(row.pk,)),
                status=row.status, note=row.check_note or row.note, correction_note=row.note,
                peer_name=peer_name, author_name=task.member.employee.full_name if author else peer_name,
                can_ack=can_write and not author and row.status == DutyReading.State.PENDING,
                can_correct=can_write)


def endpoint(context, history, task, writable, reviewer):
    if not history:
        return None
    head, *old = history
    peer_name = ""
    if head.status != DutyReading.State.SINGLE:
        peer = readings.paired(task, head.point_id)
        if peer and (not reviewer or tasks.can(context, peer, "review") or tasks.can(context, peer, duty_gsv.ACTION)
                     or tasks.can(context, peer, "view")):
            peer_name = peer.member.employee.full_name
    return {**reading_view(head, task, writable, peer_name),
            "history": [reading_view(version, task, False, peer_name) for version in old
                        if version.status != DutyReading.State.SINGLE or version.author_task_id == task.pk]}


def task_view(context, task, *, reviewer=False, include_peers=False):
    """按本人或运营办理身份投影当前版本、待核差额与实际参播归属。"""
    writable = not reviewer and tasks.can(context, task, "create")
    start_hist, end_hist = readings.versions(task.start_id), readings.versions(task.end_id)
    start, end = (start_hist or [None])[0], (end_hist or [None])[0]
    issue = readings.issue_for(start, end)
    delta = None if issue else format(end.amount - start.amount, "f")
    options, adoption = [], None
    if not issue:
        candidates = readings.matching(task, start, end)
        matches = list(readings.reviewable_participants(context, candidates) if reviewer else candidates)
        adoption = task.reviews.select_related("participant", "gsv_decision").filter(
            participant_id__in=[r.pk for r in matches], start_version=start, end_version=end).first()
        if not matches:
            issue = "待运营确认实播场次及本人实际起止时间"
        elif not adoption:
            issue = "待运营核准实际参与段"
        if reviewer:
            uid = context.current_user().pk
            if uid not in (start.author_id, end.author_id, start.checked_by_id, end.checked_by_id):
                options = [dict(id=r.pk, session_id=r.session_id, joined_at=r.joined_at, left_at=r.left_at)
                           for r in matches]
            else:
                issue = "请由未参与本次交接的经办人核准"
    gsv = None
    if delta is not None and start.metric == duty_gsv.METRIC:
        decision = getattr(adoption, "gsv_decision", None)
        status = ("CONFIRMED" if decision.approved else "RETURNED") if decision else (
            "PENDING_MANAGER" if adoption else "PENDING_SEGMENT")
        gsv = dict(review_id=adoption.pk if adoption else None, status=status, amount=delta,
                   confirmed_amount=delta if decision and decision.approved else None,
                   decision_at=decision.created_at if decision else None, reason=decision.reason if decision else "")
    return dict(key=task.key, shift_id=task.shift_id, member_id=task.member_id,
                employee_name=task.member.employee.full_name, project_name=task.project_version.project_name_snapshot,
                room_name=task.member.project_room.room.name, role_code=task.member.role_code,
                business_date=task.business_date, planned_start_at=task.planned_start_at, planned_end_at=task.planned_end_at,
                start=endpoint(context, start_hist, task, writable, reviewer),
                end=endpoint(context, end_hist, task, writable, reviewer),
                peers=tasks.peer_choices(task) if writable and include_peers else [],
                delta=delta, gsv=gsv, issue=issue, reviewed=bool(adoption), participant_options=options, can_write=writable,
                verified_session_id=adoption.participant.session_id if adoption else None,
                verified_participant_id=adoption.participant_id if adoption else None,
                reviewed_at=adoption.created_at if adoption else None)


def shortcut(context, shift_id):
    """首页仅检查本人资格及最新待核版。排班详情再限定为选中排班。"""
    uid = context.current_user().pk
    saved = tasks.query_tasks().filter(member__employee__account_id=uid)
    if shift_id:
        saved = saved.filter(shift_id=shift_id)
    later = DutyReading.objects.filter(point_id=OuterRef("point_id"), revision__gt=OuterRef("revision"))
    waiting = DutyReading.objects.filter(status=DutyReading.State.PENDING).exclude(
        author_id=uid).filter(~Exists(later)).values("point_id")
    pending = saved.filter(Q(start_id__in=waiting) | Q(end_id__in=waiting))
    pending_ack = any(tasks.can(context, t, "create") for t in pending)
    if pending_ack:
        allowed = True
    elif shift_id:
        assigned = tasks.roster().filter(shift_id=shift_id, employee__account_id=uid)
        allowed = (any(tasks.can(context, t, "create") for t in saved) or
                   any(tasks.can(context, tasks.planned(row), "create") for row in assigned))
    else:
        today = timezone.localdate()
        members = tasks.active_members(today).filter(employee__account_id=uid)
        allowed = any(tasks.can(context, tasks.temporary(member, today), "create") for member in members)
        if not allowed:
            allowed = any(tasks.can(context, t, "create") for t in saved.filter(Q(start=None) | Q(end=None)))
    result = {"can_register": allowed, "pending_ack": pending_ack}
    if not shift_id:
        try:
            context.require_action(RESOURCE, duty_gsv.ACTION)
            context.require_action(readings.SOURCE, "view")
            result["manager_entry"] = True
        except PolicyDenied:
            pass
    return result


def workspace(context, month, shift_id):
    """当前待办可跨业务月；仅本人已归属记录进入所选月份的个人台账。"""
    uid = context.current_user().pk
    today = timezone.localdate()
    employee_filter = Q(member__employee__account_id=uid)
    open_tasks = tasks.query_tasks().filter(employee_filter)
    needs_ack = DutyReading.objects.filter(status=DutyReading.State.PENDING).exclude(author_id=uid)
    # 仅考虑有效头版的待办；旧版的等待状态仍可在历史明细中查看。
    recent_keys = set()
    if shift_id:
        roster_query = tasks.roster().filter(shift_id=shift_id)
        open_tasks = open_tasks.filter(shift_id=shift_id)
    else:
        roster_query = tasks.roster().filter(
            Q(shift__business_date=today) | Q(shift__business_date=today-timedelta(days=1),
                                              shift__planned_end_at__gte=timezone.now()))
        open_tasks = open_tasks.filter(
            Q(business_date=today) | Q(shift__isnull=True) | Q(end__isnull=True) | Q(start__isnull=True)
            | Q(start_id__in=needs_ack.values("point_id")) | Q(end_id__in=needs_ack.values("point_id"))
            | Q(start__versions__status=DutyReading.State.DISPUTED) | Q(end__versions__status=DutyReading.State.DISPUTED)
        ).distinct()
    month_filter = Q(business_date__year=month.year, business_date__month=month.month)
    saved = {t.key:t for t in tasks.query_tasks().filter(employee_filter, month_filter)}
    current = {}
    for row in roster_query.filter(employee__account_id=uid):
        task = tasks.planned(row)
        current[task.key] = saved.get(task.key, task)
        recent_keys.add(task.key)
    for task in open_tasks:
        current[task.key] = task
    visible = {}
    for key, task in {**saved, **current}.items():
        if tasks.can(context, task, "view"):
            visible[key] = task_view(context, task, include_peers=key in current)
    active = []
    for key in current:
        row = visible.get(key)
        if not row:
            continue
        endpoints = [row["start"], row["end"]]
        if (shift_id or key in recent_keys or row["business_date"] == today or not all(endpoints)
            or row["shift_id"] is None and not row["reviewed"]
            or any(p and (p["can_ack"] or p["status"] == "DISPUTED") for p in endpoints)):
            active.append(row)
    temp_options = []
    for member in tasks.active_members(today).filter(employee__account_id=uid):
        task = tasks.temporary(member, today)
        if tasks.can(context, task, "create"):
            temp_options.append(dict(member_id=member.pk, role_code=member.role_code,
                                     project_name=task.project_version.project_name_snapshot,
                                     room_name=member.project_room.room.name, peers=tasks.peer_choices(task)))
    reviewer = True
    try:
        context.require_action(RESOURCE, "review")
        context.require_action(readings.SOURCE, "view")
    except PolicyDenied:
        reviewer = False
    try:
        context.require_action(RESOURCE, duty_gsv.ACTION)
        context.require_action(readings.SOURCE, "view")
        manager = True
    except PolicyDenied:
        manager = False
    reviews, manager_queue = [], []
    if reviewer or manager:
        permitted = Q()
        for right, enabled in (("review", reviewer), (duty_gsv.ACTION, manager)):
            if enabled:
                permitted |= Q(project_version__department_id__in=context.departments_with_access(RESOURCE, right).values("pk"))
        authorized = tasks.query_tasks().filter(month_filter).exclude(member__employee__account_id=uid).filter(
            permitted, project_version__department_id__in=context.departments_with_access(
            RESOURCE, "view", plain_fields=FIELDS).values("pk"))
        for task in authorized:
            ops_ok = reviewer and tasks.can(context, task, "review")
            manager_ok = manager and tasks.can(context, task, duty_gsv.ACTION)
            if ops_ok or manager_ok:
                row = task_view(context, task, reviewer=True)
                if ops_ok and not row["reviewed"]:
                    reviews.append(row)
                if manager_ok and row["gsv"] and row["gsv"]["status"] == "PENDING_MANAGER" and row["participant_options"]:
                    manager_queue.append(row)
    ledger = [visible[k] for k in saved if k in visible and (visible[k]["shift_id"] or visible[k]["reviewed"])]
    ledger.sort(key=lambda row: (row["business_date"], (row["start"] or row["end"])["at"]), reverse=True)
    return dict(tasks=active, temporary=temp_options, ledger=ledger,
                reviews=reviews, can_review=reviewer, manager_queue=manager_queue, can_confirm_gsv=manager,
                confirmed_duty_gsv=format(sum((Decimal(row["gsv"]["confirmed_amount"]) for row in ledger
                                               if row["gsv"] and row["gsv"]["confirmed_amount"] is not None), Decimal(0)), "f"),
                can_register=bool(temp_options or any(row["can_write"] for row in visible.values())))
