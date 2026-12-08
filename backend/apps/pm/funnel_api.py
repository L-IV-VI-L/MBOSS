"""从当前可读的实播场次登记、确认及追溯高阶指标原表。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .live_declaration import DEFINITION_LABELS
from .capture_preview_api import CapturePreview, IntervalPreview
from .models import LiveSession
from .services.funnel_sources import (SOURCE_FORMAT, definition_data, funnel_definitions, funnel_sources,
                                     record_funnel_definition, record_funnel_source, source_fields)
from .services.live_fact_versions import with_current_live_sessions
from .services.metrics import confirm_metric_capture
from .services.funnel_templates import TEMPLATES, summarize, templates
from .services.metrics import with_current_metric_capture
from .services.operations import _project_lock, _required_text
from .workbench_params import instant, report_month


SESSION = "pm.live_session"
CATALOG = "pm.funnel_definition"
COMMANDS = {"register_funnel": (("funnel_source",), ()), "confirm_funnel": ((), ())}
REQUIRED = {"source_record_key", "source_version_key", "source_reference", "captured_at", "fields"}
HEADERS = {"Cache-Control": "private, no-store"}


def session_row(context, pk, *, writing=False):
    """原表随确认场次历史授权，新增和采用另须核对当前实播版本。"""
    session = related(context, SESSION, LiveSession.objects.select_related("project_version", "project_room__project"), pk=pk)
    fields = context.read_fields(SESSION, "view", session)
    if fields["funnel_source"] != "PLAIN" or fields["status_code"] != "PLAIN" or session.status_code != "CONFIRMED":
        raise PolicyDenied("field")
    if writing:
        _project_lock(session.project_room.project_id)
        if not with_current_live_sessions(LiveSession.objects.filter(pk=pk)).exists():
            raise ValidationError("请选择当前确认的实播版本。")
    return session


def sources_for(session):
    return funnel_sources(session.project_room.project_id).filter(session_id=session.pk, scope_code="SESSION",
                                                                parser_version=SOURCE_FORMAT)


def source_row(session, pk):
    row = sources_for(session).filter(pk=pk).first()
    if row is None:
        raise PolicyDenied()
    return row


def catalog_visible(context):
    try:
        states = context.read_fields(CATALOG, "view", Ownership())
        return all(states[key] == "PLAIN" for key in DEFINITION_LABELS)
    except PolicyDenied:
        return False


def source_data(row, actions, *, detail=False):
    """清单仅含核对概况；原文、采集时刻、标准值和凭据按原单读取。"""
    editable = not row.has_newer and row.is_fact_current and row.status_code != "VOID"
    raw = row.raw_payload["fields"]
    data = {"id": row.pk, "session_id": row.session_id, "scope_code": row.scope_code,
            "source_record_key": row.source_record_key, "source_version_key": row.source_version_key,
            "revision_no": row.revision_no, "status_code": row.status_code, "is_current": row.is_current,
            "field_count": len(raw), "has_unmapped": any(f.get("metric_definition_id") is None for f in raw),
            "can_confirm": editable and "confirm_funnel" in actions and row.status_code == "DRAFT",
            "can_correct": editable and "register_funnel" in actions}
    if detail:
        data.update(fields=source_fields(row), captured_at=timezone.localtime(row.captured_at).isoformat(),
                    funnel_template=row.raw_payload.get("funnel_template"),
                    source_reference=row.source_reference, supersedes_id=row.supersedes_id,
                    correction_reason=row.correction_reason)
    return data


def commands(context, session):
    return command_projection(context, SESSION, session, COMMANDS)["actions"]


class Sources(ResourceAPIView):
    """列表和来源版本共用经授权的场次，拒绝正文覆盖场次、部门或项目。"""
    resource_code = SESSION
    action_map = {"get": "view", "post": "register_funnel"}

    def get(self, request, pk, source_id=None):
        with report_snapshot():
            session = session_row(self.policy, pk)
            actions = commands(self.policy, session)
            if source_id is not None:
                validate_query(request)
                result = source_data(source_row(session, source_id), actions, detail=True)
            else:
                pager = APIPagination()
                rows = pager.paginate_queryset(sources_for(session).prefetch_related(None).order_by("-id"), request, self)
                result = pager.get_paginated_response([source_data(row, actions) for row in rows]).data
                result["can_register"] = ("register_funnel" in actions and
                    with_current_live_sessions(LiveSession.objects.filter(pk=pk)).exists())
            record_read(actor=self.policy.current_user(), resource=SESSION, action="view", target=session.pk)
            return Response(result, headers=HEADERS)

    def post(self, request, pk):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or not REQUIRED <= data.keys() or data.keys() - REQUIRED - {"supersedes_id", "correction_reason","funnel_template"}:
            raise ValidationError("来源字段不完整或无效。")
        with transaction.atomic(), control_transaction():
            context = for_user(request.user)
            session = session_row(context, pk, writing=True)
            context.require_write_fields(SESSION, self.action, session, ("funnel_source",))
            prior = source_row(session, positive_id(data["supersedes_id"])) if "supersedes_id" in data else None
            fields = data["fields"]
            if not catalog_visible(context):
                # 无目录查看权时只可沿用同一前版已经采用的定义。
                inherited = set(prior.values.values_list("metric_definition_id", flat=True)) if prior else set()
                if isinstance(fields, list) and any(isinstance(f, dict) and f.get("metric_definition_id") is not None
                    and (type(f["metric_definition_id"]) is not int or f["metric_definition_id"] not in inherited) for f in fields):
                    raise PolicyDenied("field")
            line_key = prior.source_line_key if prior else f"SESSION-{pk}"
            if not prior:
                # 早期来源以 ROOT 为行键，仍由原来源链办理更正。
                key = _required_text(data["source_record_key"], "source_record_key", 128)
                existing = sources_for(session).filter(source_record_key=key).order_by("pk").first()
                if existing:
                    line_key = existing.source_line_key
            arguments = {**data, "captured_at": instant(data["captured_at"])}
            row = record_funnel_source(project_id=session.project_room.project_id, session_id=pk, scope_code="SESSION",
                                       actor_id=context.current_user().pk, source_line_key=line_key, **arguments)
            record_change(actor=context.current_user(), resource=SESSION+".action."+self.action, action="policy.write", target=row)
            return Response(source_data(source_row(session, row.pk), commands(context, session), detail=True), status=201, headers=HEADERS)


class SourceDetail(Sources):
    action_map = {"get": "view"}


class ConfirmSource(ResourceAPIView):
    resource_code = SESSION
    action_map = {"post": "confirm_funnel"}

    def post(self, request, pk, source_id):
        validate_query(request)
        if request.data != {}:
            raise ValidationError("无需填写其他字段。")
        with transaction.atomic(), control_transaction():
            context = for_user(request.user)
            session = session_row(context, pk, writing=True)
            context.require_object(SESSION, self.action, session)
            row = source_row(session, source_id)
            if row.has_newer:
                raise ValidationError("请选择最新来源。")
            confirm_metric_capture(row.pk, actor_id=context.current_user().pk)
            record_change(actor=context.current_user(), resource=SESSION+".action."+self.action, action="policy.write", target=row)
            return Response(source_data(source_row(session, row.pk), commands(context, session), detail=True), headers=HEADERS)


class Definitions(ResourceAPIView):
    """全局口径库的维护独立授权，切换场次不会扩大维护范围。"""
    resource_code = SESSION
    action_map = {"get": "view", "post": "view"}

    def get(self, request, pk):
        with report_snapshot():
            session = session_row(self.policy, pk)
            visible = catalog_visible(self.policy)
            pager = APIPagination()
            definitions = funnel_definitions(include_templates=True)
            rows = pager.paginate_queryset(definitions if visible else definitions.none(), request, self)
            result = pager.get_paginated_response([definition_data(row) for row in rows]).data
            result["funnel_templates"] = templates() if visible else []
            result["business_month"] = session.business_date.strftime("%Y-%m") if (session.business_date and
                self.policy.read_fields(SESSION,"view",session).get("business_date")=="PLAIN") else None
            result["can_define"] = visible and bool(command_projection(self.policy, CATALOG, Ownership(),
                {"create": (tuple(DEFINITION_LABELS), ())})["actions"])
            return Response(result, headers=HEADERS)

    def post(self, request, pk):
        validate_query(request)
        if not isinstance(request.data, dict) or request.data.keys() != DEFINITION_LABELS.keys():
            raise ValidationError("请核对定义字段。")
        with transaction.atomic(), control_transaction():
            context = for_user(request.user)
            session_row(context, pk)
            if not catalog_visible(context):
                raise PolicyDenied("field")
            check_target(context, CATALOG, None, request.data)
            row = record_funnel_definition(**request.data, actor_id=context.current_user().pk)
            record_change(actor=context.current_user(), resource=CATALOG+".action.create", action="policy.write", target=row)
            return Response(definition_data(row), status=201, headers=HEADERS)


class FunnelReport(ResourceAPIView):
    """锚定所选实播所在项目，按每场实际归属授权，核对同一模板和自然月。"""
    resource_code = SESSION
    action_map = {"get":"view"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request,("month","template"))
        anchor = session_row(self.policy,pk)
        project = anchor.project_room.project
        for resource,row,field in (("pm.project_room",anchor.project_room,"project_id"),("pm.project",project,"id")):
            if self.policy.read_fields(resource,"view",row).get(field)!="PLAIN":
                raise PolicyDenied("field")
        required = ("project_room_id", "business_date", "status_code", "funnel_source", "id")
        self.policy.require_query_fields(SESSION,"view",required)
        month = report_month(request,"month")
        template = request.query_params.get("template")
        if template not in TEMPLATES:
            raise ValidationError("请选择一种 UV 漏斗口径。")
        query = with_current_live_sessions(LiveSession.objects.select_related("project_version","project_room__project").filter(
            project_room__project=project,business_date__year=month.year,business_date__month=month.month))
        sessions = []
        for session in self.policy.scope(SESSION,"view").filter(query).order_by("business_date","pk").iterator():
            fields = self.policy.read_fields(SESSION, "view", session)
            if all(fields.get(key) == "PLAIN" for key in required):
                sessions.append(session)
        sources = with_current_metric_capture(funnel_sources(project.pk).filter(session_id__in=[s.pk for s in sessions],
            scope_code="SESSION",parser_version=SOURCE_FORMAT,raw_payload__funnel_template=template))
        record_read(actor=request.user,resource=SESSION,action="view",target=anchor.pk)
        return Response(summarize(template,sessions,sources),headers=HEADERS)


base = "live-sessions/<int:pk>/"
urlpatterns = [
    path(base+"funnel-report/", FunnelReport.as_view()),
    path(base+"funnel-screenshot/", CapturePreview.as_view()),
    path(base+"interval-screenshot/", IntervalPreview.as_view()),
    path(base+"funnel-sources/", Sources.as_view()),
    path(base+"funnel-sources/<int:source_id>/", SourceDetail.as_view()),
    path(base+"funnel-sources/<int:source_id>/confirm/", ConfirmSource.as_view()),
    path(base+"funnel-definitions/", Definitions.as_view()),
]
