"""外部榜单按获准品牌、整榜期间和来源查询；预览、确认与原件下载每次重新授权。"""

from hashlib import sha256
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.http import HttpResponse
from django.urls import path
from django.utils.http import content_disposition_header
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from apps.hr.models import Assignment
from apps.hr.roster_filters import readable
from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from .external_rank_declaration import RESOURCE, LABELS, WRITE
from .external_rank_models import ExternalHostRank
from .models import Project
from .services import external_host_ranks as ranks


def private(data, **kwargs):
    return Response(data, headers={"Cache-Control": "private, no-store"}, **kwargs)


def scoped(policy):
    return (
        policy.scope(RESOURCE, "view")
        .filter(ExternalHostRank.objects.defer("content", "rankings"))
        .order_by("-period_end", "-pk")
    )


def names(policy, ids):
    """榜单只存稳定编号；昵称不用于匹配。显示姓名时另核对当前账号能读的 HR 员工。"""
    if not readable(policy, "hr.employee", "employee_id", "full_name"):
        return {}
    jobs = policy.scope("hr.employee", "view").filter(
        Assignment.objects.filter(employment__employee_id__in=ids)
    )
    return dict(
        jobs.order_by().values_list("employment__employee_id", "employment__employee__full_name").distinct()
    )


def packet(policy, row, *, show_rows=False):
    metadata = policy.project(
        RESOURCE, "view", row, {k: getattr(row, k) for k in LABELS if k not in ("content", "rankings")}
    )
    plain = policy.read_fields(RESOURCE, "view", row).get("rankings") == "PLAIN"
    metadata["can_open"] = plain
    if show_rows:
        if not plain:
            raise PolicyDenied("field")
        people = names(policy, [r["employee_id"] for r in row.rankings])
        metadata["rankings"] = [
            {**r, **({"employee_name": people[r["employee_id"]]} if r["employee_id"] in people else {})}
            for r in row.rankings
        ]
    try:
        read = policy.read_fields(RESOURCE, "download", row)
        metadata["can_download"] = (
            plain and read.get("content") == "PLAIN" and read.get("rankings") == "PLAIN"
        )
    except PolicyDenied:
        metadata["can_download"] = False
    return metadata


class RankPage(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "start", "end", "project_name", "history")


class ExternalRanks(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk=None):
        if pk is not None:
            validate_query(request)
            row = scoped(self.policy).filter(pk=pk).first()
            if row is None:
                raise PolicyDenied()
            result = packet(self.policy, row, show_rows=True)
            record_read(actor=request.user, resource=RESOURCE, action="view", target=pk)
            return private(result)
        validate_query(request, RankPage.allowed_query_params)
        params = request.query_params
        self.policy.require_query_fields(RESOURCE, "view", ranks.GROUP + ("revision_no",))
        start, end = ranks.period(params.get("start")), ranks.period(params.get("end"))
        if start > end or params.get("history", "0") not in ("0", "1"):
            raise ValidationError("期间或版本范围无效。")
        # 外部名次仅属于该份榜单的完整比较期间，不跨期累加，也不按已显示的人数重排。
        rows = scoped(self.policy).filter(period_start=start, period_end=end)
        if params.get("project_name"):
            self.policy.require_query_fields(RESOURCE, "view", ("project_name",))
            rows = rows.filter(project_name__icontains=params["project_name"].strip())
        if params.get("history") != "1":
            newer = ExternalHostRank.objects.filter(
                **{k: OuterRef(k) for k in ranks.GROUP}, revision_no__gt=OuterRef("revision_no")
            )
            rows = rows.filter(~Exists(newer))
        pager = RankPage()
        values = [packet(self.policy, row) for row in pager.paginate_queryset(rows, request)]
        reply = pager.get_paginated_response(values)
        caps = self.policy.create_capabilities(RESOURCE, WRITE)
        reply.data["can_import"] = caps["can_create"] and set(WRITE) <= set(caps["create_fields"])
        reply["Cache-Control"] = "private, no-store"
        return reply


class ExternalRankOptions(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "create"}

    @report_snapshot()
    def get(self, request):
        validate_query(request, ("project_id", "start", "end"))
        self.policy.require_query_fields("pm.project", "view", ("id", "name"))
        self.policy.require_query_fields(RESOURCE, "view", ranks.GROUP + ("source_name", "rankings"))
        allowed = self.policy.departments_with_access(RESOURCE, "create", writable_fields=WRITE)
        projects = self.policy.scope("pm.project", "view").filter(
            Project.objects.filter(department_id__in=allowed.values("id"))
        )
        menus = {
            "projects": list(projects.order_by("name", "id").values("id", "name")),
            "sources": list(ranks.available_sources().order_by("sort_order", "id").values("code", "name")),
        }
        if "project_id" in request.query_params:
            start, end = (
                ranks.period(request.query_params.get("start")),
                ranks.period(request.query_params.get("end")),
            )
            if start > end:
                raise ValidationError("开始日不能晚于结束日。")
            _, members = ranks.sources_for(
                self.policy, ranks.positive(request.query_params["project_id"]), start, end
            )
            keys = members.order_by("employee_id").values_list("employee_id", flat=True).distinct()
            menus.update(employee_ids=list(keys[:100]), employee_count=keys.count())
        return private(menus)


class ExternalRankUpload(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post": "create"}
    parser_classes = (MultiPartParser,)
    confirm = False

    def post(self, request):
        validate_query(request)
        if int(request.META.get("CONTENT_LENGTH") or 0) > ranks.MAX_BYTES + 65536:
            return private({}, status=413)
        params = request.data
        required = {"project_id", "source_code", "period_start", "period_end", "metric", "file"}
        if self.confirm:
            required.add("token")
        if (
            not required <= set(params)
            or set(params) - required - {"reason"}
            or set(request.FILES) != {"file"}
            or any(len(params.getlist(k)) != 1 for k in params)
        ):
            raise ValidationError("榜单文件或元数据不完整。")
        return private(ranks.ingest(request.user, params, request.FILES["file"], confirm=self.confirm))


class ExternalRankDownload(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "download"}

    def get(self, request, pk):
        validate_query(request)
        with control_transaction():
            policy = for_user(request.user)
            row = scoped(policy).filter(pk=pk).first()
            if row is None or not packet(policy, row)["can_download"]:
                raise PolicyDenied()
            content = bytes(row.content)
            if sha256(content).hexdigest() != row.sha256:
                raise ValidationError("原件校验失败。")
            suffix = row.filename.rsplit(".", 1)[-1].lower()
            name = (
                row.filename
                if policy.read_fields(RESOURCE, "download", row).get("filename") == "PLAIN"
                else "ranks." + suffix
            )
            record_read(actor=request.user, resource=RESOURCE, action="download", target=pk)
            return HttpResponse(
                content,
                content_type="application/octet-stream",
                headers={
                    "Content-Disposition": content_disposition_header(True, name),
                    "Cache-Control": "private, no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )


urlpatterns = [
    path("host-external-ranks/", ExternalRanks.as_view()),
    path("host-external-ranks/options/", ExternalRankOptions.as_view()),
    path("host-external-ranks/preview/", ExternalRankUpload.as_view()),
    path("host-external-ranks/confirm/", ExternalRankUpload.as_view(confirm=True)),
    path("host-external-ranks/<int:pk>/", ExternalRanks.as_view()),
    path("host-external-ranks/<int:pk>/file/", ExternalRankDownload.as_view()),
]
