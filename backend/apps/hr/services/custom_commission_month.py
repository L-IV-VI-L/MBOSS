"""把已发布的项目角色规则和已确认经营原单转换成可追溯的月度个人绩效。"""

import json
from collections import defaultdict
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from . import commission_distribution as distribution
from . import commission_work_sources as work

from apps.hr.commission_run_models import CommissionRun, CommissionShare
from apps.hr.models import Employee, MemberPlan, PerformanceInput
from apps.pm.models import Project, ProjectMember

from .commission_formula import CommissionFormula
from .monthly_roi_workbench import month_end
from .performance import confirm_member_plan
from .performance_inputs import _binding, _contains, _project_end, record_performance_input
from .performance_results import calculate_performance_result, confirm_performance_result
from .project_pay_review import month_evidence

REAL_SOURCES = work.SOURCES | {
    "personal_gsv", "personal_ad_spend", "personal_month_roi", "project_gsv", "project_settlement",
    "project_ad_spend", "target_gsv", "target_settlement", "personal_live_seconds", "project_net_profit", "project_net_settlement",
    "personal_settlement", "rank",
}


def month_rule(member, month):
    """只有具有正式原单映射及明确领取依据的方案可以进入月度核算。"""
    from .custom_commission_rules import resolve_project_rule
    rule = resolve_project_rule(member.project_id, member.role_code, month)
    if not rule or not rule.plan_version_id:
        raise ValidationError("该项目角色在所选月份尚无已发布方案。")
    mode=review_distribution(rule)
    if mode=="EQUAL":
        end=month_end(month)
        partial=ProjectMember.objects.filter(project_id=member.project_id,role_code=member.role_code,
            status_code="CONFIRMED",valid_from__lt=end).filter(Q(valid_to=None)|Q(valid_to__gt=month)).filter(
            Q(valid_from__gt=month)|Q(valid_to__lt=end)).exists()
        if partial:
            mode="WEIGHTED"
    return rule, mode


def review_distribution(rule):
    """正式核算与入口判定均要求来源已接入、领取与分配方式可执行。"""
    codes = {item["code"] for item in rule.plan_version.input_schema}
    if codes - REAL_SOURCES:
        raise ValidationError("方案所需指标尚无完整的已确认来源，请先核对。")
    distribution = rule.configuration["distribution"]
    mode = distribution["mode"]
    if mode not in ("INDEPENDENT", "EQUAL","WEIGHTED"):
        raise ValidationError("该分配方式的领取资格或权重尚待核对。")
    if mode in ("EQUAL","WEIGHTED") and any(not c.startswith(("project_", "target_")) for c in codes):
        raise ValidationError("共享池需要同一项目的整体来源。")
    return mode


def member_scope(member):
    """构造服务器已核对的角色绑定范围，供授权与来源核对使用。"""
    if member.project_room_id:
        return dict(scope_code="ROOM", project_room=member.project_room, role_code=member.role_code)
    return dict(scope_code="PROJECT", project=member.project, role_code=member.role_code)


def monthly_recipient(assignments, month, end, *, codes, has_basis, authorize_member=None):
    """为同项目、同角色的一个人选定计薪关系，候选、预览和确认共用。"""
    personal = any(code.startswith("personal_") and code not in work.DUTY_SECONDS for code in codes)
    roster_host = False
    if personal and not has_basis:
        # 仅剔除建档主播名单。真实的多房间或分段关系不能任选一条。
        if assignments[0].role_code == "HOST":
            rooms = [row for row in assignments if row.project_room_id is not None]
            roster_host = len(rooms) != len(assignments)
            assignments = rooms
        if not assignments:
            raise ValidationError("请先核对该角色当月的直播间成员关系。")
        if len(assignments) > 1:
            raise ValidationError("同人同角色有多个直播间，需先核对各房间的个人业绩。")
    if not has_basis and codes != {work.SUB} and any(
        not _contains(month, end, row.valid_from, row.valid_to) for row in assignments
    ):
        raise ValidationError("整月参与资格尚待核对，请先核实成员有效期。")
    # 项目整体指标和已签认的分配依据仍按原有顺序每人领取一份。
    if authorize_member:
        authorize_member(assignments[0], roster_host=roster_host)
    return assignments[0]


def _members(member, mode, month, end, codes, bases, authorize_member):
    members = ProjectMember.objects.filter(project_id=member.project_id, role_code=member.role_code,
                                           status_code="CONFIRMED", valid_from__lt=end).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=month))
    if mode == "INDEPENDENT" and not any(b.kind=="RANK" for b in bases):
        members = members.filter(employee_id=member.employee_id)
    rows = list(members.select_related("project", "project_room").order_by("employee_id", "pk"))
    if member.pk not in {row.pk for row in rows}:
        raise ValidationError("请选择当月已确认的项目成员。")
    by_person = defaultdict(list)
    for row in rows:
        by_person[row.employee_id].append(row)
    return [monthly_recipient(group, month, end, codes=codes, has_basis=bool(bases), authorize_member=authorize_member)
            for group in by_person.values()]


def _binding_for_month(rule, member, month, end, actor):
    scope = member_scope(member)
    candidates = MemberPlan.objects.filter(**scope, valid_from__lt=end, status_code="CONFIRMED").filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=month)).exclude(revisions__status_code="CONFIRMED")
    existing = list(candidates[:2])
    if existing:
        if len(existing) != 1 or existing[0].plan_version_id != rule.plan_version_id:
            raise ValidationError("该范围已有其他有效计薪绑定，请先核对新旧方案。")
        return _binding(existing[0].pk, rule.plan_version_id, month, end)
    # 角色绑定的验证样例属于方案，不把某人的真实业绩写进可复用的样例快照。
    formula = CommissionFormula(rule.configuration)
    sample = formula.sample_values(rule.sample_inputs)
    expected = formula.trial(rule.sample_inputs)["amount"]
    return confirm_member_plan(
        version_id=rule.plan_version_id, scope_code=scope["scope_code"], scope_id=member.project_room_id or member.project_id,
        role_code=member.role_code, valid_from=month, valid_to=end,
        samples=[{"inputs": sample, "expected": expected}], actor_id=actor,
    )


def _digest(data):
    return sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _previous_share(previous, employment_id):
    if previous is None:
        return None
    return previous.shares.select_related("source__performance_item").get(employment_id=employment_id)


@transaction.atomic
def review_month(member, month, settlement_id=None, note=None, *, version=None, reason=None, actor=None, expected_rule_id=None,
                 authorize_member=None, authorize_evidence=None, salary_selection=None, protect=None):
    """仅确认时写入；同一项目下池、分额和绩效均在同一事务，重复确认返回已有结果。"""
    Project.objects.select_for_update().get(pk=member.project_id)
    member = ProjectMember.objects.select_related("project", "project_room").get(pk=member.pk)
    rule, mode = month_rule(member, month)
    if expected_rule_id is not None and rule.pk != expected_rule_id:
        raise ValidationError("当月方案已更新，请重新选择适用方案。")
    end = month_end(month)
    codes = {item["code"] for item in rule.plan_version.input_schema}
    if salary_selection is not None and not codes & work.SALARY:
        raise ValidationError("本方案不使用项目底薪名单。")
    bases=distribution.originals(rule,mode,month,settlement_id)
    members = _members(member, mode, month, end, codes, bases, authorize_member)
    employees = {row.employee_id for row in members}
    if codes & work.SALARY:
        employees.update(row.employee_id for row in work.salary_members(member.project_id, month, end, salary_selection))
    list(Employee.objects.select_for_update().filter(pk__in=employees).order_by("pk").values_list("pk", flat=True))
    rows = []
    for row in members:
        lower,upper=distribution.dates(bases, row, month, end, duty_only=codes == {work.SUB})
        if not _contains(lower, upper, row.project.starts_on, _project_end(row.project)) or (
            row.project_room_id and (row.project_room.status_code != "CONFIRMED" or
            not _contains(lower, upper, row.project_room.valid_from, row.project_room.valid_to))
        ):
            raise ValidationError("项目或直播间有效期间未覆盖本月。")
        virtual = MemberPlan(plan_version=rule.plan_version, **member_scope(row))
        job, total, evidence = month_evidence(virtual, row, month, end, settlement_id, note,
                                             authorize_sources=authorize_evidence, bases=bases, salary_selection=salary_selection,
                                             protect=protect, custom=True)
        evidence.pop("binding_id")
        # 旧链须先对账，避免借助另一个入口为同一人重复记应发。
        legacy = PerformanceInput.objects.filter(
            Q(member_plan__project_id=row.project_id) | Q(member_plan__project_room__project_id=row.project_id)
            | Q(sources__managed_project_member__project_id=row.project_id,
                sources__covered_from__lt=end, sources__covered_to__gt=month),
            employment=job, member_plan__role_code=row.role_code, business_period_start__lt=end,
            business_period_end__gt=month, commission_share__isnull=True).exclude(status_code="VOID")
        if legacy.exists():
            raise ValidationError("该项目角色本月已有其他绩效输入，请先对账。")
        rows.append((job, row, total, evidence))
    rows.sort(key=lambda item: item[0].pk)
    selected = next(i for i, item in enumerate(rows) if item[1].employee_id == member.employee_id)
    identity = dict(project_id=member.project_id, role_code=member.role_code, period_month=month)
    pooled=mode!="INDEPENDENT" or any(b.kind=="RANK" for b in bases)
    subject = 0 if pooled else rows[selected][0].pk
    runs = CommissionRun.objects.filter(**identity)
    if (runs.exclude(subject=0) if subject == 0 else runs.filter(subject=0)).exists():
        raise ValidationError("该角色本月已有不同分配方式的绩效，请先核对。")
    previous = runs.filter(subject=subject).order_by("-revision").first()
    if previous and set(previous.shares.values_list("employment_id", flat=True)) != {r[0].pk for r in rows}:
        raise ValidationError("已确认分额的受领人发生变化，请先核对已采用工资。")
    if mode!="INDEPENDENT" and len({r[2] for r in rows}) != 1:
        raise ValidationError("共享成员的整体来源计算结果不一致。")
    distribution.check_tied_awards(rule,bases,rows)
    total = rows[selected][2]
    digest = _digest([rule.pk, rule.plan_version_id, mode, [r[3] for r in rows]])
    current = previous is not None and previous.digest == digest
    token = _digest([digest, previous.pk if previous else None])
    old = _previous_share(previous, rows[selected][0].pk)
    prior_item = old.source.performance_item if old else None
    if version is None:
        evidence = dict(rows[selected][3], distribution=mode, recipient_count=len(rows), rule_id=rule.pk,
                        pool_amount=str(total) if mode != "INDEPENDENT" else None)
        if bases:
            evidence["distribution_basis"]=[{"id":b.pk,"kind":b.kind,"revision":b.revision_no} for b in bases]
            for basis in bases:
                row=distribution.person(basis,member.employee_id)
                if basis.kind in ("RANK","HOURS"):
                    evidence["weight_seconds"]=row["seconds"]
                    evidence["total_seconds"]=sum(f["seconds"] for f in basis.facts["rows"])
                    if mode!="INDEPENDENT":
                        eligible=distribution.pool_weights(basis,mode,rule.configuration["distribution"].get("rank"))
                        evidence["recipient_count"]=len(eligible)
                        if mode=="WEIGHTED":
                            evidence["weight_seconds"]=int(eligible.get(member.employee_id,(None,0))[1])
                            evidence["total_seconds"]=sum(int(weight) for _,weight in eligible.values())
                if basis.kind=="RANK":
                    evidence["rank_start"],evidence["tie_count"],_=distribution.rankings(basis)[member.employee_id]
        amount=distribution.payment(rule,mode,bases,member.employee_id,total,evidence["inputs"],len(rows),selected)
        return dict(amount=str(amount), evidence=evidence, version=token,
                    needs_reason=bool(previous and not current), performance_item_id=prior_item.pk if current else None)
    if current:
        # 并发双提或网络重送只接受与本次原单一致的预览令牌。
        if version not in (token, old.source.source_version_key):
            raise ValidationError("核对版本已变更，请重新预览。")
        return prior_item
    if version != token or (previous and (not isinstance(reason, str) or not reason.strip())):
        raise ValidationError("请重新预览当月原单、成员和金额，有更正时需填写原因。")
    run = CommissionRun.objects.create(**identity, subject=subject, rule=rule, member_count=len(rows), distribution_mode=mode,
                                       revision=previous.revision + 1 if previous else 1, digest=digest)
    run.bases.set(bases)
    for ordinal, (job, row, _, evidence) in enumerate(rows):
        old = _previous_share(previous, job.pk)
        # 同一房间共用角色绑定。窗口随房间有效期，员工月中交替不会生成重叠绑定。
        bind_from=max(month,row.project.starts_on,row.project_room.valid_from if row.project_room_id else month)
        bind_to=min(d for d in (end,_project_end(row.project),row.project_room.valid_to if row.project_room_id else None) if d)
        binding = _binding_for_month(rule, row, bind_from, bind_to, actor)
        key = _digest(["CUSTOM-COMMISSION", row.project_id, row.role_code, month.isoformat(), job.pk])
        source = record_performance_input(
            commission_run=run, salary_selection=salary_selection,
            input_key=key, employee_id=row.employee_id, employment_id=job.pk, member_id=row.pk,
            member_plan_id=binding.pk, period_month=month, business_period_start=month, business_period_end=end,
            source_system_code="HR", source_record_key=key, source_version_key=token, source_reference=digest,
            attribution_ids=evidence["attributions"], monthly_metric_id=evidence["metric_id"], target_id=evidence["target_id"],
            settlement_feedback_id=settlement_id, settlement_coverage_note=note,
            supersedes_id=old.source_id if old else None, correction_reason=reason or None, confirm=False, actor_id=actor)
        CommissionShare.objects.create(run=run, source=source, employment=job, ordinal=ordinal)
        from .performance_inputs import confirm_performance_input
        confirm_performance_input(source.pk,actor_id=actor)
        item = calculate_performance_result(performance_input_id=source.pk,
            supersedes_id=old.source.performance_item.pk if old else None, correction_reason=reason or None, actor_id=actor)
        item = confirm_performance_result(item.pk, actor_id=actor)
        if ordinal == selected:
            result = item
    return result
