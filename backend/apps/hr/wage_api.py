"""员工详情内维护本次任用的工资标准，按当前任职及标准起始日的归属双重授权。"""
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch, Q, Subquery
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.pm.workbench_params import day, request_key
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from .models import Assignment, RecordStatus
from .payroll_input_models import WageStandard, WageStandardItem
from .services.employment import _lock_employee
from .services.payroll_inputs import confirm_wage_standard, get_wage_standard_item_amount, get_wage_standard_segments
from .services.wage_entry import ITEMS, matches_entry_rules, save_wage_entry
from .wage_declaration import RESOURCE
from .workbench_actions import roster_rows


def check_access(policy, row, action):
    """两个部门范围都满足后才允许展示金额或办理。"""
    policy.require_object(RESOURCE, action, row)
    if policy.read_fields(RESOURCE, "view", row)["standard"] != "PLAIN":
        raise PolicyDenied("field")
    if action in {"create", "import"}:
        policy.require_write_fields(RESOURCE, action, row, ("standard",))


def permitted(policy, row, action):
    try:
        check_access(policy, row, action)
        return True
    except PolicyDenied:
        return False


def roster_row(policy, pk):
    return related(policy, "hr.employee", roster_rows("current") | roster_rows("left"), pk=pk)


def readable_assignments(policy, rows):
    return policy.scope("hr.employee", "view").filter(rows).filter(
        department_id__in=policy.departments_with_access(RESOURCE, "view", plain_fields=("standard",))
    )


def assignments(policy, employee_id):
    return readable_assignments(policy, Assignment.objects.filter(
        employment__employee_id=employee_id, status_code=RecordStatus.CONFIRMED))


def origin_on(policy, job, start):
    origin = assignments(policy, job.employee_id).filter(employment=job, valid_from__lte=start).filter(
        Q(valid_to__gt=start) | Q(valid_to__isnull=True)).first()
    if not origin:
        raise PolicyDenied("context")
    return origin


def visible(policy, row):
    job = row.employment
    origins = assignments(policy, job.employee_id).filter(valid_from__lte=OuterRef("valid_from")).filter(
        Q(valid_to__gt=OuterRef("valid_from")) | Q(valid_to__isnull=True))
    # 原有员工级来源可在任用内查阅。确认与换版只对本次任用内起始的标准办理。
    standards = WageStandard.objects.filter(employee_id=job.employee_id).filter(Q(employment=job) |
        Q(employment__isnull=True, valid_from__lte=job.left_on or date.max)).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=job.hired_on))
    return standards.filter(Exists(origins)).order_by("-valid_from", "-version_no")


def check_sources(policy, row, standard, action):
    if standard.employment_id != row.employment_id:
        raise PolicyDenied()
    check_access(policy, origin_on(policy, row.employment, standard.valid_from), action)
    sources = set()
    if action == "confirm":
        sources.add(standard.corrects_draft_id)
    if action == "confirm" or standard.status_code == RecordStatus.DRAFT:
        sources.add(standard.supersedes_id)
    for pk in sources - {None}:
        prior = visible(policy, row).filter(pk=pk, employment=row.employment).first()
        if prior is None:
            raise PolicyDenied()
        check_access(policy, origin_on(policy, row.employment, prior.valid_from), action)


def can_act(policy, row, standard, action):
    try:
        check_access(policy, row, action)
        check_sources(policy, row, standard, action)
        return True
    except PolicyDenied:
        return False


def describe(standard):
    return {"id": standard.pk, "version": standard.version_no, "start": standard.valid_from,
            "end": standard.valid_to, "status": standard.status_code, "reason": standard.change_reason,
            "items": [{"code": item.item_code, "name": item.item_name_snapshot,
                       "policy": item.attendance_policy_code, "amount": format(get_wage_standard_item_amount(item), ".2f")}
                      for item in standard.items.all()]}


class SourcePagination(APIPagination):
    """工资与社保历史共用的原单筛选，只能在已经授权的查询集合中定位。"""
    allowed_query_params = (*APIPagination.allowed_query_params, "source_id")

    def paginate_queryset(self, queryset, request, view=None):
        value = request.query_params.get("source_id")
        if value is not None:
            if not value.isascii() or not value.isdecimal() or len(value) > 19:
                raise ValidationError("原单编号无效。")
            queryset = queryset.filter(pk=positive_id(int(value)))
        return super().paginate_queryset(queryset, request, view)


class Wages(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view", "post": "create"}

    def get(self, request, pk):
        row = roster_row(self.policy, pk)
        check_access(self.policy, row, "view")
        job = row.employment
        on = min(timezone.localdate(), job.left_on or timezone.localdate())
        readable = visible(self.policy, row)
        versions = readable.annotate(
            draft_replaced=Exists(WageStandard.objects.filter(corrects_draft_id=OuterRef("pk"))),
            corrected_from_version=Subquery(readable.filter(pk=OuterRef("corrects_draft_id")).values("version_no")[:1]),
        ).prefetch_related(Prefetch(
            "items", queryset=WageStandardItem.objects.order_by("display_order", "pk")))
        pagination = SourcePagination()
        page = pagination.paginate_queryset(versions, request)
        record_read(actor=request.user, resource=RESOURCE, action="view", target=row.pk)
        rows = []
        for standard in page:
            rows.append({
                **describe(standard),
                "draft_replaced": standard.draft_replaced, "corrected_from_version": standard.corrected_from_version,
                "can_confirm": standard.status_code == RecordStatus.DRAFT and not standard.draft_replaced
                    and matches_entry_rules(standard) and can_act(self.policy, row, standard, "confirm"),
                "can_replace": standard.status_code in (RecordStatus.DRAFT, RecordStatus.CONFIRMED)
                    and not standard.draft_replaced and can_act(self.policy, row, standard, "create"),
            })
        response = pagination.get_paginated_response(rows)
        if "source_id" not in request.query_params:
            try:
                current = get_wage_standard_segments(employee_id=job.employee_id, employment_id=job.pk,
                            valid_from=on, valid_to=on+timedelta(days=1))[0].standard.pk
            except ValidationError:
                current = None
            active = versions.filter(pk=current).first() if current else None
            response.data.update(as_of=on, active=describe(active) if active else None,
                can_create=permitted(self.policy, row, "create"), choices=[
                    {"code": key, "name": value[0], "policy": value[1]} for key, value in ITEMS.items()])
        response["Cache-Control"] = "private, no-store"
        return response

    def post(self, request, pk, standard_id=None):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict):
            raise ValidationError("工资标准数据无效。")
        with transaction.atomic(durable=True), control_transaction():
            policy = for_user(request.user)
            row = roster_row(policy, pk)
            _lock_employee(row.employment.employee_id)
            row = roster_row(policy, pk)
            check_access(policy, row, self.action)
            job = row.employment
            if self.action == "confirm":
                if data:
                    raise ValidationError("确认无需提交明细。")
                standard = visible(policy, row).filter(pk=standard_id, employment=job).first()
                if not standard:
                    raise PolicyDenied()
                check_sources(policy, row, standard, "confirm")
                if not matches_entry_rules(standard):
                    raise ValidationError("草稿的工资项目或折算方式与现行标准不符。")
                result = confirm_wage_standard(standard.pk, actor_id=request.user.pk)
            else:
                if data.keys() - {"start","end","amounts","predecessor","predecessor_status","reason"} or not {"start","amounts"} <= data.keys():
                    raise ValidationError("工资标准字段无效。")
                start = day(data["start"])
                check_access(policy, origin_on(policy, job, start), "create")
                predecessor = data.get("predecessor")
                if "predecessor_status" in data and (not predecessor or data["predecessor_status"] not in
                                                      (RecordStatus.DRAFT, RecordStatus.CONFIRMED)):
                    raise ValidationError("前版状态无效。")
                if predecessor is not None:
                    prior = visible(policy, row).filter(pk=positive_id(predecessor), employment=job).first()
                    if not prior:
                        raise PolicyDenied()
                    if "predecessor_status" in data and data["predecessor_status"] != prior.status_code:
                        raise ValidationError("前版状态已变化，请重新核对后办理。")
                    check_sources(policy, row, prior, "create")
                result = save_wage_entry(job, start=start, end=day(data["end"]) if data.get("end") is not None else None,
                    amounts=data["amounts"], predecessor=predecessor, reason=data.get("reason"),
                    key=request_key(request, RESOURCE), actor_id=request.user.pk)
            record_change(actor=request.user, action="policy.write", target=result, resource=f"{RESOURCE}.action.{self.action}")
        return Response(status=204)


urlpatterns = [
    path("employees/<int:pk>/wage-standards/", Wages.as_view()),
    path("employees/<int:pk>/wage-standards/<int:standard_id>/confirm/", Wages.as_view(action_map={"post":"confirm"})),
]
