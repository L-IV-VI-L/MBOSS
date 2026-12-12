"""绩效方案库里的部门专项模板，使用 HR 方案字段权限，按版本留存。"""
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import path
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .models import SpecialRewardTemplate
from .scheme_declaration import CONFIG, SCHEME
from .services.special_reward_templates import archive_template, catalog, terms_for, trial


HEADERS = {"Cache-Control": "private, no-store"}


def readable(policy):
    states = policy.read_fields(SCHEME, "view", Ownership())
    if any(states.get(field) != "PLAIN" for field in ("id", "plan_name", "basis", "rule")):
        raise PolicyDenied("field")


def uuid_value(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError) as err:
        raise ValidationError("方案或请求标识无效。") from err


def present(row):
    return {"id": row.pk, "name": row.name, "kind": row.event_type_code, "terms": row.terms, "series": str(row.series),
            "revision": row.revision_no, "previous_id": row.previous_id, "current": not hasattr(row, "successor")}


class TemplatePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "series")


class RewardTemplates(ResourceAPIView):
    resource_code = SCHEME
    action_map = {"get": "view", "post": "create"}

    @report_snapshot()
    def get(self, request):
        pagination = TemplatePagination()
        validate_query(request, pagination.allowed_query_params)
        readable(self.policy)
        rows = SpecialRewardTemplate.objects.filter(archived_at__isnull=True).select_related("successor")
        series = request.query_params.get("series")
        if series is None:
            rows = rows.filter(successor__isnull=True)
        else:
            rows = rows.filter(series=uuid_value(series))
        page = pagination.paginate_queryset(rows.order_by("-pk"), request)
        caps = self.policy.create_capabilities(SCHEME, CONFIG)
        can_edit = caps["can_create"] and set(CONFIG) <= set(caps["create_fields"])
        owned = set(SpecialRewardTemplate.objects.filter(
            series__in=[row.series for row in page], previous__isnull=True, created_by=request.user
        ).values_list("series", flat=True)) if can_edit else set()
        results = [present(row) | {"can_archive": row.series in owned and not hasattr(row, "successor")} for row in page]
        response = pagination.get_paginated_response(results)
        response.data.update(catalog=list(catalog().values()), can_edit=can_edit)
        response["Cache-Control"] = HEADERS["Cache-Control"]
        return response

    def post(self, request):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or set(data) != {"name", "kind", "terms", "request_key", "previous_id"}:
            raise ValidationError("请核对保存的专项方案字段。")
        name = data["name"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 128:
            raise ValidationError("请填写最多 128 字的方案名称。")
        kind = data["kind"]
        terms = terms_for(kind, data["terms"])
        key = uuid_value(data["request_key"])
        prior = None if data["previous_id"] is None else positive_id(data["previous_id"])
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            readable(policy)
            check_target(policy, SCHEME, None, dict.fromkeys(CONFIG))
            existing = SpecialRewardTemplate.objects.filter(created_by=request.user, request_key=key).first()
            if existing:
                if existing.archived_at:
                    raise ValidationError("该方案已删除，请重新建档。")
                if (existing.name, existing.event_type_code, existing.terms, existing.previous_id) != (name.strip(), kind, terms, prior):
                    raise ValidationError("本次保存请求对应的内容有变化，请重新读取。")
                return Response(present(existing), headers=HEADERS)
            previous = None
            if prior is not None:
                previous = SpecialRewardTemplate.objects.select_for_update().filter(pk=prior, archived_at__isnull=True).first()
                if previous is None or previous.event_type_code != kind or hasattr(previous, "successor"):
                    raise ValidationError("该版本已更新或类型有变化，请重新读取。")
            row = SpecialRewardTemplate.objects.create(name=name.strip(), event_type_code=kind, terms=terms,
                previous=previous, series=previous.series if previous else uuid4(), revision_no=previous.revision_no+1 if previous else 1,
                request_key=key, created_by=request.user, updated_by=request.user)
            record_change(actor=request.user, action="policy.write", resource=SCHEME+".action.create", target=row)
            return Response(present(row), headers=HEADERS)


class RewardArchive(ResourceAPIView):
    resource_code = SCHEME
    action_map = {"post": "create"}

    def post(self, request, pk):
        validate_query(request)
        if not isinstance(request.data, dict) or set(request.data) != {"revision"}:
            raise ValidationError("请核对专项方案版本。")
        with transaction.atomic(durable=True), control_transaction():
            policy = for_user(request.user)
            readable(policy)
            check_target(policy, SCHEME, None, dict.fromkeys(CONFIG))
            actor = policy.current_user()
            row = archive_template(template_id=pk, revision=positive_id(request.data["revision"]), actor_id=actor.pk)
            record_change(actor=actor, action="policy.write", resource=SCHEME+".action.archive", target=row)
        return Response(status=204)


class RewardTemplateTrial(ResourceAPIView):
    resource_code = SCHEME
    action_map = {"post": "view"}

    def post(self, request):
        validate_query(request)
        readable(self.policy)
        data = request.data
        if not isinstance(data, dict) or set(data) != {"kind", "terms", "samples"}:
            raise ValidationError("请填写专项试算参数和样例。")
        return Response(trial(data["kind"], data["terms"], data["samples"]), headers=HEADERS)


urlpatterns = [
    path("special-reward-templates/", RewardTemplates.as_view()),
    path("special-reward-templates/<int:pk>/archive/", RewardArchive.as_view()),
    path("special-reward-templates/trial/", RewardTemplateTrial.as_view()),
]
