"""经营费用原单查询和办理。每次提交在控制面事务内复核版本、字段和原单归属。"""
from django.core.exceptions import ValidationError
from django.urls import path
from rest_framework.response import Response
from kit import money
from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _required_text
from apps.pm.workbench_params import report_month
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .manual_expense_declaration import CREATE, FACTS, ORIGIN, RESOURCE, REVISE, TARGETS
from .models import FinancialAction
from .services import manual_expenses as service, manual_payment_matches as payments, rent_rooms
from .workbench import _data


COMMANDS = {"confirm":((), ()), "revise":(REVISE, TARGETS), "void_draft":(("correction_reason",), ())}


class ExpensePage(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month", "voucher_no")


def reviewable(policy, row):
    fields = policy.read_fields(RESOURCE, "view", row)
    target = {"PROJECT":("project_id",), "DEPARTMENT":("department_id",)}.get(row.bearer_code, ())
    required = (*CREATE, *target, "status_code", "revision_no")
    return (all(fields[key] == "PLAIN" for key in required) and (not row.project_detail or fields.get("project_detail") == "PLAIN")
            and (not row.reimbursement_payment_id or (fields[payments.FIELD] == "PLAIN"
                 and payments.visible(policy, row, row.reimbursement_payment)))
            and (row.bearer_code!='ROOMS' or (fields.get('rent_rooms')=='PLAIN' and rent_rooms.readable(policy,row.rent_rooms))))


def version(row):
    return f"{row.pk}:{row.revision_no}:{service.state(row)}"


def bearer_choices(policy, action, writable):
    """公司承担和待核归属没有部门，单独核验全范围的动作和必填字段。"""
    choices = []
    for bearer, key, source in (("PROJECT","project_id","pm.project"),("DEPARTMENT","department_id","hr.department")):
        if key in writable:
            try:
                policy.require_action(source,"view")
            except PolicyDenied:
                continue
            choices.append(bearer)
    target = Ownership()
    try:
        policy.require_object(RESOURCE,action,target)
        policy.require_write_fields(RESOURCE,action,target,CREATE if action == "create" else REVISE)
    except PolicyDenied:
        return choices
    if 'rent_rooms' in writable and 'project_detail' in writable:
        try:
            policy.require_write_fields(RESOURCE,action,target,('rent_rooms','project_detail'))
            choices.append('ROOMS')
        except PolicyDenied:
            pass
    return [*choices,"COMPANY","UNASSIGNED"]


def present(policy, row, *, detail=False):
    values = {key:getattr(row,key) for key in (*CREATE,*TARGETS,"revision_no","supersedes_id","correction_reason") if key!='rent_rooms'}
    values.update(id=row.pk, status_code=service.state(row), amount=money.fmt(row.amount),
                  department_name=row.department_name, project_name=row.project_name)
    show_rooms = False
    if detail and row.bearer_code=='ROOMS':
        fields = policy.read_fields(RESOURCE,'view',row)
        show_rooms = all(fields.get(key)=='PLAIN' for key in ('rent_rooms','amount','bearer_code')) and rent_rooms.readable(policy,row.rent_rooms)
        if show_rooms:
            values['rent_rooms'] = True
    result = policy.project(RESOURCE, "view", row, values)
    if detail:
        states = policy.read_fields(RESOURCE,"view",row)
        if all(states[k] == "PLAIN" for k in ("operating_mapping","entity_name","expense_subject","period_month")):
            from .expense_mappings import source_labels
            describe = source_labels(policy)
            if describe:
                result["operating_mapping"] = describe(row.entity_name,row.period_month,"manual:"+row.expense_subject)
    may_review = reviewable(policy,row)
    if row.reimbursement_payment_id and may_review:
        result[payments.FIELD] = row.reimbursement_payment_id
        result["payment_reference_label"] = payments.label(row.reimbursement_payment,row)
    if show_rooms:
        result['rent_rooms'] = [{key:value for key,value in room.items() if key in ('number','use','project_id','project_name','amount')}
                                for room in row.rent_rooms]
    if may_review and not row.newer:
        result.update(command_projection(policy, RESOURCE, row, COMMANDS,
            available=lambda action: action == "revise" or (action == "confirm" and service.state(row) == "DRAFT")
            or (action == "void_draft" and service.can_void(row))))
        if "revise" in result["actions"]:
            result["revise_bearers"] = bearer_choices(policy,"revise",result["action_fields"]["revise"])
            if not result["revise_bearers"]:
                result["actions"].remove("revise")
                del result["action_fields"]["revise"], result["revise_bearers"]
        if payments.can_choose(policy,row):
            result["actions"].append("match_payment")
            result["action_fields"]["match_payment"] = [payments.FIELD, "correction_reason"]
        if result["actions"]:
            result["action_version"] = version(row)
    return result


class ManualExpenses(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get":"view", "post":"create"}
    matching = False

    def present(self, row):
        return present(self.policy, row, detail=True)

    @projected_list
    def get(self, request, pk=None):
        rows = self.policy.scope(RESOURCE,"view").filter(service.rows())
        if self.matching:
            validate_query(request)
            row = self.policy.scope(RESOURCE,"revise").get(rows,pk)
            if row.newer or not reviewable(self.policy,row) or not payments.can_choose(self.policy,row):
                raise PolicyDenied()
            response = Response({"options":payments.options(self.policy,row), "action_version":version(row)})
            record_read(actor=request.user,resource=RESOURCE,action="payment_options",target=row.pk)
            response["Cache-Control"] = "private, no-store"
            return response
        if pk is not None:
            validate_query(request)
            row = rows.filter(pk=pk).first()
            if row is None:
                raise PolicyDenied()
            return Response(present(self.policy,row,detail=True))
        if "period_month" in request.query_params:
            self.policy.require_query_fields(RESOURCE,"view",("period_month",))
            rows = rows.filter(period_month=report_month(request))
        if "voucher_no" in request.query_params:
            self.policy.require_query_fields(RESOURCE,"view",("voucher_no",))
            voucher = _required_text(request.query_params["voucher_no"], "voucher_no", 128)
            rows = rows.filter(voucher_no=voucher)
        pager = ExpensePage()
        page = pager.paginate_queryset(rows.order_by("-pk"),request)
        response = pager.get_paginated_response([present(self.policy,row) for row in page])
        caps = self.policy.create_capabilities(RESOURCE, (*CREATE,*TARGETS))
        caps["expense_bearers"] = bearer_choices(self.policy,"create",caps["create_fields"]) if caps["can_create"] else []
        caps["can_create"] = caps["can_create"] and bool(caps["expense_bearers"])
        response.data["capabilities"] = caps
        filters = []
        for key in ("period_month", "voucher_no"):
            try:
                self.policy.require_query_fields(RESOURCE,"view",(key,))
            except PolicyDenied:
                continue
            filters.append(key)
        response.data["filter_fields"] = filters
        return response

    def post(self, request, pk=None):
        validate_query(request)
        action = "match_payment" if self.matching else self.action
        if self.matching:
            required, optional = (payments.FIELD, "correction_reason"), ()
        else:
            required, optional = (CREATE,TARGETS) if action == "create" else COMMANDS[action]
        if action == "create" and isinstance(request.data, dict) and "bearer_code" not in request.data:
            required = tuple(key for key in required if key != "bearer_code")
        data = _data(request, (*required,"request_key", *(("action_version",) if pk else ())), optional)
        if action == "create" and "bearer_code" not in data:
            data["bearer_code"] = "PROJECT" if data.get("project_id") is not None else "COMPANY"
        key = _required_text(data.pop("request_key"), "request_key", 64)
        expected = data.pop("action_version",None)
        fingerprint = _digest([RESOURCE,action,request.user.pk,pk,expected,data])
        with control_transaction():
            policy = for_user(request.user)
            row = None
            if pk is not None:
                row = policy.scope(RESOURCE,"view").get(service.rows().select_for_update(),pk)
                policy.require_object(RESOURCE,self.action,row)
                if not reviewable(policy,row):
                    raise PolicyDenied("field")
                if data:
                    policy.require_write_fields(RESOURCE,self.action,row,data.keys())
            if self.matching:
                if not payments.can_choose(policy,row):
                    raise PolicyDenied()
                identifier = data[payments.FIELD]
                payment = None if identifier is None else payments.selection(policy,row,positive_id(identifier))
                facts = {field:getattr(row,field) for field in (*FACTS,*TARGETS,"project_name","department_name")}
                facts[payments.FIELD] = payment.pk if payment else None
                facts["matched_allocation_id"] = payment.allocation_id if payment and payment.assignment == "SHARED" else None
            elif action not in ("confirm", "void_draft"):
                if data.get('bearer_code')=='ROOMS':
                    policy.require_write_fields(RESOURCE,action,Ownership(),('rent_rooms','project_detail'))
                facts = service.values(policy, data, prior=row)
                if action == "create":
                    check_target(policy, RESOURCE, facts["department_id"], data)
                else:
                    target = Ownership(department_id=facts["department_id"])
                    policy.require_object(RESOURCE,action,target)
                    policy.require_write_fields(RESOURCE,action,target,data.keys())
                    # 由项目或部门改为其他去向，同样涉及旧归属字段的写权。
                    prior_target = {"PROJECT":"project_id","DEPARTMENT":"department_id","ROOMS":"rent_rooms"}.get(row.bearer_code)
                    if prior_target and prior_target not in data:
                        policy.require_write_fields(RESOURCE,action,row,(prior_target,))
            saved = FinancialAction.objects.filter(request_key=key).first()
            if saved:
                if saved.fingerprint != fingerprint:
                    raise ValidationError("同一请求编号的内容已变化。")
                return Response(status=204)
            if row and (row.newer or expected != version(row)):
                raise ValidationError("原单版本已变化，请刷新后核对。")
            if self.matching and facts[payments.FIELD] == row.reimbursement_payment_id:
                raise ValidationError("请选择需要关联的另一笔实付，或解除已有的关联。")
            if self.matching and payment and payments.attached_elsewhere(row,payment):
                raise ValidationError("这笔实付已有对应原单，请核对当前付款凭据。")
            old_state = service.state(row) if row else ""
            if action == "void_draft":
                service.void_draft(row, data["correction_reason"])
                result = row
            elif action == "confirm":
                if row.confirmed_at:
                    raise ValidationError("此版已确认。")
                if row.bearer_code=='ROOMS' and rent_rooms.prepare(policy,row.period_month,row.amount,rent_rooms.inputs(row.rent_rooms))!=row.rent_rooms:
                    raise ValidationError('采用的房号或项目月档案已变化，请先更正原单再确认。')
                service.confirm(row,request.user)
                result = row
            else:
                origin = {k:getattr(row,k) for k in ORIGIN} if row else service.origin(data)
                result = service.register(origin,facts,request.user,row,data.get("correction_reason",""))
            FinancialAction.objects.create(resource=RESOURCE, object_id=result.pk, action=action, request_key=key,
                fingerprint=fingerprint, from_state=old_state, to_state=service.state(row) if result is row else "DRAFT",
                reason=data["correction_reason"].strip() if action == "void_draft" else "",
                created_by=request.user, updated_by=request.user)
            record_change(actor=request.user,resource=RESOURCE+".action."+action,action="policy.write",target=result)
        return Response(status=204)


urlpatterns = [
    path("manual-expenses/",ManualExpenses.as_view()),
    path("manual-expenses/<int:pk>/",ManualExpenses.as_view(action_map={"get":"view"})),
    path("manual-expenses/<int:pk>/match_payment/", ManualExpenses.as_view(matching=True, action_map={"get":"revise","post":"revise"})),
    *(path("manual-expenses/<int:pk>/"+action+"/",ManualExpenses.as_view(action_map={"post":action})) for action in COMMANDS),
]
