"""品牌岗位绩效采用的临时顶班、项目底薪名单及原单版本。"""

from datetime import timedelta
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Q

from apps.hr.models import Employment
from apps.pm.models import DutyReading, DutyReview, DutyTask, ProjectMember
from apps.pm.services.self_gsv import participants
from kit.money import round_money
from .payroll_inputs import get_wage_standard_item_amount, get_wage_standard_segments
from .project_achievements import live_seconds


SUB = "personal_substitute_seconds"
REGULAR = "personal_regular_seconds"
BASE = "project_base_salary"
MULTIPLE = "project_salary_multiple"
SALARY = {BASE, MULTIPLE}
SOURCES = {SUB, REGULAR, *SALARY}
DUTY_SECONDS = {SUB, REGULAR}
DEFAULT_ROLES = {"OPERATOR", "CONTROL", "HOST"}


def roster(project_id, start, end):
    """人员范围以业务月内的有效项目成员为准。"""
    return ProjectMember.objects.filter(project_id=project_id, status_code="CONFIRMED", valid_from__lt=end).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=start)
    ).select_related("project", "project_room").order_by("employee_id", "pk")


def _substitute(member, job_id, start, end):
    """已核准的临时任务须对应当前实播版本；同人跨房间重叠时间只计一次。"""
    tasks = DutyTask.objects.filter(member__project_id=member.project_id, member__employee_id=member.employee_id,
        member__role_code=member.role_code, shift__isnull=True, business_date__gte=start, business_date__lt=end)
    reviews = DutyReview.objects.filter(task__in=tasks, participant_id__in=participants().values("pk"),
        participant__member_id=F("task__member_id"), start_version__point_id=F("task__start_id"),
        end_version__point_id=F("task__end_id"), participant__joined_at=F("start_version__at"),
        participant__left_at=F("end_version__at")).select_related("participant", "participant__session")
    for side in ("start", "end"):
        reviews = reviews.filter(**{side+"_version__status__in": ("SINGLE", "CONFIRMED")}).filter(~Exists(
            DutyReading.objects.filter(point_id=OuterRef(side+"_version__point_id"), revision__gt=OuterRef(side+"_version__revision"))))
    rows = list(reviews.order_by("task_id", "pk"))
    if {row.task_id for row in rows} != set(tasks.values_list("pk", flat=True)) or len({r.task_id for r in rows}) != len(rows):
        raise ValidationError("本月有临时顶班尚未核准或原单已更正，请在运营核准中核对实际参与段。")
    for row in rows:
        day = row.participant.session.business_date
        jobs = Employment.objects.filter(employee_id=member.employee_id, status_code="CONFIRMED", hired_on__lte=day).filter(
            Q(left_on=None) | Q(left_on__gte=day))
        if list(jobs.values_list("pk", flat=True)) != [job_id]:
            raise ValidationError("顶班业务日的任用归属待核。")
    seconds = live_seconds([r.participant for r in rows])
    return Decimal(seconds), {"source_kind": "SUBSTITUTE_DUTY", "unit_code": "RATIO", "source_version_ids": [r.pk for r in rows],
        "participant_ids": [r.participant_id for r in rows], "duration_seconds": seconds}


def _regular(member, job_id, start, end, temp_ids):
    """同月正常参播取全部有效实际时间的并集，再扣除其中的顶班时间。"""
    from .monthly_roi import _other_employment
    from apps.pm.models import LiveParticipant
    from apps.pm.services.live_fact_versions import with_current_live_participants
    rows = list(with_current_live_participants(LiveParticipant.objects.filter(
        employee_id=member.employee_id, role_code=member.role_code, session__project_room__project_id=member.project_id,
        session__business_date__gte=start, session__business_date__lt=end)).annotate(
            ambiguous=Exists(_other_employment(job_id))).order_by("pk"))
    if any(row.ambiguous or row.member_id is None or row.left_at is None for row in rows):
        raise ValidationError("正常参播与顶班的实际时段或员工任用待核。")
    ids = set(temp_ids)
    if ids - {row.pk for row in rows}:
        raise ValidationError("已核准顶班须关联本品牌本人的有效实播参与段。")
    seconds = live_seconds(rows) - live_seconds([row for row in rows if row.pk in ids])
    return Decimal(seconds), {"source_kind": "REGULAR_PARTICIPATION", "unit_code": "RATIO", "duration_seconds": seconds,
        "participant_ids": [r.pk for r in rows], "substitute_participant_ids": sorted(ids)}


def _windows(rows, start, end):
    """同一人多岗位、多直播间的重叠成员有效期只计一次。"""
    periods = sorted((max(start, r.valid_from), min(end, r.valid_to or end)) for r in rows)
    merged = []
    for lo, hi in periods:
        if merged and lo <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(hi, merged[-1][1])
        else:
            merged.append((lo, hi))
    return merged


def salary_members(project_id, start, end, selection):
    members = list(roster(project_id, start, end))
    if selection is None:
        members = [m for m in members if m.role_code in DEFAULT_ROLES]
    else:
        if (not isinstance(selection, list) or not selection or any(type(i) is not int or i <= 0 for i in selection)
                or len(selection) != len(set(selection)) or set(selection) - {m.employee_id for m in members}):
            raise ValidationError("自选名单须为该品牌本月的有效项目人员，且不能重复或为空。")
        members = [m for m in members if m.employee_id in selection]
    if not members:
        raise ValidationError("该品牌本月尚无可采用的项目人员。")
    return members


def _salary(project_id, start, end, selection, protect):
    grouped = {}
    for row in salary_members(project_id, start, end, selection):
        if protect:
            protect("member", row)
        grouped.setdefault(row.employee_id, []).append(row)
    basis, total = [], Decimal(0)
    for employee_id, rows in grouped.items():
        weighted = Decimal(0)
        for lo, hi in _windows(rows, start, end):
            jobs = list(Employment.objects.filter(employee_id=employee_id, status_code="CONFIRMED",
                hired_on__lt=hi).filter(Q(left_on=None) | Q(left_on__gte=lo)).order_by("hired_on"))
            cursor = lo
            for job in jobs:
                begin = max(lo, job.hired_on)
                finish = min(hi, job.left_on + timedelta(days=1) if job.left_on else hi)
                if begin != cursor:
                    raise ValidationError("项目人员任用未连续覆盖成员期间，请核对项目名单。")
                for seg in get_wage_standard_segments(employee_id=employee_id, employment_id=job.pk, valid_from=begin, valid_to=finish):
                    if protect:
                        protect("wage", (job, seg.standard))
                    items = [item for item in seg.standard.items.all()
                             if item.item_code == "BASIC" or item.item_name_snapshot in ("基本工资", "底薪")]
                    if len(items) != 1:
                        raise ValidationError("项目人员的有效工资标准须有唯一的基本工资或底薪项。")
                    weighted += get_wage_standard_item_amount(items[0]) * (seg.valid_to - seg.valid_from).days
                    basis.append([employee_id, job.pk, seg.standard.pk, items[0].pk, seg.valid_from.isoformat(), seg.valid_to.isoformat()])
                cursor = finish
            if cursor != hi:
                raise ValidationError("项目人员缺少覆盖成员期间的确认任用。")
        total += round_money(weighted / (end - start).days)
    return total, {"source_kind": "PROJECT_BASE_SALARY", "unit_code": "CNY", "selection": sorted(selection) if selection else None,
                   "employee_ids": list(grouped), "versions": basis, "total": format(total, ".2f")}


def collect(codes, member, job_id, start, end, settlement_id, selection=None, protect=None):
    """预览、确认和工资采用共用同一取数逻辑；快照只留名单、版本、合计。"""
    amounts, manifests = {}, {}
    if DUTY_SECONDS & codes:
        seconds, temp = _substitute(member, job_id, start, end)
        if SUB in codes:
            amounts[SUB], manifests[SUB] = seconds, temp
        if REGULAR in codes:
            amounts[REGULAR], manifests[REGULAR] = _regular(member, job_id, start, end, temp["participant_ids"])
    if SALARY & codes:
        total, salary = _salary(member.project_id, start, end, selection, protect)
        if BASE in codes:
            amounts[BASE], manifests[BASE] = total, salary
        if MULTIPLE in codes:
            from .performance_inputs import _confirmed_project_settlement
            source = _confirmed_project_settlement(settlement_id, member.project_id, start, end)
            if not source or source.settlement_amount is None or total <= 0:
                raise ValidationError("结款底薪倍数需要当前确认结款和大于零的项目底薪合计。")
            with localcontext() as ctx:
                ctx.prec = 96
                amounts[MULTIPLE] = (source.settlement_amount / total).quantize(Decimal("1e-64")).normalize()
            manifests[MULTIPLE] = {**salary, "unit_code": "RATIO", "settlement_id": source.pk}
    return amounts, manifests
