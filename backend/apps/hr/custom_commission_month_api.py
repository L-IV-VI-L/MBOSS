"""在已授权的项目成员上核对、确认月度个人提成或整池分额。"""

from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.pm.models import LiveParticipant, MonthlyMetric, MonthlyTarget, PerformanceAttribution, ProjectMember, SettlementFeedback
from apps.pm.services import duty_gsv
from apps.pm.month_result_models import MonthResult
from apps.pm.self_gsv_declaration import RESOURCE as GSV_RESOURCE
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user

from .models import MemberPlan, ProjectCommissionRule
from .monthly_roi_api import month_value
from .project_plan_declaration import MONTH_FIELDS, RESOURCE
from .services.custom_commission_month import member_scope, month_rule, review_month
from .services.commission_distribution import kinds
from .services.performance_hours import LIVE_SECONDS, PARTICIPANT_FIELDS
from .services.performance_inputs import SETTLEMENT_AMOUNTS, settlement_fields


def _plain(policy, resource, obj, fields):
    """来源字段被隐藏或脱敏时，核算入口也不能披露对应数值。"""
    policy.require_object(resource, "view", obj)
    states = policy.read_fields(resource, "view", obj)
    if any(states.get(key) != "PLAIN" for key in fields):
        raise PolicyDenied("field")


def _rights(policy, member):
    from .custom_commission_api import readable_project
    readable_project(policy, member.project_id)
    return member_review_fields(policy, member)


def basis_kinds(policy, project, rule, mode):
    required=kinds(rule, mode)
    if required:
        _plain(policy,"pm.role_month_basis",Ownership(department_id=project.department_id),("facts","note"))
    return required


def member_review_fields(policy, member, *, require_id=False):
    read = ("employee_id", "role_code", "project_room_id")
    _plain(policy, "pm.member", member, (*read, "id") if require_id else read)
    binding = MemberPlan(**member_scope(member))
    _plain(policy, RESOURCE, binding, ("month_result",))
    policy.require_object(RESOURCE, "review_month", binding)
    fields = policy.object_write_fields(RESOURCE, "review_month", binding, MONTH_FIELDS)
    if not {"member_id", "period_month", "version"}.issubset(fields):
        raise PolicyDenied("field")
    return fields


def published_roles(project_id):
    """项目名单只取一次已发布角色，逐人复核权限前先排除无方案的角色。"""
    return set(ProjectCommissionRule.objects.filter(project_id=project_id, plan_version__isnull=False)
               .values_list("role_code", flat=True).distinct())


def can_review_member(policy, member):
    """判断已配置正式规则的成员是否对当前经办人开放月度核对。"""
    try:
        _rights(policy, member)
    except PolicyDenied:
        return False
    return True


def _source_rights(policy, keys, evidence, member):
    from apps.pm.models import RoleMonthBasis
    from apps.pm.role_month_basis_api import authorize_facts
    for basis in RoleMonthBasis.objects.filter(pk__in=evidence.get("basis_ids",())).select_related("project","settlement"):
        authorize_facts(policy,basis.project,basis.kind,basis.facts,basis.settlement,basis)
    metrics = {"project_gsv": "final_gsv", "project_ad_spend": "total_ad_spend"}
    for pk, resource, model, fields in (
        (evidence["metric_id"], "pm.month_metric", MonthlyMetric, [metrics[c] for c in keys & metrics.keys()]),
        (evidence["target_id"], "pm.monthly_target", MonthlyTarget, keys & {"target_gsv", "target_settlement"}),
        (evidence["settlement_id"], "finance.income", SettlementFeedback,
         [field for code, field in SETTLEMENT_AMOUNTS.items() if code in keys]),
    ):
        if pk:
            _plain(policy, resource, related(policy, resource, model.objects.all(), pk=pk), fields)
    personal_fields = keys & {"personal_gsv", "personal_ad_spend"}
    if "personal_month_roi" in keys:
        personal_fields.update(("personal_gsv", "personal_ad_spend"))
    for pk in evidence["attributions"]:
        row = related(policy, "pm.attribution", PerformanceAttribution.objects.all(), pk=pk)
        _plain(policy, "pm.attribution", row, personal_fields)
    require_duty_sources(policy, evidence)
    if LIVE_SECONDS in keys:
        rows = LiveParticipant.objects.filter(pk__in=evidence["live_participant_ids"]).select_related(
            "session__project_version", "session__project_room__project",
        )
        for row in list(rows) or [Ownership(department_id=member.project.department_id)]:
            _plain(policy, "pm.participant", row, PARTICIPANT_FIELDS)


def require_duty_sources(policy, evidence):
    """旧入口和自定义方案都校验采用的月结和个人登记原单读取权。"""
    pk = evidence.get("profit_basis_id")
    if pk:
        result = related(policy, "pm.month_result", MonthResult.objects.select_related("project_version"), pk=pk)
        _plain(policy, "pm.month_result", result, ("profit_amount", "labor_cost"))
    for decision in duty_gsv.confirmed().filter(pk__in=evidence.get("duty_decision_ids", ())).select_related("review"):
        row = related(policy, GSV_RESOURCE, LiveParticipant.objects.all(), pk=decision.review.participant_id)
        _plain(policy, GSV_RESOURCE, row, ("segment", "before", "after", "registration"))


class CommissionMonth(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "review_month", "post": "review_month"}

    def _member(self, policy, value):
        return related(policy, "pm.member", ProjectMember.objects.select_related("project", "project_room").filter(
                           status_code="CONFIRMED"), pk=positive_id(value))

    def _check_selected(self, policy, member, month, rule, expected):
        from .custom_commission_navigation import review_candidates
        if str(rule.pk) != str(expected):
            raise ValidationError("当月方案已更新，请重新选择适用方案。")
        eligible = review_candidates(policy, member.project, {member.role_code: rule}, month)
        if not any(row.pk == member.pk for row in eligible.get(member.role_code, ())):
            raise PolicyDenied()

    def get(self, request):
        validate_query(request, ("member_id", "period_month", "expected_rule_id"))
        raw = request.query_params.get("member_id", "")
        if not raw.isascii() or not raw.isdigit() or len(raw) > 19:
            raise ValidationError("请提供项目成员编号。")
        member = self._member(self.policy, int(raw))
        fields = _rights(self.policy, member)
        month = month_value(request.query_params.get("period_month"))
        rule, mode = month_rule(member, month)
        if "expected_rule_id" in request.query_params:
            self._check_selected(self.policy, member, month, rule, request.query_params["expected_rule_id"])
        amounts = settlement_fields(rule.plan_version.input_schema)
        needs = bool(amounts)
        if needs and not {"settlement_feedback_id", "coverage_note"}.issubset(fields):
            raise PolicyDenied("field")
        record_read(actor=request.user, resource=RESOURCE, action="commission.month.options", target=member.pk)
        return Response({"fields": fields, "needs_settlement": needs, "settlement_fields": amounts, "distribution": mode,
                         "basis_kinds":basis_kinds(self.policy,member.project,rule,mode)},
                        headers={"Cache-Control": "private, no-store"})

    def post(self, request):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or not {"member_id", "period_month"} <= data.keys() or data.keys() - set(MONTH_FIELDS) - {"expected_rule_id"}:
            raise ValidationError("请核对项目成员、月份和原单字段。")
        expected_rule = positive_id(data["expected_rule_id"]) if "expected_rule_id" in data else None
        if "version" in data and (not isinstance(data["version"], str) or len(data["version"]) != 64):
            raise ValidationError("请选择刚刚核对的来源版本。")
        if "reason" in data and (not isinstance(data["reason"], str) or len(data["reason"]) > 500):
            raise ValidationError("更正说明最多 500 字。")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            member = self._member(policy, data["member_id"])
            def authorize(row):
                if not data.keys() - {"expected_rule_id"} <= set(_rights(policy, row)):
                    raise PolicyDenied("field")
            authorize(member)
            month = month_value(data["period_month"])
            rule, mode = month_rule(member, month)
            basis_kinds(policy,member.project,rule,mode)
            if expected_rule:
                self._check_selected(policy, member, month, rule, expected_rule)
            settlement = data.get("settlement_feedback_id")
            if settlement is not None:
                obj = related(policy, "finance.income", SettlementFeedback.objects.filter(project_id=member.project_id),
                              pk=positive_id(settlement))
                _plain(policy, "finance.income", obj, settlement_fields(rule.plan_version.input_schema) or ("settlement_amount",))
            result = review_month(member, month, settlement, data.get("coverage_note"),
                                  version=data.get("version"), reason=data.get("reason"), actor=request.user.pk, expected_rule_id=expected_rule,
                                  authorize_member=authorize, authorize_evidence=lambda keys, origins: _source_rights(policy, keys, origins, member))
            if "version" not in data:
                record_read(actor=request.user, resource=RESOURCE, action="commission.month.preview", target=member.pk)
                return Response(result, headers={"Cache-Control": "private, no-store"})
            record_change(actor=request.user, resource=RESOURCE + ".action.review_month", action="policy.write", target=result)
        return Response(status=204)
