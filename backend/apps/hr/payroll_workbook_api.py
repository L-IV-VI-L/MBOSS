"""正式工资、社保 Excel 办理接口与员工详情的月度社保凭据。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.urls import path
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.pm.workbench_params import request_key
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from kit.workbook_import import WORKBOOK_JSON_BYTES

from .models import Assignment, RecordStatus, SocialInput
from .services.employment import _lock_employee
from .services.payroll_inputs import _save_prepared_social_input, confirm_social_input
from .services.payroll_workbook import bill_month, process, template
from .services.social_entry import describe_social_bill, prepare_social_bill
from .social_bill_access import check_month, month_segments, social_access
from .wage_api import SourcePagination, check_access, check_sources, origin_on, roster_row, visible
from .wage_declaration import RESOURCE, SOCIAL_RESOURCE
from .workbench_actions import roster_rows

TYPES = {"wage": (RESOURCE, "standard"), "social": (SOCIAL_RESOURCE, "bill")}


class WorkbookAccess:
    """只在工号可明文查看的花名册中定位人员，再检查业务字段及归属。"""
    def __init__(self, policy, kind):
        self.policy = policy
        self.kind = kind
        self.checked_departments = set()
        resource, field = TYPES[kind]
        policy.require_action(resource, "import")
        self.readable = policy.departments_with_access("hr.employee", "view", plain_fields=("employee_no",))
        self.scope = policy.departments_with_access(resource, "view", plain_fields=(field,))

    def roster(self, numbers):
        rows = (roster_rows("current") | roster_rows("left")).filter(department_id__in=self.readable).filter(
            department_id__in=self.scope, employment__employee_no__in=numbers)
        return {row.employment.employee_no: row for row in rows}

    def check_department(self, row):
        # 花名册及这两项资源均按任职部门归属。同次预检/提交只重复使用已校验的部门，两个请求不共享权限。
        if row.department_id not in self.checked_departments:
            self.policy.require_object("hr.employee", "view", row)
            if self.kind == "wage":
                check_access(self.policy, row, "import")
            else:
                social_access(self.policy, row, "import")
            self.checked_departments.add(row.department_id)

    def require(self, row, start, version):
        try:
            self.check_department(row)
            if self.kind == "wage":
                origin = Assignment.objects.filter(employment=row.employment, status_code=RecordStatus.CONFIRMED,
                    valid_from__lte=start).filter(Q(valid_to__gt=start) | Q(valid_to__isnull=True)).first()
                if origin is None:
                    raise ValidationError("生效日不在本次任用的有效任职期间。")
                self.check_department(origin)
                if version is None:
                    return None
                prior = visible(self.policy, row).filter(employment=row.employment, version_no=version,
                                                        status_code__in=(RecordStatus.DRAFT, RecordStatus.CONFIRMED)).first()
                if prior:
                    check_sources(self.policy, row, prior, "import")
            else:
                for segment in month_segments(row, start):
                    self.check_department(segment)
                if version is None:
                    return None
                prior = SocialInput.objects.filter(employee_id=row.employment.employee_id,
                                                   period_month=start, revision_no=version).first()
            if prior is None:
                raise ValidationError("找不到可办理的前版，请核对版本号。")
            return prior.pk
        except PolicyDenied as exc:
            raise ValidationError("工号不存在或超出办理范围。") from exc


def available_imports(policy):
    kinds = []
    for kind, (resource, field) in TYPES.items():
        try:
            access = WorkbookAccess(policy, kind)
            caps = policy.create_capabilities(resource, (field,), action="import")
            if field in caps["create_fields"] and access.readable.filter(pk__in=access.scope).exists():
                kinds.append(kind)
        except PolicyDenied:
            pass
    return kinds


class WorkbookView(ResourceAPIView):
    """下载空模板，或逐行预检、整批登记。权限与员工行锁覆盖到事务提交。"""
    action_map = {"get": "import"}
    kind = "wage"
    commit = False

    def get(self, request):
        validate_query(request)
        return HttpResponse(template(self.kind), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="mboss-{self.kind}-v2.xlsx"', "Cache-Control": "private, no-store"})

    def post(self, request):
        validate_query(request)
        if int(request.META.get("CONTENT_LENGTH") or 0) > WORKBOOK_JSON_BYTES:
            raise ValidationError("文件超过导入上限。")
        keys = {"source_record_key", "workbook_data"} | ({"preview_token"} if self.commit else set())
        if not isinstance(request.data, dict) or set(request.data) != keys:
            raise ValidationError("导入字段无效。")
        if self.commit:
            with transaction.atomic(durable=True), control_transaction():
                access = WorkbookAccess(for_user(request.user), self.kind)
                report = self.review(request, access)
                if report["committed"]:
                    record_change(actor=request.user, action="policy.write", resource=self.resource_code+".action.import",
                                  count=sum(row["status"] == "READY" for row in report["rows"]))
        else:
            report = self.review(request, WorkbookAccess(self.policy, self.kind))
        return Response(report, headers={"Cache-Control":"private, no-store"})

    def review(self, request, access):
        """记录已返回的薪保明细读取，同一批只写一条审计，不记录工号和金额。"""
        report = process(self.kind, **request.data, access=access, commit=self.commit, actor_id=request.user.pk)
        if any("review" in row for row in report["rows"]):
            record_read(actor=request.user, resource=self.resource_code, action="workbook.review")
        return report


class SocialBills(ResourceAPIView):
    """员工详情按月登记、更正和确认同一条账单版本链。"""
    resource_code = SOCIAL_RESOURCE
    action_map = {"get": "view", "post": "create"}

    def get(self, request, pk):
        pager = SourcePagination()
        pager.allowed_query_params = (*pager.allowed_query_params, "month")
        validate_query(request, pager.allowed_query_params)
        month = bill_month(request.query_params.get("month"))
        row = roster_row(self.policy, pk)
        check_month(self.policy, row, month, "view")
        allowed = set()
        for action in ("create", "confirm"):
            try:
                check_month(self.policy, row, month, action)
                allowed.add(action)
            except PolicyDenied:
                pass
        history = SocialInput.objects.filter(employee_id=row.employment.employee_id, period_month=month).order_by("-revision_no")
        page = pager.paginate_queryset(history.prefetch_related("items"), request)
        current = history.values_list("pk", flat=True).first()
        effective = history.filter(status_code=RecordStatus.CONFIRMED).values_list("pk", flat=True).first()
        result = []
        for bill in page:
            result.append({**describe_social_bill(bill), "effective": bill.pk == effective,
                "can_replace": "create" in allowed and bill.pk == current,
                "can_confirm": "confirm" in allowed and bill.pk == current
                and bill.status_code == RecordStatus.DRAFT})
        record_read(actor=request.user, resource=SOCIAL_RESOURCE, action="view", target=row.pk)
        response = pager.get_paginated_response(result)
        response.data["can_create"] = "create" in allowed and current is None
        response["Cache-Control"] = "private, no-store"
        return response

    def post(self, request, pk, bill_id=None):
        validate_query(request)
        with transaction.atomic(durable=True), control_transaction():
            policy = for_user(request.user)
            row = roster_row(policy, pk)
            _lock_employee(row.employment.employee_id)
            row = roster_row(policy, pk)
            if self.action == "confirm":
                if request.data != {}:
                    raise ValidationError("确认无需提交金额。")
                bill = SocialInput.objects.filter(pk=bill_id, employee_id=row.employment.employee_id).first()
                if bill is None:
                    raise PolicyDenied()
                check_month(policy, row, bill.period_month, "confirm")
                result = confirm_social_input(bill.pk, actor_id=request.user.pk)
            else:
                result = self.register(request, policy, row)
            record_change(actor=request.user, action="policy.write", target=result,
                          resource=f"{SOCIAL_RESOURCE}.action.{self.action}")
        return Response(status=204)

    def register(self, request, policy, row):
        """锁内重查人月归属，沿用来源键和前版校验，重复发送保留原版本。"""
        data = request.data
        required = {"month", "amounts", "reference"}
        if (not isinstance(data, dict) or not required <= data.keys()
                or data.keys() - required - {"contribution_base", "predecessor", "reason"}):
            raise ValidationError("社保账单字段无效。")
        month = bill_month(data["month"])
        check_month(policy, row, month, "create")
        if not isinstance(data["reference"], str) or not data["reference"].strip():
            raise ValidationError("请填写实际账单依据。")
        prior = data.get("predecessor")
        if prior is not None:
            prior = positive_id(prior)
        elif data.get("reason"):
            raise ValidationError("首次登记无需更正原因。")
        entry = prepare_social_bill(employee_id=row.employment.employee_id, period_month=month,
            source_system_code="HR_WORKBENCH", source_record_key=request_key(request, SOCIAL_RESOURCE),
            source_version_key="1", source_reference=data["reference"], amounts=data["amounts"],
            contribution_base=data.get("contribution_base"), supersedes_id=prior, change_reason=data.get("reason"))
        return _save_prepared_social_input(entry, actor_id=request.user.pk)


urlpatterns = [
    path("employees/<int:pk>/social-bills/", SocialBills.as_view()),
    path("employees/<int:pk>/social-bills/<int:bill_id>/confirm/", SocialBills.as_view(action_map={"post": "confirm"})),
]
for kind, (resource, _) in TYPES.items():
    for step, method in (("template", "get"), ("preflight", "post"), ("commit", "post")):
        urlpatterns.append(path(f"payroll-import/{kind}/{step}/", WorkbookView.as_view(
            kind=kind, resource_code=resource, action_map={method: "import"}, commit=step == "commit")))
