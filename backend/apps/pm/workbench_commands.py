"""工作台项目行命令。路由只绑定服务器声明的资源与动作。"""
from .business_identity import business_context
from functools import cache
from django.core.exceptions import ValidationError
from django.db.models import OuterRef, Q, Subquery
from django.urls import path
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.api.protocol import error_payload
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, positive_id, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.models import GrantField
from apps.rbac.services.policy import PolicyDenied
from .models import Client, ConfirmationStatus, LiveRoom, MetricCapture, MonthlyMetric, MonthResult, Project, ProjectMember, Shift, ShiftChange
from .services.metrics import revise_metric_capture
from .services.operations import _project_lock, _required_text
from .services.project_lifecycle import _active, end_project, replace_project_roster, revise_project, revise_project_terms
from .services.scheduling import review_shift_change, revise_shift, within_shift_change_window
from .shift_candidates import PERSON_FIELDS, ShiftConflictResponse, available_assignments, employee_option, shift_crew_detail
from . import shift_replacement
from .shift_review import review_preview
from .services.workbench_changes import catalog_change, member_change, room_change
from .close_source_detail import adopted_project_sources, evidence_lines, management_summary
from .services.workbench_months import adopted_operating_days, confirm_new_month, month_sources, statement_reference
from .income_plan_api import PLAN_FIELDS, readable_command
from .services.income_plan import set_collection_day, set_invoice_rate, set_settlement_terms
from .workbench_specs import specs


def annotated(query, kind):
    if kind == "shift":
        pending = ShiftChange.objects.filter(shift_id=OuterRef("pk"), review_status_code=ShiftChange.Review.PENDING)
        return query.annotate(pending_change_id=Subquery(pending.order_by("-revision_no").values("pk")[:1]))
    if kind == "reading":
        revisions = MetricCapture.objects.filter(capture_key=OuterRef("capture_key")).order_by("-revision_no")
        confirmed = revisions.filter(status_code=ConfirmationStatus.CONFIRMED)
        return query.annotate(latest_pk=Subquery(revisions.values("pk")[:1]),
                              latest_status=Subquery(revisions.values("status_code")[:1]),
                              confirmed_pk=Subquery(confirmed.values("pk")[:1]))
    return query


def available(row, kind, action):
    if kind in ("client", "room") and action in ("enable", "disable"):
        active = row.status_code == Client.Status.ACTIVE if kind == "client" else row.is_active
        return active == (action == "disable")
    if kind == "month_result" and action == "recalculate" and row.calculation_snapshot.get("inputs", {}).get("reviewed_source_digest"):
        return False
    if kind == "project":
        return row.status_code == Project.Status.ONGOING
    if kind in ("member", "project_room"):
        return row.status_code == ConfirmationStatus.CONFIRMED and row.project.status_code == Project.Status.ONGOING
    if kind == "shift":
        if action == shift_replacement.ACTION:
            return shift_replacement.can_request(row)
        if action in ("edit", "cancel", "approve") and not within_shift_change_window(row.business_date):
            return False
        if action in ("approve", "reject"):
            return row.pending_change_id is not None
        return row.pending_change_id is None and row.status_code != Shift.Status.CANCELLED
    if kind == "reading":
        if action == "revise":
            return row.pk == row.confirmed_pk and (row.pk == row.latest_pk or row.latest_status == ConfirmationStatus.VOID)
        return row.pk == row.latest_pk and row.status_code == ConfirmationStatus.DRAFT
    return True


def visible_predicate(context, resource, row, kind, states):
    """行按钮只使用查看权限允许读取的判定依据；写接口独立核验操作授权。"""
    plain = {key for key, state in states.items() if state == GrantField.ReadState.PLAIN}
    if kind in ("member", "project_room"):
        if "status_code" not in plain:
            return lambda action: False
        try:
            project_states = context.read_fields("pm.project", "view", row.project)
        except PolicyDenied:
            return lambda action: False
        if project_states["status_code"] != GrantField.ReadState.PLAIN:
            return lambda action: False

    @cache
    def may_review_change():
        change=row.changes.get(pk=row.pending_change_id)
        return (not change.after_snapshot.get("person_replacement")
                or shift_replacement.independent_review(context,change,review_preview(context,row,change)))

    def permitted(action):
        if kind == "shift" and action == shift_replacement.ACTION:
            try:
                return available(row,kind,action) and bool(shift_replacement.fields_for(context,row))
            except PolicyDenied:
                return False
        if kind in ("client", "room") and action in ("enable", "disable"):
            if ("status_code" if kind == "client" else "is_active") not in plain:
                return False
        if kind == "project" and "status_code" not in plain:
            return False
        if kind == "shift":
            if "pending_change_id" not in plain:
                return False
            if action in ("edit", "cancel", "approve") and "business_date" not in plain:
                return False
            if action in ("edit", "cancel") and "status_code" not in plain:
                return False
            if action in ("approve", "reject"):
                return available(row, kind, action) and may_review_change()
        if kind == "reading" and not {"status_code", "revision_no"}.issubset(plain):
            return False
        return available(row, kind, action)

    return permitted


class PMList(BusinessListView):
    def present(self, row):
        result = super().present(row)
        kind = self.resource_code.split(".")[1]
        fields = specs(kind)
        if kind == "project":
            fields = {key: value for key, value in fields.items() if key not in PLAN_FIELDS}
        if kind == "reading":
            fields["confirm"] = ((), ())
        states = self.policy.read_fields(self.resource_code, "view", row)
        actions = command_projection(self.policy, self.resource_code, row, fields,
                                     available=visible_predicate(self.policy, self.resource_code, row, kind, states))
        if kind in ("month_metric", "month_result", "shift") and "id" in result:
            extra = (*PERSON_FIELDS, "pending_change_id", "change_reason") if kind == "shift" else ("source_summary","source_version","revision_no","review_summary")
            if kind == "month_metric":
                extra = (*extra, "source_record_key", "source_line_key")
            if kind == "month_result":
                extra = (*extra,"source_document")
            if any(states[field] == GrantField.ReadState.PLAIN for field in extra):
                actions["actions"].insert(0, "detail")
        return {**result, **actions} if actions["actions"] or kind == "reading" else result


def number(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    return positive_id(value)


def change_project(row, action, data, context, actor):
    from .urls import day, employee, instant
    reason = _required_text(data["change_reason"], "change_reason", 4000)
    common = dict(project_id=row.pk, actor_id=actor)
    if action == "edit":
        return revise_project(**common, change_reason=reason, expected_revision_no=number(data["expected_revision_no"]),
                              effective_at=instant(data["effective_at"]), name=data["name"])
    if action == "end":
        return end_project(**common, change_reason=reason, expected_revision_no=number(data["expected_revision_no"]),
                           ends_on=day(data["ends_on"]))
    when = day(data["effective_on"])
    if action in PLAN_FIELDS:
        if not readable_command(context.read_fields("pm.project", "view", row), action):
            raise PolicyDenied("field")
        if action == "settlement_terms":
            return set_settlement_terms(row.pk, when, data["settlement_rate"], data["base_service_fee"], data["plan_version"], reason, actor)
        if action == "invoice_terms":
            return set_invoice_rate(row.pk, when, data["invoice_tax_rate"], data["plan_version"], reason, actor)
        return set_collection_day(row.pk, when, day(data["expected_collection_on"]), data["plan_version"], reason, actor)
    if action == "roster":
        hosts = data["host_ids"]
        if not isinstance(hosts, list) or not 1 <= len(hosts) <= 5:
            raise ValidationError("请选择一至五名主播。")
        return replace_project_roster(**common, effective_on=when, leader_id=employee(context, data["leader_id"]),
                                      host_ids=[employee(context, pk) for pk in hosts], change_reason=reason)
    current = _active(row.terms_versions, when).first()
    return revise_project_terms(**common, effective_on=when, terms_reference=reason,
                                cooperation_mode_code=current.cooperation_mode_code if current else "UNRESOLVED",
                                invoice_tax_rate=current.invoice_tax_rate if current else None,
                                settlement_rate=current.settlement_rate if current else None, commission_kind_code="RATE",
                                commission_rate=data["commission_rate"], base_service_fee=data["base_service_fee"])


def change_shift(row, action, data, actor, context):
    from .urls import instant
    if action in ("approve", "reject"):
        identifier = number(data["pending_change_id"])
        if identifier != row.pending_change_id:
            raise ValidationError("待审版本已经变化。")
        change = row.changes.get(pk=identifier)
        if change.after_snapshot.get("person_replacement") and not shift_replacement.independent_review(context,change,review_preview(context,row,change)):
            raise PolicyDenied("field")
        sync = action == "approve" and change.after_snapshot.get("person_replacement", {}).get("publish_after_review")
        old_people = dict(row.participants.values_list("pk", "employee_id")) if sync else {}
        reviewed = review_shift_change(change_id=identifier, approve=action == "approve",
                                       review_note=_required_text(data["review_note"], "review_note", 4000), actor_id=actor)
        if sync:
            shift_replacement.sync_approved(reviewed, old_people)
        return reviewed
    times = {key:instant(data[key]) for key in ("planned_start_at","planned_end_at") if key in data}
    return revise_shift(shift_id=row.pk, base_revision_no=number(data["base_revision_no"]), cancel=action == "cancel",
                        reason=_required_text(data["change_reason"], "change_reason", 4000), actor_id=actor, **times)


def change_reading(row, action, data, key, actor):
    if action == "void":
        _project_lock(row.project_id)
        if MetricCapture.objects.filter(capture_key=row.capture_key, revision_no__gt=row.revision_no).exists():
            raise ValidationError("已有后继版本。")
        row.status_code = ConfirmationStatus.VOID
        row.void_reason = _required_text(data["change_reason"], "change_reason", 4000)
        row.updated_by_id = actor
        row.save(update_fields=["status_code", "void_reason", "updated_by", "updated_at"])
        return
    money = ("gmv", "ad_spend", "gsv")
    if not set(data).intersection(money):
        raise ValidationError("请填写需更正的读数。")
    values = {field:data.get(field,getattr(row,field)) for field in money}
    if not any(value is not None for value in values.values()):
        raise ValidationError("请至少保留一项经营读数。")
    return revise_metric_capture(capture_id=row.pk, project_id=row.project_id, captured_at=row.captured_at,
                                 reading_kind_code=row.reading_kind_code, correction_reason=data["correction_reason"],
                                 source_version_key=key, actor_id=actor, series_key=row.series_key,
                                 coverage_start_at=row.coverage_start_at, coverage_end_at=row.coverage_end_at,
                                 continue_after_void=True, **values)


class PMCommand(RowCommand):
    list_view = None

    def get_queryset(self):
        if self.resource_code == "pm.member":
            # 项目经理的更换从项目详情发起，与直播间成员使用同一套写入授权。
            return ProjectMember.objects.select_related("project").filter(Q(project_room__isnull=False) | Q(role_code="PROJECT_MANAGER"))
        return self.list_view().queryset()

    def allowed(self, context, row, action):
        return available(row, self.resource_code.split(".")[1], action)

    def apply(self, context, row, data):
        from .urls import day, employee, request_key
        kind = self.resource_code.split(".")[1]
        actor = context.current_user().pk
        if kind in ("client", "room"):
            return catalog_change(row,self.action,data,actor)
        if kind == "project":
            return change_project(row,self.action,data,context,actor)
        if kind in ("project_room", "member"):
            when = day(data["effective_on"])
            reason = _required_text(data["change_reason"], "change_reason", 4000)
            if kind == "project_room":
                replacement = related(context,"pm.room",LiveRoom.objects.filter(is_active=True),
                                      pk=positive_id(data["replacement_room_id"])).pk if self.action == "replace" else None
                return room_change(row,when,reason,replacement,actor)
            if row.role_code == "PROJECT_MANAGER" and row.project_room_id is None:
                context.require_object("pm.project", "view", row.project)
            replacement = employee(context,data["employee_id"]) if self.action == "replace" else None
            return member_change(row,when,reason,replacement,data.get("role_code"),actor)
        if kind == "shift":
            return change_shift(row,self.action,data,actor,context)
        key = request_key(self.request, f"{self.resource_code}.{self.action}.{row.pk}")
        if kind == "reading":
            return change_reading(row,self.action,data,key,actor)
        gsv_source = number(data["gsv_source_id"]) if data.get("gsv_source_id") is not None else None
        if gsv_source is not None:
            related(context, "pm.month_metric", MonthlyMetric.objects.filter(project_id=row.project_id,
                    period_month=row.period_month,status_code=ConfirmationStatus.CONFIRMED), pk=gsv_source)
        return confirm_new_month(row,_required_text(data["change_reason"],"change_reason",4000),gsv_source,key,actor)


class ShiftReviewCommand(PMCommand):
    """签审前锁定用户点选的申请编号；提交沿用行操作自身的锁内核对。"""
    @report_snapshot()
    def get(self, request, pk):
        validate_query(request, ("pending_change_id",))
        raw = request.query_params.get("pending_change_id", "")
        if len(raw) > 19:
            raise ValidationError("待审申请编号无效。")
        identifier = number(raw)
        row = related(self.policy, self.resource_code, self.get_queryset(), pk=pk)
        self.policy.require_write_fields(self.resource_code, self.action, row, self.specs[self.action][0])
        if self.policy.read_fields(self.resource_code, "view", row)["pending_change_id"] != "PLAIN":
            raise PolicyDenied("field")
        if identifier != row.pending_change_id:
            return Response(error_payload(409), status=409, headers={"Cache-Control":"private, no-store"})
        change = row.changes.get(pk=identifier)
        preview=review_preview(self.policy,row,change)
        if not shift_replacement.independent_review(self.policy,change,preview):
            raise PolicyDenied("field")
        return Response(preview, headers={"Cache-Control":"private, no-store"})


class ShiftReplacementCommand(ShiftConflictResponse, PMCommand):
    lock_row_first = False

    def apply(self,context,row,data):
        return shift_replacement.submit_replacement(context,row,data,context.current_user().pk)

    @report_snapshot()
    def get(self,request,pk):
        pager=APIPagination()
        pager.allowed_query_params=(*pager.allowed_query_params,"field","previous_employee_id")
        validate_query(request,pager.allowed_query_params)
        row=related(self.policy,"pm.shift",self.get_queryset(),pk=pk)
        self.policy.require_object("pm.shift",self.action,row)
        crew=shift_replacement.original_crew(self.policy,row)
        field=request.query_params.get("field")
        raw=request.query_params.get("previous_employee_id")
        if field is None and raw is None:
            return Response({"base_revision_no":row.current_revision_no,"crew":crew},headers={"Cache-Control":"private, no-store"})
        if field not in PERSON_FIELDS or not raw or len(raw)>19 or not raw.isascii() or not raw.isdecimal():
            raise ValidationError("请选择原排班人员及岗位。")
        old_id=positive_id(int(raw))
        if not any(p["field"]==field and p["employee_id"]==old_id for p in crew):
            raise PolicyDenied()
        role=PERSON_FIELDS[field]
        assigned=set(row.participants.filter(role_code=role).values_list("employee_id",flat=True))
        candidates=available_assignments(self.policy,row.project_room,row.planned_start_at,row.planned_end_at,
                                         role=role,exclude_shift_id=row.pk)
        page=pager.paginate_queryset(sorted(set(candidates)-assigned),request)
        options=[employee_option(self.policy,candidates[pk]) for pk in page]
        result=pager.get_paginated_response(options)
        result["Cache-Control"]="private, no-store"
        return result


class PMDetail(ResourceAPIView):
    action_map = {"get":"view"}
    list_view = None

    @business_context
    def get(self, request, pk):
        validate_query(request)
        view = self.list_view()
        view.policy = self.policy
        query = view.queryset()
        frozen = {}
        if self.resource_code in ("pm.month_result", "pm.month_metric"):
            # 列表只显示最新确认版。由历史记录打开原版时，按该版项目归属重新检查行和字段。
            model = MonthResult if self.resource_code == "pm.month_result" else MonthlyMetric
            query = model.objects.filter(status_code=ConfirmationStatus.CONFIRMED).select_related("project_version")
        row = related(self.policy, self.resource_code, query, pk=pk)
        if isinstance(row, MonthResult):
            from .declaration import RESULT_MONEY
            frozen = self.policy.project(self.resource_code, "view", row, {key:getattr(row,key) for key in RESULT_MONEY})
            frozen = {k:v for k,v in frozen.items() if k in RESULT_MONEY}
        view.prepare_page([row])
        result = BusinessListView.present(view,row)
        if isinstance(row, Shift):
            crew = shift_crew_detail(self.policy, row)
            if crew:
                result["sections"] = [{"title": "计划参与人员", "rows": crew}]
            pending = row.changes.filter(pk=row.pending_change_id).first() if result.get("pending_change_id") else None
            if pending:
                preview = review_preview(self.policy, row, pending, include_crew=False)
                projected = {key:preview[key] for key in ("base_revision_no", "change_reason") if key in preview}
                projected.update(preview["after"])
                if projected:
                    result.setdefault("sections", []).append({"title":"待审变更内容", "rows":[projected]})
        else:
            states = self.policy.read_fields(self.resource_code,"view",row)
            if any(states[key] == GrantField.ReadState.PLAIN for key in ("source_summary","source_version","review_summary")):
                result.update(self.policy.project(self.resource_code,"view",row,month_sources(row)))
            sections = []
            if frozen and getattr(row,"requires_source_review",False) and result.get("requires_source_review") is True:
                sections.append({"title":"本版确认时的项目金额（元）", "rows":[frozen]})
            if ("source_summary" in result or "source_version" in result or states.get("source_document") == GrantField.ReadState.PLAIN):
                if isinstance(row, MonthResult):
                    lines = list(evidence_lines(row))
                    if states["management_cost"] == "PLAIN" and states["source_summary"] == "PLAIN":
                        totals = management_summary(lines)
                        if totals:
                            sections.append({"title": "本版管理费用按科目汇总（元）", "rows": totals})
                    labor_rows = []
                    evidence = adopted_project_sources(self.policy, row, lines, labor_rows)
                    if labor_rows:
                        result["workspace_labor"] = labor_rows
                else:
                    evidence = [self.policy.project(self.resource_code,"view",row,values) for values in adopted_operating_days(row)]
                    basis = row.input_manifest.get("gsv_basis")
                    if isinstance(basis, dict) and type(basis.get("id")) is int:
                        # 实播汇总可引用另一部门的历史版。只有两版均可见的字段才能带出。
                        sources = MonthlyMetric.objects.filter(pk=basis["id"], project_id=row.project_id, period_month=row.period_month,
                            source_system_code=MonthlyMetric.BRAND_STATEMENT, status_code=ConfirmationStatus.CONFIRMED)
                        brand = self.policy.scope(self.resource_code,"view").filter(sources).first()
                        if brand:
                            values = self.policy.project(self.resource_code, "view", brand, {
                                "source_summary": statement_reference(brand), "source_version": brand.source_version_key})
                            permitted = {k:v for k,v in values.items() if k in ("source_summary","source_version") and states[k]=="PLAIN"}
                            if permitted:
                                evidence.insert(0, permitted)
                if evidence:
                    sections.append({"title":"本版采用的来源记录", "rows":evidence})
            if "revision_no" in result:
                versions = type(row).objects.filter(project_id=row.project_id, period_month=row.period_month,
                                                    status_code=ConfirmationStatus.CONFIRMED)
                history = self.policy.scope(self.resource_code,"view").filter(versions).order_by("-revision_no")
                rows = []
                for version in history:
                    fields = self.policy.project(self.resource_code, "view", version, {
                        "id":version.pk, "revision_no":version.revision_no,
                        "source_version":getattr(version,"source_version_key",getattr(version,"calculation_version","")),
                    })
                    if "revision_no" in fields:
                        rows.append(fields)
                sections.append({"title":"历次确认版本", "rows":rows})
            if sections:
                result["sections"] = sections
        return Response(result)


def command_routes(routes):
    result = []
    for slug, view in routes:
        kind = view.resource_code.split(".")[1]
        if kind in ("month_metric","month_result","shift"):
            result.append(path(f"{slug}/<int:pk>/", PMDetail.as_view(resource_code=view.resource_code,list_view=view)))
        commands = specs(kind)
        for action in commands:
            review = kind == "shift" and action in ("approve", "reject")
            command = ShiftReviewCommand if review else PMCommand
            if kind=="shift" and action==shift_replacement.ACTION:
                command=ShiftReplacementCommand
            result.append(path(f"{slug}/<int:pk>/{action}/", command.as_view(
                resource_code=view.resource_code,action_map={"get":action,"post":action} if command!=PMCommand else {"post":action},
                list_view=view,specs=commands)))
    return result
