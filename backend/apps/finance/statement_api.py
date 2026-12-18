"""公司财报从受权台账办理，文件内容仅由单独的下载动作提供。"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.http import HttpResponse
from django.utils.http import content_disposition_header
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .services import financial_statements as archive
from .statement_declaration import FIELDS, RESOURCE, WRITE
from .statement_models import FinancialStatement


class StatementPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "subject", "kind", "from_day", "to_day", "history")


def row_actions(policy, row, can_create):
    """入口只提示当前版本可办理的动作；提交时再次核实授权和最新状态。"""
    actions = []
    if can_create and not row.has_newer and row.status != "DRAFT":
        actions.append("revise")
    for action, enabled in (("download", row.status != "WITHDRAWN"), ("publish", row.status == "DRAFT"),
                            ("withdraw", row.status != "WITHDRAWN")):
        if not enabled:
            continue
        try:
            policy.require_object(RESOURCE, action, row)
            if action == "download" and policy.read_fields(RESOURCE, action, row).get("content") != "PLAIN":
                continue
            if action == "withdraw":
                policy.require_write_fields(RESOURCE, action, row, ("withdraw_reason",))
        except PolicyDenied:
            continue
        actions.append(action)
    return actions


class Statements(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get":"view", "post":"create"}
    parser_classes = (MultiPartParser,)

    @projected_list
    def get(self, request):
        params = request.query_params
        validate_query(request, StatementPagination.allowed_query_params)
        self.policy.require_query_fields(RESOURCE, "view", archive.GROUP_FIELDS)
        rows = self.policy.scope(RESOURCE, "view").filter(FinancialStatement.objects.all())
        newer = FinancialStatement.objects.filter(subject_code=OuterRef("subject_code"), kind=OuterRef("kind"),
                                                  period_key=OuterRef("period_key"), revision_no__gt=OuterRef("revision_no"))
        rows = rows.annotate(has_newer=Exists(newer))
        if params.get("history", "0") not in ("0","1"):
            raise ValidationError("版本范围无效。")
        if params.get("history") != "1":
            # 发布的前一版在新版草稿准备期间仍有效。撤销后的组保留最新记录用于回查和继续换版。
            rows = rows.filter(Q(has_newer=False) | Q(status="PUBLISHED"))
        if "kind" in params:
            if params["kind"] not in ("BALANCE", "PROFIT"):
                raise ValidationError("报表种类无效。")
            rows = rows.filter(kind=params["kind"])
        if "subject" in params:
            rows = rows.filter(subject_code=params["subject"])
        first = archive.period_day(params["from_day"]) if "from_day" in params else None
        last = archive.period_day(params["to_day"]) if "to_day" in params else None
        if first and last and first > last:
            raise ValidationError("截止日筛选起止颠倒。")
        if first:
            rows = rows.filter(period_end__gte=first)
        if last:
            rows = rows.filter(period_end__lte=last)
        rights = self.policy.create_capabilities(RESOURCE, WRITE)
        can_create = rights["can_create"] and set(WRITE) <= set(rights["create_fields"])
        pager = StatementPagination()
        page = pager.paginate_queryset(rows.order_by("-period_end","subject_code","kind","-revision_no","-id"), request)
        values = []
        for row in page:
            info = self.policy.project(RESOURCE, "view", row, {k:getattr(row,k) for k in FIELDS if k != "content"})
            info["actions"] = row_actions(self.policy, row, can_create)
            values.append(info)
        response = pager.get_paginated_response(values)
        # 历史主体及停用主体也能查，上传仅可选当前启用项。名称读权与编号各自判断。
        names = self.policy.read_fields(RESOURCE, "view", Ownership()).get("subject_name") == "PLAIN"
        active = list(archive.subjects().values_list("code","name"))
        historic = self.policy.scope(RESOURCE, "view").filter(FinancialStatement.objects.all()).values_list("subject_code","subject_name").distinct()
        available = dict(historic)
        active = dict(active)
        available.update(active)
        response.data.update(can_create=can_create, subjects=[{"code":code, "name":name if names else code,
            "active":code in active} for code,name in sorted(available.items())])
        response["Cache-Control"] = "private, no-store"
        record_read(actor=request.user, resource=RESOURCE, action="view")
        return response

    def post(self, request):
        validate_query(request)
        # 拒绝超限和重复字段。文件与上传元数据同一事务提交，失败不留下空白草稿。
        if int(request.META.get("CONTENT_LENGTH") or 0) > settings.MBOSS_FILE_MAX_BYTES+65536:
            return Response(status=413)
        required = {"subject_code","kind","period_end","expected_revision","file"}
        data = request.data
        if not required <= set(data) or set(data)-required-{"remark","period_start"} or any(len(data.getlist(k))!=1 for k in data):
            raise ValidationError("上传字段无效。")
        upload = request.FILES.get("file")
        if set(request.FILES) != {"file"} or upload is None:
            raise ValidationError("请选择财报原件。")
        if upload.size > settings.MBOSS_FILE_MAX_BYTES:
            return Response(status=413)
        archive.draft(request.user, data, upload, request.headers.get("Idempotency-Key"))
        return Response(status=204)


class StatementCommand(ResourceAPIView):
    resource_code = RESOURCE

    def post(self, request, pk):
        validate_query(request)
        expected = {"reason"} if self.action == "withdraw" else set()
        if not isinstance(request.data, dict) or set(request.data) != expected:
            raise ValidationError("办理字段无效。")
        archive.transition(request.user, pk, self.action, request.data.get("reason", ""))
        return Response(status=204)


class StatementFile(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get":"download"}

    def get(self, request, pk):
        validate_query(request)
        content, name, media = archive.download(request.user, pk)
        reply = HttpResponse(content, content_type=media)
        reply["Content-Disposition"] = content_disposition_header(True, name)
        reply["Cache-Control"] = "private, no-store"
        reply["X-Content-Type-Options"] = "nosniff"
        return reply
