"""项目经理按月、角色确认人员归属，结款保留未分配额，时长和排名取确认实播原单。"""

import hashlib
import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from kit import money
from apps.hr.models import Employment
from apps.hr.services.monthly_roi import room_roi_coverage
from apps.hr.services.monthly_roi_workbench import month_end
from apps.hr.services.performance_inputs import _confirmed_project_settlement, monthly_coverage_issues
from apps.pm.models import LiveParticipant, Project, ProjectMember, RoleMonthBasis
from .live_fact_versions import with_current_live_participants


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def current(project, month, role, kind, origin=""):
    return (
        RoleMonthBasis.objects.filter(
            project=project, period_month=month, role_code=role, kind=kind, origin_key=origin, revision__isnull=True
        )
        .select_related("settlement")
        .first()
    )


def _people(project, month, end, role):
    members = (
        ProjectMember.objects.filter(project=project, role_code=role, status_code="CONFIRMED", valid_from__lt=end)
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gt=month))
        .select_related("project_room")
        .order_by("pk")
    )
    by_employee = defaultdict(list)
    for member in members:
        by_employee[member.employee_id].append(member)
    return by_employee


def _live(fact, members, job, start, end, kind):
    # 一个员工可转房间，同一物理段只归一次，跨夜按原场次业务日计算。
    from apps.pm.models import LiveSession
    from .live_fact_versions import with_current_live_sessions

    project_id, role = members[0].project_id, members[0].role_code
    query = LiveParticipant.objects.filter(
        employee_id=job.employee_id,
        role_code=role,
        session__project_room__project_id=project_id,
        session__business_date__range=(start, end - timedelta(days=1)),
    )
    adopted = (
        with_current_live_participants(query).select_related("session__project_version").order_by("joined_at", "pk")
    )
    active_session = with_current_live_sessions(LiveSession.objects.filter(pk=OuterRef("session_id")))
    confirmed = LiveParticipant.objects.filter(participant_key=OuterRef("participant_key"), status_code="CONFIRMED")
    pending = query.filter(
        Exists(active_session), ~Exists(confirmed), status_code__in=("INCOMPLETE", "DRAFT")
    ).exists()
    previous_end = None
    seconds = 0
    sources = []
    rooms = set()
    for p in adopted:
        sources.append(p.pk)
        rooms.add(p.session.project_room_id)
        day = p.session.business_date
        valid = any(
            m.pk == p.member_id and m.valid_from <= day and (not m.valid_to or day < m.valid_to) for m in members
        )
        if (
            not valid
            or p.left_at is None
            or p.duration_seconds is None
            or job.hired_on > day
            or (job.left_on and job.left_on < day)
            or (previous_end and p.joined_at < previous_end)
        ):
            pending = True
        if p.left_at is not None:
            previous_end = max(previous_end, p.left_at) if previous_end else p.left_at
        seconds += p.duration_seconds or 0
    fact.update(participants=sources, seconds=seconds, attributions=[], duty=[])
    if kind == "RANK":
        total = Decimal(0)
        for room in sorted(rooms):
            coverage = room_roi_coverage(job.employee_id, room, role, start, end, None, job.pk, use_duty=True)
            if not coverage["participants"]:
                continue
            fact["attributions"].extend(coverage["expected_attribution_ids"])
            fact["duty"].extend(d["id"] for d in coverage.get("duty_gsv", ()))
            if monthly_coverage_issues(coverage, {"personal_gsv"}) or coverage["personal_gsv"] is None:
                pending = True
            else:
                total += Decimal(coverage["personal_gsv"])
        fact["gsv"] = format(total, "f") if not pending else None
    if pending:
        fact["issue"] = "实播段、任用或个人归因尚待核对"


def facts_for(project, month, role, kind, settlement_id=None):
    if kind not in ("HOURS", "RANK", "SETTLEMENT") or not isinstance(role, str) or len(role) > 32:
        raise ValidationError("请选择有效角色和归属依据。")
    end = month_end(month)
    settlement = _confirmed_project_settlement(settlement_id, project.pk, month, end) if settlement_id else None
    if (kind == "SETTLEMENT") != (settlement is not None) or (
        settlement and (settlement.settlement_amount is None or settlement.settlement_amount <= 0)
    ):
        raise ValidationError("个人结款归属须选择本项目当月金额大于零的确认结算。")
    rows = []
    for employee, members in _people(project, month, end, role).items():
        jobs = list(
            Employment.objects.filter(employee_id=employee, status_code="CONFIRMED", hired_on__lt=end)
            .filter(Q(left_on__isnull=True) | Q(left_on__gte=month))
            .order_by("pk")[:2]
        )
        row = {"employee": employee, "members": [m.pk for m in members], "job": None, "issue": ""}
        rows.append(row)
        if len(jobs) != 1:
            row["issue"] = "当月任用缺失或有多段，请先核对"
            continue
        job = jobs[0]
        windows = []
        for m in members:
            lower = max(
                month,
                m.valid_from,
                job.hired_on,
                project.starts_on,
                m.project_room.valid_from if m.project_room_id else month,
            )
            upper = min(
                x
                for x in (
                    end,
                    m.valid_to,
                    job.left_on + timedelta(days=1) if job.left_on else None,
                    m.project_room.valid_to if m.project_room_id else None,
                    project.ends_on + timedelta(days=1) if project.ends_on else None,
                )
                if x
            )
            if lower < upper:
                windows.append([m.pk, lower.isoformat(), upper.isoformat()])
        if not windows:
            row["issue"] = "成员关系与任用期间没有交集"
            continue
        row.update(job=job.pk, windows=windows)
        if kind != "SETTLEMENT":
            _live(row, members, job, month, end, kind)
    rows.sort(key=lambda r: r["employee"])
    facts = {
        "rows": rows,
        "settlement_id": settlement.pk if settlement else None,
        "settlement_amount": money.fmt(settlement.settlement_amount) if settlement else None,
    }
    return facts, settlement


def prepare(project, month, role, kind, settlement_id=None):
    facts, settlement = facts_for(project, month, role, kind, settlement_id)
    origin = settlement.feedback_key if settlement else ""
    old = current(project, month, role, kind, origin)
    other_versions = (
        list(other_allocations(project, settlement, old).order_by("pk").values_list("pk", flat=True))
        if settlement
        else []
    )
    return (
        facts,
        settlement,
        old,
        digest([old.pk if old else None, project.pk, month.isoformat(), role, kind, facts, other_versions]),
    )


def other_allocations(project, settlement, old):
    return RoleMonthBasis.objects.filter(
        project=project, kind="SETTLEMENT", origin_key=settlement.feedback_key, revision__isnull=True
    ).exclude(pk=old.pk if old else None)


def allocated_total(bases):
    return sum(
        (Decimal(row["amount"]) for basis in bases for row in basis.facts["rows"] if row.get("amount")), money.ZERO
    )


@transaction.atomic
def confirm(project, month, role, kind, settlement_id, version, note, amounts, actor, authorize):
    """项目锁内复读全部原单。空白个人金额保留待分，明确零与空白可区分。"""
    project = Project.objects.select_for_update().get(pk=project.pk)
    facts, settlement, old, token = prepare(project, month, role, kind, settlement_id)
    authorize(facts, settlement, old)
    if not facts["rows"] or any(r["issue"] for r in facts["rows"]):
        raise ValidationError("请先核对当月名单、任用和原始业绩。")
    if not isinstance(note, str) or not 1 <= len(note.strip()) <= 500 or not isinstance(amounts, dict):
        raise ValidationError("请填写一至五百字的确认依据。")
    if not set(amounts) <= {str(r["employee"]) for r in facts["rows"]} or (amounts and not settlement):
        raise ValidationError("金额行不属于所选结算和当月名单。")
    if settlement:
        allocated = money.ZERO
        for r in facts["rows"]:
            value = amounts.get(str(r["employee"]))
            if value in ("", None):
                r["amount"] = None
                continue
            if not isinstance(value, str) or len(value) > 22:
                raise ValidationError("个人结款请填写非负金额，最多两位小数。")
            try:
                amount = Decimal(value)
                valid = (
                    amount.is_finite()
                    and 0 <= amount <= settlement.settlement_amount
                    and amount == amount.quantize(Decimal(".01"))
                )
            except ArithmeticError:
                valid = False
            if not valid:
                raise ValidationError("个人结款超出原单或精度无效。")
            r["amount"] = money.fmt(amount)
            allocated += amount
        # 同一财务结算分给不同角色的金额也必须守恒。
        prior_total = allocated_total(other_allocations(project, settlement, old))
        if allocated + prior_total > settlement.settlement_amount:
            raise ValidationError("全项目人员已分结款超过财务原单金额。")
    signature = digest([facts, note.strip()])
    if old and old.digest == signature:
        return old
    if token != version:
        raise ValidationError("名单或原单已经变化，请重新核对。")
    return RoleMonthBasis.objects.create(
        project=project,
        department_id=project.department_id,
        period_month=month,
        role_code=role,
        kind=kind,
        settlement=settlement,
        origin_key=settlement.feedback_key if settlement else "",
        previous=old,
        revision_no=old.revision_no + 1 if old else 1,
        facts=facts,
        digest=signature,
        evidence_note=note.strip(),
        created_by_id=actor,
        updated_by_id=actor,
    )


def verify(basis):
    """确认计提前校验原始来源仍与项目经理签认的版本一致。"""
    if basis is None or RoleMonthBasis.objects.filter(previous=basis).exists():
        raise ValidationError("请项目经理先确认当前月份的人员业绩归属。")
    actual, _ = facts_for(basis.project, basis.period_month, basis.role_code, basis.kind, basis.settlement_id)
    expected = {**basis.facts, "rows": [{k: v for k, v in r.items() if k != "amount"} for r in basis.facts["rows"]]}
    if actual != expected:
        raise ValidationError("已确认的名单、实播或结款来源已变更，请项目经理重新确认。")
