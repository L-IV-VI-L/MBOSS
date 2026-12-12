"""方案库和项目档案共享当月核算入口的人员与来源授权判定。"""

from collections import defaultdict
from functools import lru_cache
from django.core.exceptions import ValidationError
from django.db.models import Q

from apps.pm.models import LiveParticipant, MonthlyMetric, MonthlyTarget, PerformanceAttribution, SettlementFeedback
from apps.pm.services.live_fact_versions import with_current_live_participants
from apps.pm.project_team_api import roster_relation_visible, roster_room_links
from apps.pm.services.metrics import with_current_performance_attribution
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .custom_commission_month_api import member_review_fields
from .project_plan_declaration import RESOURCE
from .services.custom_commission_month import review_distribution
from .services.performance_inputs import SETTLEMENT_AMOUNTS
from .services.monthly_roi_workbench import month_end
from .services.performance_hours import LIVE_SECONDS, PARTICIPANT_FIELDS
from .services.performance_inputs import _contains, _project_end, performance_settlement_sources, with_current_month_source


def source_access(policy, project, month, end):
    """同次列表中同类来源只查询一次。实际原单优先采用冻结归属，尚未取数时按项目字段权限判断。"""
    fallback = Ownership(department_id=project.department_id)
    lookup = {"project": project, "period_month": month}

    @lru_cache(maxsize=None)
    def monthly(model):
        return with_current_month_source(model.objects.filter(**lookup)).first() or fallback

    @lru_cache(maxsize=1)
    def settlements():
        query = performance_settlement_sources(SettlementFeedback.objects.filter(project=project, business_period_month=month))
        return tuple(query.select_related("project")) or (fallback,)

    @lru_cache(maxsize=1)
    def personal_sources():
        rows = with_current_performance_attribution(PerformanceAttribution.objects.filter(
            live_participant__session__project_room__project=project, live_participant__session__business_date__gte=month,
            live_participant__session__business_date__lt=end)).select_related("live_participant__session__project_version")
        grouped = defaultdict(dict)
        for row in rows:
            person = row.live_participant
            # 同一人员、角色及已冻结的部门共享同一明读范围，避免逐条归因重复查权。
            key = (person.employee_id, person.role_code, person.session.project_room_id)
            department_id = getattr(person.session.project_version, "department_id", None)
            grouped[key][department_id] = row
        return grouped

    def has_access(resource, row, fields):
        try:
            states = policy.read_fields(resource, "view", row)
            return all(states.get(key) == "PLAIN" for key in fields)
        except PolicyDenied:
            return False

    @lru_cache(maxsize=1)
    def participants():
        grouped = defaultdict(list)
        rows = with_current_live_participants(LiveParticipant.objects.filter(
            session__project_room__project=project, session__business_date__gte=month, session__business_date__lt=end,
        )).select_related("session__project_version", "session__project_room__project")
        for row in rows:
            grouped[(row.employee_id, row.role_code, row.session.project_room_id)].append(row)
        return grouped

    @lru_cache(maxsize=None)
    def project_allowed(codes):
        if "project_net_profit" in codes:
            from apps.pm.services.month_results import get_confirmed_month_result
            profit = get_confirmed_month_result(project_id=project.pk, period_month=month)
            if not has_access("pm.month_result", profit or fallback, ("profit_amount", "labor_cost")):
                return False
        metrics = {"project_gsv": "final_gsv", "project_ad_spend": "total_ad_spend"}
        fields = [metrics[key] for key in codes & metrics.keys()]
        if fields and not has_access("pm.month_metric", monthly(MonthlyMetric), fields):
            return False
        targets = codes & {"target_gsv", "target_settlement"}
        if targets and not has_access("pm.monthly_target", monthly(MonthlyTarget), targets):
            return False
        amounts = [field for code, field in SETTLEMENT_AMOUNTS.items() if code in codes]
        fields = ("id", "project_id", "business_period_month", "status_code", *amounts)
        return not amounts or any(has_access("finance.income", row, fields) for row in settlements())

    def person_allowed(codes, member):
        key = (member.employee_id, member.role_code, member.project_room_id)
        if LIVE_SECONDS in codes and not all(has_access("pm.participant", row, PARTICIPANT_FIELDS)
                                            for row in participants().get(key, (fallback,))):
            return False
        fields = codes & {"personal_gsv", "personal_ad_spend"}
        if "personal_month_roi" in codes:
            fields = fields | {"personal_gsv", "personal_ad_spend"}
        if not fields:
            return True
        existing = personal_sources().get(key, {})
        return all(has_access("pm.attribution", row, fields) for row in existing.values() or (fallback,))

    return project_allowed, person_allowed


def review_candidates(policy, project, rules, month, *, first_only=False):
    """先按项目及角色批量筛选，再对每名候选复核名单关系、整月资格和实际经办权。"""
    accepted = defaultdict(list)
    if not rules:
        return accepted
    end = month_end(month)
    full_project = _contains(month, end, project.starts_on, _project_end(project))
    try:
        policy.require_action(RESOURCE, "review_month")
        policy.require_action("pm.member", "view")
    except PolicyDenied:
        return accepted
    project_fields = policy.read_fields("pm.project", "view", project)
    room_ids = {row["id"] for row in roster_room_links(policy, project) if type(row.get("id")) is int}
    groups = defaultdict(lambda: defaultdict(list))
    rows = project.members.filter(role_code__in=rules, status_code="CONFIRMED", valid_from__lt=end).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=month)).select_related("project", "project_room").order_by("pk")
    for row in rows:
        groups[row.role_code][row.employee_id].append(row)
    project_allowed, person_allowed = source_access(policy, project, month, end)
    for role, employees in groups.items():
        rule = rules[role]
        try:
            mode=review_distribution(rule)
            from .services.commission_distribution import kinds
            basis_types=kinds(rule,mode)
            pooled = mode!="INDEPENDENT" or "RANK" in basis_types
        except ValidationError:
            continue
        codes = frozenset(item["code"] for item in rule.plan_version.input_schema)
        duty_only = codes == {"personal_substitute_seconds"}
        if not full_project and not duty_only:
            continue
        partial_role=any(not _contains(month,end,row.valid_from,row.valid_to)
                         for assignments in employees.values() for row in assignments)
        special=bool(basis_types) or (mode=="EQUAL" and partial_role)
        if special:
            from apps.pm.role_month_basis_api import can_open
            if not can_open(policy,project):
                continue
        if not project_allowed(codes):
            continue
        personal = any(code.startswith("personal_") and code not in ("personal_substitute_seconds", "personal_regular_seconds") for code in codes)
        for assignments in employees.values():
            member = assignments[0]  # 正式核算按相同顺序选择整体来源的唯一领取人。
            try:
                partial=not all(_contains(month,end,row.valid_from,row.valid_to) for row in assignments)
                if not special and ((personal and len(assignments)!=1) or (partial and not duty_only)):
                    raise PolicyDenied()
                if not all(roster_relation_visible(row,project_fields,room_ids) for row in assignments):
                    raise PolicyDenied()
                if not special and not duty_only and member.project_room_id and not _contains(
                    month, end, member.project_room.valid_from, member.project_room.valid_to
                ):
                    raise PolicyDenied()
                fields = member_review_fields(policy, member, require_id=True)
                if codes & (SETTLEMENT_AMOUNTS.keys() | {"personal_settlement"}) and not {"settlement_feedback_id", "coverage_note"} <= set(fields):
                    raise PolicyDenied("field")
                if not person_allowed(codes, member):
                    raise PolicyDenied("field")
            except PolicyDenied:
                if pooled:
                    accepted[role].clear()
                    break
                continue
            accepted[role].append(member)
            if first_only and not pooled:
                break
    return accepted
