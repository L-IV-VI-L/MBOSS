"""从发布排班投影待办，场控或运营填数后须由另一人核准。"""

from collections import defaultdict
from datetime import timedelta
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from kit.money import d, round_money
from apps.pm import live_declaration as live
from apps.pm.models import (LiveParticipant, LiveSession, PersonalGsvImage, ProjectMember, ProjectRoom,
                            Shift, ShiftParticipant, ShiftRegistration)
from apps.pm.self_gsv_declaration import RESOURCE
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from . import duty_tasks, metrics, operations, workbench_live
from .live_fact_versions import with_current_live_participants, with_current_live_sessions
from .scheduling import _lock_shift

SLOTS = ("screenshot", "screenshot_after")


def _require_submit(context, task):
    """本人填报沿用原权限，代填还须能在该班所属部门登记两类金额。"""
    if task.member.employee.account_id == context.current_user().pk:
        duty_tasks.require_task(context, task, "create")
        return
    context.require_object("pm.shift", "view", task.shift)
    _review_scope(context, task)
    department = task.project_version.department_id
    check_target(context, "pm.live_interval", department, dict.fromkeys(("gmv", "ad_spend")))
    check_target(context, "pm.attribution", department, dict.fromkeys(("personal_gmv", "personal_ad_spend")))


def _can_submit(context, task):
    try:
        _require_submit(context, task)
        return True
    except PolicyDenied:
        return False


def writable(context, key, crew=None):
    """预识别、上传和锁内提交一致。代填只引用排班上的场控，不能由客户端指定。"""
    if crew is None:
        crew = duty_tasks.roster().filter(shift_id=key, role_code="CONTROL").order_by("display_order", "pk")
    controls = [row for row in crew if row.role_code == "CONTROL" and row.shift_id == key]
    if not controls:
        raise PolicyDenied()
    uid = context.current_user().pk
    row = next((c for c in controls if c.member.employee.account_id == uid), controls[0])
    _require_submit(context, duty_tasks.planned(row))
    return row


def evidence(context, pk, slot):
    """根据当前登记权限读取指定版本原图，禁止按图片主键直接取件。"""
    report = ShiftRegistration.objects.filter(pk=pk).first()
    if slot not in SLOTS or not report or not getattr(report, slot+"_id"):
        raise PolicyDenied()
    row = duty_tasks.roster().filter(shift_id=report.shift_id, role_code="CONTROL",
        member_id=report.control_id, shift__current_revision_no=report.shift_revision).first()
    if not row:
        raise PolicyDenied()
    task = duty_tasks.planned(row)
    if context.current_user().pk == report.created_by_id == row.member.employee.account_id:
        duty_tasks.require_task(context, task, "view")
    else:
        context.require_object("pm.shift", "view", row.shift)
        _review_scope(context, task)
    return getattr(report, slot)


def _has_review(context):
    try:
        context.require_action(RESOURCE, "review")
        context.require_action("pm.shift", "view")
        context.require_action("pm.attribution", "view")
        return True
    except PolicyDenied:
        return False


def _review_scope(context, task):
    """与原归因台账使用同一部门的明文字段权限，不从其他部门借取字段。"""
    duty_tasks.require_task(context, task, "review")
    target = Ownership(department_id=task.project_version.department_id)
    fields = context.read_fields("pm.attribution", "view", target)
    if any(fields.get(key) != "PLAIN" for key in ("personal_gmv", "personal_ad_spend")):
        raise PolicyDenied("field")


def _groups(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row.shift_id].append(row)
    return grouped


def _latest(shift):
    return shift.registrations.filter(shift_revision=shift.current_revision_no).order_by("-pk").first()


def _can_review(context, task):
    try:
        _review_scope(context, task)
        return True
    except PolicyDenied:
        return False


def _schedule_link(context, task):
    """跳转只传递有排班人员权限且可读的项目和房间，收件页仍按当前范围请求选项。"""
    try:
        context.require_object("pm.shift", "replace_person", task.shift)
        context.require_object("pm.project", "view", task.member.project)
        context.require_object("pm.project_room", "view", task.member.project_room)
        context.require_query_fields("pm.project_room", "view", ("id", "project_id"))
        return dict(project=task.member.project_id, room=task.member.project_room_id)
    except PolicyDenied:
        return {}


def _actuals(visible, people):
    """旧台账可能一场跨多个班。按直播间、时间和实际人员核对，不能把相邻班次重复挂到账上。"""
    if not visible:
        return {}, set(), set()
    shifts = [task.shift for task, _ in visible.values()]
    rooms = {s.project_room_id for s in shifts}
    start, end = min(s.planned_start_at for s in shifts), max(s.planned_end_at for s in shifts)
    live = with_current_live_sessions(LiveSession.objects.filter(project_room_id__in=rooms).filter(
        Q(planned_shift_id__in=visible) | Q(actual_start_at__lt=end, actual_end_at__gt=start)))
    grouped, actuals = defaultdict(list), {}
    for row in live:
        grouped[row.project_room_id].append(row)
        if row.planned_shift_id in visible:
            actuals[row.planned_shift_id] = row
    participants = defaultdict(list)
    for p in with_current_live_participants(LiveParticipant.objects.filter(session_id__in=[s.pk for s in actuals.values()])):
        participants[p.session_id].append(p)
    blocked = set(LiveSession.objects.filter(planned_shift_id__in=visible).exclude(status_code="VOID")
                  .values_list("planned_shift_id", flat=True))
    covered = set()
    for shift in shifts:
        if shift.pk in actuals:
            continue
        for row in grouped[shift.project_room_id]:
            if row.actual_start_at >= shift.planned_end_at or row.actual_end_at <= shift.planned_start_at:
                continue
            blocked.add(shift.pk)
            if (row.planned_shift_id in actuals and row.actual_start_at <= shift.planned_start_at
                    and row.actual_end_at >= shift.planned_end_at and people[shift.pk] and all(
                        any(p.member_id == person.member_id and p.joined_at <= shift.planned_start_at
                            and p.left_at >= shift.planned_end_at for p in participants[row.pk])
                        for person in people[shift.pk])):
                covered.add(shift.pk)
                break
    return actuals, covered, blocked


def workspace(context, month):
    """按业务月批量读排班、当班人员和最近一单，未提交不预建任何业务记录。"""
    uid = context.current_user().pk
    reviewer = _has_review(context)
    until = (month + timedelta(days=32)).replace(day=1)
    controls = duty_tasks.roster().filter(role_code="CONTROL", shift__business_date__gte=month,
                                         shift__business_date__lt=until)
    owner = Q(member__employee__account_id=uid)
    if reviewer:
        visible = context.scope("pm.shift", "view").filter(Shift.objects.all()).values("pk")
        owner |= Q(shift_id__in=visible)
    controls = controls.filter(owner).order_by("-shift__planned_start_at", "shift_id", "display_order", "pk")
    visible = {}
    for control in controls:
        task = duty_tasks.planned(control)
        mine = duty_tasks.can(context, task, "view")
        if mine or (reviewer and _can_review(context, task)):
            if mine or task.shift_id not in visible:
                visible[task.shift_id] = (task, mine)
    reports = {}
    for item in ShiftRegistration.objects.filter(shift_id__in=visible).select_related("control__employee").order_by("-pk"):
        if item.shift_revision == visible[item.shift_id][0].shift_revision:
            reports.setdefault(item.shift_id, item)
    people = _groups(duty_tasks.roster().filter(shift_id__in=visible).order_by("display_order", "pk"))
    changing = set(Shift.objects.filter(pk__in=visible, changes__review_status_code="PENDING").values_list("pk", flat=True))
    actuals, covered, blocked = _actuals(visible, people)
    result = []
    for key, (task, mine) in visible.items():
        item, actual = reports.get(key), actuals.get(key)
        if not item and key in covered:
            continue
        hosts = [p for p in people[key] if p.role_code == "HOST"]
        crew = [p for p in people[key] if p.role_code == "CONTROL"]
        detail = {e["id"]: e for e in item.entries} if item else {}
        state = item.status if item else "OPEN"
        if not item and actual and actual.status_code == "CONFIRMED":
            state = "CONFIRMED"
        reason = ""
        if key in blocked and state != "CONFIRMED":
            reason = "已有关联实播，请核对原记录"
        elif key in changing and state != "CONFIRMED":
            reason = "调班审核中"
        elif not hosts:
            reason = "排班缺少主播"
        elif state == "OPEN" and task.planned_start_at >= timezone.now():
            reason = "尚未开播"
        source = actual if state == "CONFIRMED" and actual else item
        reporter = ""
        if item:
            reporter = (item.control.employee.full_name if item.control.employee.account_id == item.created_by_id
                        else "运营代填")
        can_submit = state in ("OPEN", "RETURNED") and not reason and _can_submit(context, task)
        result.append(dict(
            shift_id=key, revision=task.shift_revision, registration_id=item.pk if item else None,
            project=task.project_version.project_name_snapshot, room=task.member.project_room.room.name,
            schedule={} if mine or state == "CONFIRMED" else _schedule_link(context, task),
            business_date=task.business_date, planned_start=task.planned_start_at, planned_end=task.planned_end_at,
            actual_start=source.actual_start_at if source else task.planned_start_at,
            actual_end=source.actual_end_at if source else task.planned_end_at,
            controls=[c.member.employee.full_name for c in crew],
            reporter=reporter, submitted_by_me=bool(item and item.created_by_id == uid),
            hosts=[dict(id=h.pk, name=h.member.employee.full_name, gmv=detail.get(h.pk, {}).get("gmv"),
                        ad_spend=detail.get(h.pk, {}).get("ad_spend")) for h in hosts],
            status=state, reason=reason, note=item.review_note if item else "", manual=bool(actual and not item),
            proofs={slot: reverse("pm-registration-image", args=(item.pk, slot)) for slot in SLOTS
                    if item and getattr(item, slot+"_id") and (not mine or item.created_by_id == uid)},
            can_submit=can_submit, on_behalf=can_submit and not mine,
            can_review=bool(not mine and state == "PENDING" and item.created_by_id != uid),
        ))
    return dict(reviewer=reviewer, rows=result)


def _crew(shift):
    """失效成员不得从提交集合中静默消失，需先走调班或原实播更正流程。"""
    rows = list(duty_tasks.roster().filter(shift=shift).order_by("display_order", "pk"))
    count = ShiftParticipant.objects.filter(shift=shift, role_code__in=("HOST", "CONTROL")).count()
    if len(rows) != count or not any(r.role_code == "HOST" for r in rows):
        raise ValidationError("排班人员不完整，请核对已发布的班次。")
    return rows


def _check_available(shift, start, end):
    if shift.changes.filter(review_status_code="PENDING").exists():
        raise ValidationError("本班正在调班审核，请刷新后重试。")
    if end <= start or end > timezone.now() or start >= shift.planned_end_at or end <= shift.planned_start_at:
        raise ValidationError("请在下播后填写与本班相交的实际起止时间。")
    if timezone.localdate(start) != timezone.localdate(shift.planned_start_at) or end - start > timedelta(days=1):
        raise ValidationError("请核对开播日期与时长，跨业务日改班可走实播台账。")
    active = LiveSession.objects.filter(project_room_id=shift.project_room_id).exclude(status_code="VOID")
    newer = active.filter(session_key=OuterRef("session_key"), revision_no__gt=OuterRef("revision_no"),
                          status_code="CONFIRMED")
    overlap = Q(actual_start_at__lt=end) & (Q(actual_end_at__gt=start) | Q(actual_end_at=None))
    if active.filter(Q(planned_shift=shift) | overlap).filter(~Exists(newer)).exists():
        raise ValidationError("本班或同直播间此时段已有实播记录，请核对原记录，避免重复登记。")


def _amount(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,2})?", value):
        raise ValidationError("每人 GMV 与消耗须填非负金额，最多两位小数。没有消耗请填 0。")
    return str(round_money(d(value)))


def _entries(entries, rows):
    expected = {row.pk for row in rows if row.role_code == "HOST"}
    normalized = []
    if not isinstance(entries, list) or len(entries) != len(expected):
        raise ValidationError("请逐一填写当班主播。")
    for value in entries:
        if (not isinstance(value, dict) or set(value) != {"id", "gmv", "ad_spend"}
                or type(value["id"]) is not int or value["id"] not in expected):
            raise ValidationError("请核对主播，不能遗漏、重复或代填其他班次。")
        expected.remove(value["id"])
        normalized.append(dict(id=value["id"], gmv=_amount(value["gmv"]), ad_spend=_amount(value["ad_spend"])))
    return normalized


def _time(value):
    try:
        when = parse_datetime(value) if isinstance(value, str) else None
        if when and timezone.is_aware(when):
            return when
    except (ValueError, OverflowError):
        pass
    raise ValidationError("请核对实际开播和下播时间。")


@transaction.atomic
def submit(context, data, images=None):
    """锁定项目及排班后验人、验版本，退回单只能按最新编号重新提交。"""
    uid = context.current_user().pk
    key = positive_id(data["shift_id"])
    writable(context, key)
    shift = _lock_shift(key)
    crew = _crew(shift)
    control = writable(context, key, crew)
    last = _latest(shift)
    prior = data["registration_id"]
    if (positive_id(data["revision"]) != shift.current_revision_no
            or (last and (last.status != "RETURNED" or positive_id(prior) != last.pk))
            or (not last and prior is not None)):
        raise ValidationError("本班已提交或排班已变化，请刷新后核对。")
    start, end = _time(data["actual_start"]), _time(data["actual_end"])
    _check_available(shift, start, end)
    entries = _entries(data["entries"], crew)
    proofs = {}
    for slot in SLOTS:
        if images and slot in images:
            proofs[slot] = PersonalGsvImage.objects.create(**images[slot])
        elif last and (last.created_by_id == uid or control.member.employee.account_id != uid):
            # 运营可核对本版本的原图，接手重提时保留未替换的凭证。场控仅继承本人原图。
            proofs[slot+"_id"] = getattr(last, slot+"_id")
    return ShiftRegistration.objects.create(
        shift=shift, shift_revision=shift.current_revision_no, control=control.member, status="PENDING",
        actual_start_at=start, actual_end_at=end, entries=entries,
        created_by_id=uid, updated_by_id=uid, **proofs,
    )

def carry_after_swap(change, old_people):
    """换主播后仅复制一份待重核的输入，不向新主播自动发放业绩。"""
    shift = change.shift
    report = shift.registrations.filter(shift_revision=change.base_revision_no).order_by("-pk").first()
    if not report or report.status not in ("PENDING", "RETURNED"):
        return
    report.status = "RETURNED"
    report.review_note = "已通过换人审核，本单由新排班版本接替。"
    report.updated_by_id = change.reviewed_by_id
    report.save()
    swap = change.after_snapshot["person_replacement"]
    if swap["field"] == "control_id":
        # 新场控无权继承原场控的单据，须按实际情况重新填报。
        return
    hosts = dict(shift.participants.filter(role_code="HOST").values_list("employee_id", "pk"))
    entries = []
    for entry in report.entries:
        employee = old_people.get(entry["id"])
        if employee == swap["previous_id"]:
            employee = swap["next_id"]
        if employee not in hosts:
            raise ValidationError("已填金额与新主播无法逐一对应，请先核对原登记。")
        entries.append(dict(entry, id=hosts[employee]))
    ShiftRegistration.objects.create(
        shift=shift, shift_revision=change.revision_no, control=report.control, status="RETURNED",
        actual_start_at=report.actual_start_at, actual_end_at=report.actual_end_at, entries=entries,
        created_by_id=report.created_by_id, updated_by_id=change.reviewed_by_id,
        screenshot_id=report.screenshot_id, screenshot_after_id=report.screenshot_after_id,
        review_note="本班主播已调整，已保留原填金额。请核对实际主播和金额后重新提交。",
    )


def _confirm(context, resource, row, confirm, uid):
    context.require_object(resource, "confirm", row)
    return confirm(row.pk, actor_id=uid)


def _materialize(context, report, shift, crew):
    """沿用四类正式原单的创建、确认与来源校验，任一失败回滚整个核准。"""
    uid = context.current_user().pk
    room = related(context, "pm.project_room", ProjectRoom.objects.select_related("project"), pk=shift.project_room_id)
    for resource, fields in (("pm.live_session", live.SESSION), ("pm.participant", live.PARTICIPANT),
                             ("pm.live_interval", live.INTERVAL), ("pm.attribution", live.ATTRIBUTION)):
        check_target(context, resource, room.project.department_id, dict.fromkeys(k for k in fields if k != "personal_gsv"))
    members = {p.member_id for p in crew}
    if context.scope("pm.member", "view").filter(ProjectMember.objects.filter(pk__in=members)).count() != len(members):
        raise PolicyDenied()
    start, end = report.actual_start_at, report.actual_end_at
    source = f"班次登记单 {report.pk}"
    key = f"shift-report-{report.pk}"
    draft = operations.record_live_session(
        project_room_id=room.pk, session_key=key, business_date=shift.business_date, actual_start_at=start,
        actual_end_at=end, planned_shift_id=shift.pk, actor_id=uid,
    )
    session = _confirm(context, "pm.live_session", draft, operations.confirm_live_session, uid)
    participants = {}
    for row in crew:
        draft = operations.record_live_participant(
            session_id=session.pk, employee_id=row.employee_id, member_id=row.member_id, role_code=row.role_code,
            joined_at=start, left_at=end, performance_share=row.performance_share, actor_id=uid,
        )
        participants[row.pk] = _confirm(context, "pm.participant", draft, operations.confirm_live_participant, uid)
    entries = _entries(report.entries, crew)
    totals = {k: sum(d(e[k]) for e in entries) for k in ("gmv", "ad_spend")}
    draft = workbench_live.register_interval(session, start, end, dict(source_reference=source, **totals), key, uid)
    metric = _confirm(context, "pm.live_interval", draft, metrics.confirm_session_metric, uid)
    for entry in entries:
        participant = participants[entry["id"]]
        values = dict(personal_gmv=d(entry["gmv"]), personal_ad_spend=d(entry["ad_spend"]), source_reference=source)
        draft = workbench_live.register_attribution(participant, metric, values, f"{key}-{participant.pk}", uid)
        _confirm(context, "pm.attribution", draft, metrics.confirm_performance_attribution, uid)
    return session


@transaction.atomic
def review(context, pk, decision, note):
    """只接受登记单编号和审核结论，不能在审核请求内替换金额或实际主播。"""
    uid = context.current_user().pk
    reference = ShiftRegistration.objects.filter(pk=pk).first()
    if not reference or reference.created_by_id == uid:
        raise PolicyDenied()
    related(context, "pm.shift", Shift.objects.all(), pk=reference.shift_id)
    shift = _lock_shift(reference.shift_id)
    report = _latest(shift)
    if not report or report.pk != pk or report.status != "PENDING":
        raise ValidationError("登记状态已变化，请刷新后核对。")
    crew = _crew(shift)
    author = next((p for p in crew if p.member_id == report.control_id and p.role_code == "CONTROL"), None)
    if not author or any(p.role_code == "CONTROL" and p.member.employee.account_id == uid for p in crew):
        raise PolicyDenied()
    _review_scope(context, duty_tasks.planned(author))
    if not isinstance(note, str) or len(note.strip()) > 500 or decision not in ("confirm", "return"):
        raise ValidationError("请核对处理方式，说明限 500 字。")
    if decision == "return":
        if not note.strip():
            raise ValidationError("请填写退回原因。")
        report.status = "RETURNED"
    else:
        _check_available(shift, report.actual_start_at, report.actual_end_at)
        report.session = _materialize(context, report, shift, crew)
        report.status = "CONFIRMED"
    report.updated_by_id = uid
    report.review_note = note.strip()
    report.save()
    return report
