"""正式实播台账。按项目部门限定列表、关联输入和每一笔确认或更正。"""

from .business_identity import BusinessIdentityMixin, business_context
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.urls import path
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, validate_query
from apps.rbac.api.base import ResourceAPIView

from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from .live_declaration import ATTRIBUTION, INTERVAL, PARTICIPANT, SESSION
from .models import LiveParticipant, LiveSession, PerformanceAttribution, ProjectMember, SessionMetric, Shift
from .services.metrics import confirm_performance_attribution, confirm_session_metric
from .services.operations import (confirm_live_participant, confirm_live_session, record_live_participant,
                                  record_live_session, revise_live_participant, revise_live_session)
from .services.workbench_live import register_attribution, register_interval
from .services.live_fact_versions import with_current_live_participants, with_current_live_sessions
from .business_identity import identities
from .services import workbench_cumulative
from .workbench_params import day, instant, request_key, room_link


class LivePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "recent")

    def paginate_queryset(self, queryset, request, view=None):
        if "recent" in request.query_params:
            if request.query_params["recent"] != "1":
                raise ValidationError("最近登记排序参数无效。")
            queryset = queryset.order_by("-pk")
        return super().paginate_queryset(queryset, request, view)


class LiveLedger(BusinessIdentityMixin, BusinessListView):
    """同一业务视图提供创建、确认和版本更正。所有确认均以服务端记录为准。"""

    pagination_class = LivePagination

    def present(self, row):
        values = {key: getattr(row, key) for key in ("id", "status_code", "revision_no", "supersedes_id", "correction_reason")}
        values.update(self.values(row))
        data = self.policy.project(self.resource_code, "view", row, values)
        # 跨排班或归属变更的更正只在上一版本仍可见时提供其编号。
        if type(data.get("supersedes_id")) is int:
            visible = self.policy.scope(self.resource_code, "view").filter(self.queryset())
            if not visible.filter(pk=data["supersedes_id"]).exists():
                data.pop("supersedes_id")
        # 动作可见性不能泄露被裁剪的记录状态。
        if data.get("status_code") in ("DRAFT", "CONFIRMED"):
            data.update(command_projection(
                self.policy, self.resource_code, row, self.commands,
                available=lambda cmd: (cmd == "confirm" and row.status_code == "DRAFT") or
                (cmd == "revise" and row.status_code == "CONFIRMED" and self.can_revise(row) and not self.newer(row)),
            ))
        return data

    def values(self, row):
        return {key: getattr(row, key) for key in self.writable_fields}

    def newer(self, row):
        return self.queryset().filter(supersedes_id=row.pk).exclude(status_code="VOID").exists()

    def can_revise(self, row):
        return True


class Sessions(LiveLedger):
    resource_code = "pm.live_session"
    writable_fields, required_fields = SESSION, SESSION[:-1]
    commands = {"confirm": ((), ()), "revise": (("business_date", "actual_start_at", "actual_end_at", "correction_reason"), ())}
    confirm = staticmethod(confirm_live_session)

    def queryset(self):
        return LiveSession.objects.select_related("project_room__project","project_version")

    def present(self, row):
        data = super().present(row)
        if data.get("status_code") == "CONFIRMED" and self.policy.read_fields(
                self.resource_code, "view", row).get("funnel_source") == "PLAIN":
            data["can_view_funnel"] = True
        return data

    def create(self, context, data):
        room = room_link(context, data["project_room_id"])
        check_target(context, self.resource_code, room.project.department_id, data)
        shift = None
        if data.get("planned_shift_id") is not None:
            shift = related(context, "pm.shift", Shift.objects.filter(project_room=room), pk=positive_id(data["planned_shift_id"]))
        return record_live_session(
            project_room_id=room.pk, planned_shift_id=shift.pk if shift else None, business_date=day(data["business_date"]),
            actual_start_at=instant(data["actual_start_at"]), actual_end_at=instant(data["actual_end_at"]),
            session_key=request_key(self.request, self.resource_code), actor_id=context.current_user().pk,
        )

    def revise(self, context, row, data):
        return revise_live_session(row.pk, actual_start_at=instant(data["actual_start_at"]),
                                   actual_end_at=instant(data["actual_end_at"]), business_date=day(data["business_date"]),
                                   correction_reason=data["correction_reason"], actor_id=context.current_user().pk)


class Participants(LiveLedger):
    resource_code = "pm.participant"
    writable_fields, required_fields = PARTICIPANT, PARTICIPANT[:-1]
    commands = {"confirm": ((), ()), "revise": (("member_id", "joined_at", "left_at", "correction_reason"), ("performance_share",))}
    confirm = staticmethod(confirm_live_participant)

    def queryset(self):
        return LiveParticipant.objects.select_related("session__project_room__project","session__project_version")

    def values(self, row):
        return {**super().values(row), "employee_id": row.employee_id, "role_code": row.role_code}

    def membership(self, context, session, data):
        return related(context, "pm.member", ProjectMember.objects.filter(project_room_id=session.project_room_id),
                       pk=positive_id(data["member_id"]))

    def create(self, context, data):
        session = related(context, "pm.live_session", Sessions().queryset(), pk=positive_id(data["session_id"]))
        check_target(context, self.resource_code, session.project_room.project.department_id, data)
        member = self.membership(context, session, data)
        return record_live_participant(
            session_id=session.pk, member_id=member.pk, employee_id=member.employee_id, role_code=member.role_code,
            joined_at=instant(data["joined_at"]), left_at=instant(data["left_at"]),
            performance_share=data.get("performance_share"), actor_id=context.current_user().pk,
        )

    def revise(self, context, row, data):
        member = self.membership(context, row.session, data)
        return revise_live_participant(row.pk, member_id=member.pk, joined_at=instant(data["joined_at"]),
                                       left_at=instant(data["left_at"]), performance_share=data.get("performance_share", row.performance_share),
                                       correction_reason=data["correction_reason"], actor_id=context.current_user().pk)


class Intervals(LiveLedger):
    resource_code = "pm.live_interval"
    writable_fields = INTERVAL
    required_fields = ("session_id", "interval_start_at", "interval_end_at", "source_reference")
    commands = {"confirm": ((), ()), "revise": (("source_reference", "correction_reason"), ("gmv", "ad_spend"))}
    confirm = staticmethod(confirm_session_metric)

    def queryset(self):
        return SessionMetric.objects.select_related("session__project_room__project", "session__project_version",
                                                   "baseline_capture", "end_capture")

    def can_revise(self, row):
        return workbench_cumulative.source(row) or (row.end_capture.source_system_code == "MBOSS_WORKBENCH"
                and not row.baseline_capture_id and row.gsv is None and row.roi is None)

    def present(self, row):
        result = super().present(row)
        if workbench_cumulative.source(row) and "source_reference" in result and result["source_reference"] != "***":
            result["reading_mode"] = "CUMULATIVE"
        return result

    def values(self, row):
        return {**{key: getattr(row, key) for key in INTERVAL if key != "source_reference"},
                "source_reference": row.end_capture.source_reference}

    def create(self, context, data):
        session = related(context, "pm.live_session", Sessions().queryset(), pk=positive_id(data["session_id"]))
        check_target(context, self.resource_code, session.project_room.project.department_id, data)
        return register_interval(session, instant(data["interval_start_at"]), instant(data["interval_end_at"]),
                                 data, request_key(self.request, self.resource_code), context.current_user().pk)

    def revise(self, context, row, data):
        if workbench_cumulative.source(row):
            return workbench_cumulative.register_cumulative(row.session, row.interval_start_at, row.interval_end_at,
                data, request_key(self.request, self.resource_code), context.current_user().pk, prior=row)
        # 更正表单可能只获准编辑一项金额，未提交字段继续采用原区间值。
        for field in ("gmv", "ad_spend"):
            data.setdefault(field, getattr(row, field))
        if not self.can_revise(row):
            raise ValidationError("该区间采用累计或其他来源，须沿原来源更正。")
        return register_interval(
            row.session,
            row.interval_start_at,
            row.interval_end_at,
            data,
            request_key(self.request, self.resource_code),
            context.current_user().pk,
            prior=row,
        )


class CumulativeIntervals(BusinessListView):
    """累计读数使用区间的创建和金额字段授权。来源依据内描述同一平台序列和起点。"""

    resource_code = "pm.live_interval"
    action_map = {"post": "create"}
    writable_fields = INTERVAL
    required_fields = Intervals.required_fields

    def create(self, context, data):
        session = related(context, "pm.live_session", Sessions().queryset(), pk=positive_id(data["session_id"]))
        department = (
            session.project_version.department_id
            if session.project_version_id
            else session.project_room.project.department_id
        )
        check_target(context, self.resource_code, department, data)
        return workbench_cumulative.register_cumulative(
            session,
            instant(data["interval_start_at"]),
            instant(data["interval_end_at"]),
            data,
            request_key(self.request, self.resource_code),
            context.current_user().pk,
        )


class Attributions(LiveLedger):
    resource_code = "pm.attribution"
    writable_fields = ATTRIBUTION
    required_fields = ("participant_id", "session_metric_id", "source_reference")
    commands = {"confirm": ((), ()), "revise": (("session_metric_id", "source_reference", "correction_reason"),
                                              ("personal_gmv", "personal_gsv", "personal_ad_spend"))}
    confirm = staticmethod(confirm_performance_attribution)

    def queryset(self):
        return PerformanceAttribution.objects.select_related("live_participant__session__project_room__project",
                "live_participant__session__project_version", "session_metric")

    def values(self, row):
        return {"participant_id": row.live_participant_id, "session_metric_id": row.session_metric_id,
                "personal_gmv": row.attributed_gmv, "personal_gsv": row.attributed_gsv, "personal_ad_spend": row.attributed_ad_spend,
                "source_reference": row.calculation_snapshot.get("note")}

    def metric(self, context, participant, data):
        return related(context, "pm.live_interval", Intervals().queryset().filter(session_id=participant.session_id),
                       pk=positive_id(data["session_metric_id"]))

    def can_revise(self, row):
        return row.attribution_method_code == "MANUAL"

    def create(self, context, data):
        participant = related(context, "pm.participant", Participants().queryset(), pk=positive_id(data["participant_id"]))
        check_target(context, self.resource_code, participant.session.project_room.project.department_id, data)
        return register_attribution(participant, self.metric(context, participant, data), data,
                                    request_key(self.request, self.resource_code), context.current_user().pk)

    def revise(self, context, row, data):
        metric = self.metric(context, row.live_participant, data)
        if metric.metric_key != row.metric_key:
            raise ValidationError("更正应使用同一经营区间的当前版本。")
        if not self.can_revise(row):
            raise ValidationError("该归因须沿原计算方法更正。")
        keep_gsv_source = "personal_gsv" not in data
        data.setdefault("personal_gmv", row.attributed_gmv)
        data.setdefault("personal_gsv", row.attributed_gsv)
        data.setdefault("personal_ad_spend", row.attributed_ad_spend)
        return register_attribution(row.live_participant, metric, data, request_key(self.request, self.resource_code),
                                    context.current_user().pk, prior=row, keep_gsv_source=keep_gsv_source)


class CandidatePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "day", "session", "original")


class AttributionCandidates(ResourceAPIView):
    action_map = {"get": "view"}
    ledger_class = None

    def get(self, request):
        pager = CandidatePagination()
        validate_query(request, pager.allowed_query_params)
        ledger = self.ledger_class()
        query = self.policy.scope(self.resource_code, "view").filter(ledger.queryset())
        if self.ledger_class is Sessions:
            self.policy.require_query_fields(self.resource_code, "view", ("business_date", "status_code"))
            query = with_current_live_sessions(query.filter(business_date=day(request.query_params.get("day"))))
        else:
            self.policy.require_query_fields(self.resource_code, "view", ("session_id", "status_code"))
            raw = request.query_params.get("session", "")
            if not raw.isdecimal() or len(raw)>18:
                raise ValidationError("请选择实播场次。")
            session = related(self.policy, "pm.live_session", with_current_live_sessions(LiveSession.objects.all()), pk=int(raw))
            query = query.filter(session_id=session.pk)
            if self.ledger_class is Participants:
                query = with_current_live_participants(query)
            else:
                newer = SessionMetric.objects.filter(metric_key=OuterRef("metric_key"), status_code="CONFIRMED",
                                                      revision_no__gt=OuterRef("revision_no"))
                query = query.filter(status_code="CONFIRMED").filter(~Exists(newer))
                if "original" in request.query_params:
                    raw = request.query_params["original"]
                    if not raw.isdecimal() or len(raw)>18:
                        raise ValidationError("请选择归因原单。")
                    original = related(self.policy, "pm.attribution", Attributions().queryset(), pk=int(raw))
                    self.policy.require_query_fields("pm.attribution", "view", ("session_metric_id",))
                    query = query.filter(metric_key=original.metric_key)
        rows = pager.paginate_queryset(query.order_by("pk"), request)
        # 候选仅投影定位原单所需字段，包括父记录范围和每个关联对象自己的字段权限。
        keys = {Sessions: ("business_date","project_room_id","actual_start_at","actual_end_at"),
                Participants: ("employee_id","session_id","member_id","role_code","joined_at","left_at"),
                Intervals: ("session_id","interval_start_at","interval_end_at")}[self.ledger_class]
        data = [self.policy.project(self.resource_code, "view", row,
                    {k:getattr(row,k) for k in ("id","status_code",*keys)}) for row in rows]
        identities(self.policy, self.resource_code, data)
        return pager.get_paginated_response(data)


class LiveDetail(ResourceAPIView):
    """详情重新检查当前会话、记录和字段，以与列表相同的范围读取原单。"""
    action_map = {"get":"view"}
    ledger_class = None

    @business_context
    def get(self, request, pk):
        validate_query(request)
        ledger=self.ledger_class()
        ledger.policy=self.policy
        row = related(self.policy, self.resource_code, ledger.queryset(), pk=pk)
        data = ledger.present(row)
        data.pop("actions", None)
        data.pop("action_fields", None)
        if self.ledger_class is Intervals and workbench_cumulative.source(row):
            fields = self.policy.read_fields(self.resource_code, "view", row)
            amounts = workbench_cumulative.evidence(row, fields)
            if amounts is not None:
                data["cumulative"] = amounts
        return Response(data)


class LiveCommand(RowCommand):
    ledger_class = None

    def get_queryset(self):
        return self.ledger_class().queryset()

    def apply(self, context, row, data):
        ledger = self.ledger_class()
        ledger.request = self.request
        if self.action == "confirm":
            ledger.confirm(row.pk, actor_id=context.current_user().pk)
        else:
            if row.status_code != "CONFIRMED":
                raise ValidationError("请选择已确认的来源版本。")
            ledger.revise(context, row, data)


urlpatterns = [path("live-intervals/cumulative/", CumulativeIntervals.as_view())]
for slug, view in (("live-sessions", Sessions), ("participants", Participants), ("live-intervals", Intervals),
                   ("attributions", Attributions)):
    urlpatterns.append(path(f"{slug}/", view.as_view()))
    if view in (Sessions, Participants, Intervals):
        urlpatterns.append(path(f"{slug}/attribution-options/", AttributionCandidates.as_view(
            ledger_class=view, resource_code=view.resource_code)))
    urlpatterns.append(path(f"{slug}/<int:pk>/", LiveDetail.as_view(ledger_class=view,resource_code=view.resource_code)))
    for action in view.commands:
        urlpatterns.append(path(f"{slug}/<int:pk>/{action}/", LiveCommand.as_view(
            ledger_class=view, resource_code=view.resource_code, action_map={"post": action}, specs=view.commands,
        )))
