"""按项目读取和发布自定义提成规则，写事务同时校验 HR 方案及项目关联授权。"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.urls import path
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.pm.models import Project
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .models import ProjectCommissionRule
from .monthly_roi_api import month_value
from .scheme_declaration import BIND, CONFIG, SCHEME
from .services.commission_formula import source_catalog
from .services.cooperation_templates import cooperation_templates
from .special_reward_api import urlpatterns as reward_urls
from .services.custom_commission_rules import archive_draft, effective_project_rules, publish_rule, resolve_project_rule, save_draft, trial_configuration
from .workbench_actions import employee_names


LINK_FIELDS = ("project_id", "scheme_id", "audience")
READ_RULE = ("id", "plan_name", "basis", "rule")
HEADERS = {"Cache-Control": "private, no-store"}


class RulePagination(APIPagination):
    """列表的分页器与资源入口共用项目筛选白名单。"""
    allowed_query_params = (*APIPagination.allowed_query_params, "project_id", "period_month")


def readable_rule_projects(context):
    # 方案为全局 HR 主数据。读取项目规则还要同时具有项目及关联字段明文权限。
    states = context.read_fields(SCHEME, "view", Ownership())
    if any(states.get(key) != "PLAIN" for key in READ_RULE):
        raise PolicyDenied("field")
    names = context.departments_with_access("pm.project", "view", plain_fields=("id", "name"))
    bindings = context.departments_with_access(BIND, "view", plain_fields=LINK_FIELDS)
    return context.scope("pm.project", "view").filter(Project.objects.filter(
        department_id__in=names.values("pk")
    )).filter(department_id__in=bindings.values("pk"))


def readable_project(context, project_id, lock=False):
    """复用相同的方案/项目读范围，杜绝通过直传项目编号读取规则。"""
    queryset = readable_rule_projects(context)
    if lock:
        queryset = queryset.select_for_update()
    project = queryset.filter(pk=positive_id(project_id)).first()
    if project is None:
        raise PolicyDenied()
    return project


def _can_write(context, project):
    check_target(context, SCHEME, None, dict.fromkeys(CONFIG))
    check_target(context, BIND, project.department_id, dict.fromkeys(LINK_FIELDS))


def _present(rule, actor_id):
    """仅在目标项目及方案规则均可明读后返回完整草稿。"""
    return {"id": rule.pk, "project_id": rule.project_id, "role_code": rule.role_code, "name": rule.name,
            "effective_month": rule.effective_month.strftime("%Y-%m"), "configuration": rule.configuration,
            "sample_inputs": rule.sample_inputs, "revision": rule.revision,
            "can_archive": actor_id is not None and rule.created_by_id == actor_id and not rule.plan_version_id,
            "status": "PUBLISHED" if rule.plan_version_id else "DRAFT", "plan_version_id": rule.plan_version_id}


class CommissionProjectOptions(ResourceAPIView):
    resource_code = SCHEME
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request):
        pagination = APIPagination()
        validate_query(request, pagination.allowed_query_params)
        page = pagination.paginate_queryset(readable_rule_projects(self.policy).order_by("name", "pk"), request)
        response = pagination.get_paginated_response([{"id": project.pk, "name": project.name} for project in page])
        response["Cache-Control"] = HEADERS["Cache-Control"]
        return response


class CustomCommissionRules(ResourceAPIView):
    """在 HR 方案库维护整份草稿，项目关联和方案字段写权限缺一不可。"""

    resource_code = SCHEME
    action_map = {"get": "view", "post": "create"}
    archive = False

    @report_snapshot()
    def get(self, request):
        pagination = RulePagination()
        validate_query(request, pagination.allowed_query_params)
        value = request.query_params.get("project_id", "")
        if not value.isascii() or not value.isdigit() or len(value) > 19:
            raise ValidationError("请选择项目。")
        project = readable_project(self.policy, int(value))
        try:
            _can_write(self.policy, project)
            can_edit = True
        except PolicyDenied:
            can_edit = False
        rows = ProjectCommissionRule.objects.filter(project=project, archived_at__isnull=True).order_by("-effective_month", "role_code", "-pk")
        month = month_value(request.query_params["period_month"]) if "period_month" in request.query_params else None
        if month:
            current = effective_project_rules(project.pk, month).filter(role_code=OuterRef("role_code"))
            rows = rows.select_related("plan_version").annotate(current_id=Subquery(current.values("pk")[:1]))
        page = pagination.paginate_queryset(rows, request)
        results = [_present(rule, request.user.pk if can_edit else None) for rule in page]
        if month:
            from .custom_commission_navigation import review_candidates
            candidates = review_candidates(self.policy, project, {
                rule.role_code: rule for rule in page if rule.pk == rule.current_id
            }, month, first_only=True)
            for rule, result in zip(page, results):
                if rule.pk == rule.current_id:
                    status = "CURRENT"
                elif rule.published_month is None:
                    status = "DRAFT"
                elif rule.published_month > month:
                    status = "FUTURE"
                else:
                    status = "HISTORICAL"
                result.update(month_status=status, can_review_month=status == "CURRENT" and bool(candidates.get(rule.role_code)))
        response = pagination.get_paginated_response(results)
        response.data.update(can_edit=can_edit, templates=cooperation_templates() if can_edit else [],
                             sources=source_catalog())
        response["Cache-Control"] = HEADERS["Cache-Control"]
        return response

    def post(self, request, pk=None):
        validate_query(request)
        if not isinstance(request.data, dict):
            raise ValidationError("请求数据无效。")
        data = dict(request.data)
        with transaction.atomic(durable=True), control_transaction():
            context = for_user(request.user)
            project = readable_project(context, data.pop("project_id", None), lock=True)
            _can_write(context, project)
            actor = context.current_user()
            revision = data.pop("revision", None)
            if self.archive:
                if data:
                    raise ValidationError("删除草稿只需项目、版本和草稿编号。")
                rule = archive_draft(project_id=project.pk, actor_id=actor.pk, rule_id=pk, revision=revision)
                record_change(actor=actor, resource=f"{SCHEME}.action.archive", action="policy.write", target=rule)
                return Response(status=204)
            if pk is None:
                rule_id = data.pop("id", None)
                rule = save_draft(project_id=project.pk, actor_id=actor.pk, data=data, rule_id=rule_id, revision=revision)
            else:
                if data:
                    raise ValidationError("发布请求只需项目、版本和草稿编号。")
                rule = publish_rule(project_id=project.pk, actor_id=actor.pk, rule_id=pk, revision=revision)
            record_change(actor=actor, resource=f"{SCHEME}.action.create", action="policy.write", target=rule)
        return Response(_present(rule, actor.pk), headers=HEADERS)


class CommissionReviewMembers(ResourceAPIView):
    """从项目档案打开已选版本，只给出本次可办理的成员。"""
    resource_code = SCHEME
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk):
        from .custom_commission_navigation import review_candidates
        validate_query(request, ("project_id", "role_code", "period_month"))
        raw = request.query_params.get("project_id", "")
        if not raw.isascii() or not raw.isdigit() or len(raw) > 19:
            raise ValidationError("请选择项目。")
        project = readable_project(self.policy, int(raw))
        month = month_value(request.query_params.get("period_month"))
        role = request.query_params.get("role_code", "")
        rule = resolve_project_rule(project.pk, role, month)
        if rule is None or rule.pk != pk:
            raise PolicyDenied()
        members = review_candidates(self.policy, project, {role: rule}, month).get(role, [])
        if not members:
            raise PolicyDenied()
        names = employee_names(self.policy, {row.employee_id for row in members})
        return Response({"project_name": project.name, "rule_name": rule.name, "members": [
            {"id": row.pk, "employee_id": row.employee_id, "employee_name": names.get(row.employee_id)} for row in members
        ]}, headers=HEADERS)


class CommissionTrial(ResourceAPIView):
    """由经办人输入的样例仅在内存运算，不读取项目原数或保存工资。"""

    resource_code = SCHEME
    action_map = {"post": "view"}

    def post(self, request):
        validate_query(request)
        required = {"project_id", "configuration", "sample_inputs"}
        if (not isinstance(request.data, dict) or not required.issubset(request.data)
                or set(request.data) - (required | {"recipients"})):
            raise ValidationError("试算请求无效。")
        readable_project(self.policy, request.data["project_id"])
        return Response(trial_configuration(request.data["configuration"], request.data["sample_inputs"],
                                            request.data.get("recipients")), headers=HEADERS)


urlpatterns = [
    *reward_urls,
    path("custom-commission-rules/", CustomCommissionRules.as_view()),
    path("custom-commission-rules/project-options/", CommissionProjectOptions.as_view()),
    path("custom-commission-rules/trial/", CommissionTrial.as_view()),
    path("custom-commission-rules/<int:pk>/review-members/", CommissionReviewMembers.as_view()),
    path("custom-commission-rules/<int:pk>/archive/", CustomCommissionRules.as_view(archive=True, action_map={"post": "create"})),
    path("custom-commission-rules/<int:pk>/publish/", CustomCommissionRules.as_view(action_map={"post": "create"})),
]
