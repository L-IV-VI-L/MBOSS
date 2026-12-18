"""财务正式入口。授权、字段裁剪和来源范围检查先于业务服务。"""

from apps.pm.business_identity import BusinessIdentityMixin
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from rest_framework.response import Response
from apps.finance.declaration import AR_CREATE, CASH_CREATE, EXPENSE_CREATE, LINE_KEYS
from apps.finance.commands import APPROVAL, RULES
from apps.finance.models import FinancialAction, Receivable, Reimbursement, ReimbursementLine
from apps.finance.services import maintenance, payments
from apps.finance.services import receivables as ar
from apps.finance.services.reimbursements import applicant_belongs_on, record_reimbursement
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.org.models import Department
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import Project
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback, with_current_settlement_feedback
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _required_text
from apps.rbac.api.base import AuthorizationAPIView, ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user


def _data(request, required, optional=()):
    return _fields(request.data, required, optional)


def _fields(values, required, optional=()):
    if not isinstance(values, dict) or set(required) - values.keys() or values.keys() - set((*required, *optional)):
        raise ValidationError("请核对表单字段。")
    return dict(values)


def _date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValidationError("日期格式无效。") from None


def _positive_key(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValidationError("关联记录编号无效。")
    return value


def _project(value):
    record = Project.objects.select_for_update().filter(pk=_positive_key(value)).first()
    if record is None:
        raise PolicyDenied()
    return record


class FinanceRows(ResourceAPIView):
    """列表先限定数据范围再分页，每条记录按其实际部门决定字段和动作。"""
    action_map = {"get": "view", "post": "create"}
    commands = ()

    def queryset(self):
        return self.model.objects.all()

    def scoped(self):
        return self.policy.scope(self.resource_code, "view").filter(self.queryset())

    def present(self, row):
        values = {key: getattr(row, key) for key in self.read_keys if hasattr(row, key)}
        if self.model is Receivable:
            aging = ar.receivable_payload(row, self.as_of)
            values.update({key: aging[key] for key in ("amount", "balance", "age_days", "overdue_days", "aging_bucket")})
        result = self.policy.project(self.resource_code, "view", row, values)
        result["actions"], result["action_fields"] = [], {}
        state = result.get("status_code")
        if not isinstance(result.get("id"), int) or state in (None, "***"):
            return result
        result["action_version"] = maintenance.version(row)
        for action in self.commands:
            rule = RULES.get(self.resource_code, {}).get(action)
            states = rule.states if rule else (("DRAFT",) if action == "confirm" else ("CONFIRMED",))
            if state not in states or not maintenance.allowed_state(
                self.resource_code, action, row, self.request.user
            ):
                continue
            try:
                self.policy.require_object(self.resource_code, action, row)
                if rule:
                    if action == "send_back":
                        self.policy.require_object(self.resource_code, APPROVAL[state][0], row)
                    keys = (*rule.fields, *rule.optional)
                    if keys:
                        if action == "edit" and self.model is Reimbursement:
                            keys += tuple("line_" + k for k in LINE_KEYS)
                        writable = self.policy.object_write_fields(self.resource_code, action, row, keys)
                        if set(rule.fields) - set(writable) or (action == "edit" and self.model is Reimbursement and set(keys) - set(writable)):
                            continue
                        result["action_fields"][action] = writable
                elif action in ("allocate", "reverse"):
                    required = ("receipt_id" if action == "allocate" else "allocation_id", "effective_on", "amount")
                    keys = required if action == "allocate" else (*required, "refund_id")
                    writable = self.policy.object_write_fields(self.resource_code, action, row, keys)
                    if set(required) - set(writable):
                        continue
                    result["action_fields"][action] = writable
            except PolicyDenied:
                continue
            result["actions"].append(action)
        return result

    def get(self, request, pk=None):
        rows = self.scoped()
        filters = ()
        if self.model is Receivable:
            filters = ("as_of",)
            self.as_of = _date(request.query_params["as_of"]) if "as_of" in request.query_params else timezone.localdate()
            rows = ar._dated(rows, self.as_of)
        if pk is not None:
            validate_query(request, filters)
            row = rows.filter(pk=pk).first()
            if row is None:
                raise PolicyDenied()
            return Response(self.detail(row))
        if self.model is Reimbursement and "pending_approval" in request.query_params:
            if request.query_params["pending_approval"] != "1":
                raise ValidationError("报销审批筛选参数无效。")
            rows = _pending_approvals(self.policy, rows)
            filters = ("pending_approval",)
        if self.model is SettlementFeedback and "current" in request.query_params:
            if request.query_params["current"] != "1":
                raise ValidationError("到账凭据筛选参数无效。")
            # 核销候选只取当前确认版，台账仍可查旧确认版及待确认的更正草稿。
            self.policy.require_query_fields(self.resource_code, "view", ("status_code", "financial_record_key"))
            rows = with_current_settlement_feedback(rows)
            filters = ("current",)
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params, *filters)
        page = pager.paginate_queryset(rows.order_by("-pk"), request)
        response = pager.get_paginated_response([self.present(row) for row in page])
        response.data["capabilities"] = self.policy.create_capabilities(self.resource_code, self.create_keys)
        return response

    def detail(self, row):
        return self.present(row)

    def authorize_create(self, dept_id, fields):
        owner = self.policy.require_create(self.resource_code, {"department_id": dept_id})
        self.policy.require_write_fields(self.resource_code, "create", owner, fields)

    def post(self, request, pk=None):
        if pk is not None:
            raise PolicyDenied()
        validate_query(request)
        with control_transaction():
            self.policy.require_action(self.resource_code, "create")
            row = self.create_record(request)
            record_change(actor=request.user, action="policy.write", target=row, resource=self.resource_code + ".action.create")
        return Response(status=204)


def check_settlement_link(policy, project_id, identifier):
    """仅接受该项目当前确认且经办人可核对单号的结算版本。"""
    valid = with_current_settlement_feedback(SettlementFeedback.objects.filter(project_id=project_id, feedback_kind_code="SETTLEMENT"))
    source = policy.scope("finance.income", "view").get(valid, _positive_key(identifier))
    states = policy.read_fields("finance.income", "view", source)
    if any(states[key] != "PLAIN" for key in ("settlement_no", "status_code")):
        raise PolicyDenied("field")


class Receivables(BusinessIdentityMixin, FinanceRows):
    model = Receivable
    resource_code = "finance.receivable"
    create_keys = (*AR_CREATE, "settlement_feedback_id")
    read_keys = ("id", *create_keys, "status_code")
    commands = ("confirm", "allocate", "reverse", *RULES[resource_code])

    def create_record(self, request):
        fields = _data(request, (*AR_CREATE, "request_key"), ("settlement_feedback_id",))
        project = _project(fields["project_id"])
        self.authorize_create(project.department_id, fields.keys() - {"request_key"})
        if "settlement_feedback_id" in fields:
            check_settlement_link(self.policy, project.pk, fields["settlement_feedback_id"])
        for name in ("recognized_on", "due_on"):
            fields[name] = _date(fields[name])
        return ar.record_receivable(**fields, actor_id=request.user.pk)

    def detail(self, row):
        result = self.present(row)
        states = self.policy.read_fields(self.resource_code, "view", row)
        if states["movements"] == "PLAIN":
            movements = []
            for entry in row.movements.filter(effective_on__lte=self.as_of).order_by("effective_on", "pk"):
                fields = {"id": entry.pk, "kind": entry.kind, "allocation_id": entry.original_id, "amount": entry.amount,
                          "effective_on": entry.effective_on, "receipt_id": entry.receipt_id, "refund_id": entry.refund_id}
                movements.append(self.policy.project(self.resource_code, "view", row, fields))
            result["movements"] = movements
        if states["corrections"]=="PLAIN" and states["corrected_amount"]=="PLAIN":
            result["corrections"] = []
            for item in row.corrections.filter(effective_on__lte=self.as_of).select_related("event").order_by("effective_on","pk"):
                result["corrections"].append(self.policy.project(self.resource_code,"view",row,
                    {"corrected_amount":item.corrected_amount,"effective_on":item.effective_on,
                     "correction_reason":item.event.reason}))
        return result


class Receipts(BusinessIdentityMixin, FinanceRows):
    model = SettlementFeedback
    resource_code = "finance.receipt"
    create_keys = CASH_CREATE
    read_keys = ("id", *CASH_CREATE, "status_code", "revision_no","correction_reason")
    commands = ("confirm", *RULES[resource_code])

    def queryset(self):
        # 回款分析可钻取确认的退款凭据；原到账列表和核销候选沿用收款口径。
        if self.kwargs.get("pk") is not None:
            return SettlementFeedback.objects.filter(
                Q(feedback_kind_code=SettlementFeedback.Kind.COLLECTION)
                | Q(feedback_kind_code=SettlementFeedback.Kind.REFUND, status_code="CONFIRMED")
            )
        return SettlementFeedback.objects.filter(feedback_kind_code=SettlementFeedback.Kind.COLLECTION)

    def detail(self, row):
        if row.feedback_kind_code != SettlementFeedback.Kind.REFUND:
            result = super().detail(row)
            if row.source_system_code == "BANK_CLAIM" and result.get("financial_record_key") == row.financial_record_key:
                from .bank_models import BankClaim
                part = BankClaim.objects.select_related("entry").filter(receipt=row).first()
                if part:
                    try:
                        source = self.policy.project("finance.bank_entry", "view", part.entry,
                            {"id":part.entry_id, "bank_reference":part.entry.bank_reference})
                        if source.get("bank_reference") == part.entry.bank_reference:
                            result["bank_origin"] = source
                    except PolicyDenied:
                        pass
            return result
        # 退款原单只读。收款原单与报表均须有权，转部门后继续核验原始确认部门的字段。
        result_rights = self.policy.read_fields("finance.reconciliation", "view", row.project)
        if result_rights.get("month_cash") != "PLAIN":
            raise PolicyDenied("field")
        owner = Ownership(department_id=row.confirmed_department_id or row.project.department_id)
        former = self.policy.read_fields(self.resource_code, "view", owner)
        values = {key: getattr(row, key) for key in self.read_keys if former.get(key) == "PLAIN" and hasattr(row, key)}
        return {**self.policy.project(self.resource_code, "view", row, values), "actions": [], "action_fields": {}}

    def create_record(self, request):
        fields = _data(request, (*CASH_CREATE, "request_key"))
        project = _project(fields["project_id"])
        self.authorize_create(project.department_id, CASH_CREATE)
        key = fields.pop("request_key")
        if not isinstance(key, str) or not 0 < len(key.strip()) <= 64:
            raise ValidationError("无效请求标识。")
        try:
            amount = Decimal(str(fields["collection_amount"]))
            if not amount.is_finite() or amount <= 0:
                raise ValueError()
            when = datetime.fromisoformat(fields["occurred_at"])
            if "T" not in fields["occurred_at"]:
                raise ValueError()
        except (ValueError, TypeError, InvalidOperation):
            raise ValidationError("到账日期或金额无效。") from None
        fields["occurred_at"] = timezone.make_aware(when) if timezone.is_naive(when) else when
        for name in ("business_period_month", "settlement_period_month"):
            fields[name] = _date(fields[name])
        return record_settlement_feedback(**fields, feedback_key="cash-" + key, source_record_key=fields["financial_record_key"],
                                          source_version_key="1", source_system_code="FINANCE", feedback_kind_code="COLLECTION",
                                          actor_id=request.user.pk)


class Reimbursements(BusinessIdentityMixin, FinanceRows):
    model = Reimbursement
    resource_code = "finance.reimbursement"
    create_keys = (*EXPENSE_CREATE, *("line_" + k for k in LINE_KEYS))
    read_keys = ("id", *(k for k in EXPENSE_CREATE if k != "lines"), "total_amount", "status_code","approval_round",
                 "applicant_name_snapshot", "department_name_snapshot")
    commands = tuple(RULES[resource_code])

    def queryset(self):
        return self.model.objects.exclude(status_code="DISCARDED")

    def present(self, row):
        result = super().present(row)
        if "edit" in result["actions"]:
            # 表单将按全部原行重算合计；列表及回填沿用保存时对原单和各项目的完整授权检查。
            projects = row.lines.exclude(project_id=None).values_list("project_id", flat=True).distinct()
            if not _full_expense_access(self.policy, row, projects, action="edit"):
                result["actions"].remove("edit")
                result["action_fields"].pop("edit", None)
        return result

    def create_record(self, request):
        required = tuple(k for k in EXPENSE_CREATE if k != "over_budget_reason")
        fields = _data(request, (*required, "request_key"), ("over_budget_reason",))
        dept = _positive_key(fields["department_id"])
        if not Department.objects.filter(pk=dept, is_active=True).exists():
            raise PolicyDenied()
        self.authorize_create(dept, set(fields) - {"request_key"})
        on = fields["reimbursement_date"] = _date(fields["reimbursement_date"])
        applicant = _positive_key(fields["applicant_id"])
        lines = fields["lines"]
        if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
            raise ValidationError("需填写报销明细。")
        for item in lines:
            if not isinstance(item, dict) or set(item) - set(LINE_KEYS):
                raise ValidationError("费用行有无效字段。")
            self.authorize_create(dept, ["line_" + k for k in item])
            if item.get("project_id") is not None:
                self.authorize_create(_project(item["project_id"]).department_id, ["lines", *("line_" + k for k in item)])
        if not applicant_belongs_on(applicant, dept, on):
            raise PolicyDenied()
        return record_reimbursement(**fields, actor_id=request.user.pk)

    def detail(self, row):
        result = self.present(row)
        states = self.policy.read_fields(self.resource_code, "view", row)
        if states["lines"] == "PLAIN":
            result["lines"] = []
            for line in row.lines.select_related("project").order_by("line_no"):
                values = {"line_" + k: getattr(line, k) for k in LINE_KEYS}
                line_number_visible = states["approved_line_no"] == "PLAIN"
                if line.project_id is not None and line.project.department_id != row.department_id:
                    # 跨部门明细同时受单据与项目两处归属限制，以免经报销行读取范围外项目。
                    owner = Ownership(department_id=line.project.department_id)
                    try:
                        project_states = self.policy.read_fields(self.resource_code, "view", owner)
                    except PolicyDenied:
                        continue
                    if project_states["lines"] != "PLAIN":
                        continue
                    line_number_visible = line_number_visible and project_states["approved_line_no"] == "PLAIN"
                    values = {k: v for k, v in values.items() if project_states[k] == "PLAIN"}
                visible = self.policy.project(self.resource_code, "view", row, values)
                result["lines"].append({k.removeprefix("line_"): v for k, v in visible.items()})
                if line_number_visible:
                    result["lines"][-1]["approved_line_no"] = line.line_no
        if states["payment_history"] == "PLAIN":
            from .expense_mappings import source_labels
            mapping_label = source_labels(self.policy) if states["operating_mapping"] == "PLAIN" else None
            result["payment_history"] = []
            for payment in payments.payment_rows(row).select_related("approval","expense_input","allocation").order_by("pk"):
                projects = payments.target_projects(payment)
                if not _full_expense_access(self.policy, row, projects):
                    continue
                # 跨项目付款和分摊详情须同时取得所有参与范围的同一组字段。
                project_states = [self.policy.read_fields(self.resource_code, "view", Ownership(department_id=dept))
                                  for dept in Project.objects.filter(pk__in=projects).values_list("department_id", flat=True).distinct()]
                if any(fields["payment_history"] != "PLAIN" for fields in project_states):
                    continue
                scopes = [states, *project_states]
                part = payments.describe(payment)
                aliases = {"unallocated_amount":"paid_amount","shares":"share_amount","category_code":"line_category_code",
                           "subcategory_code":"line_subcategory_code","allocation_id":"expense_allocation_id"}
                result["payment_history"].append({key:value for key, value in part.items()
                    if all(fields[aliases.get(key,key)] == "PLAIN" and (key != "shares" or fields["project_id"] == "PLAIN")
                           for fields in scopes)})
                mapping_fields = ("operating_mapping","company_name","paid_on","line_category_code","line_subcategory_code")
                if mapping_label and all(fields[k]=="PLAIN" for fields in scopes for k in mapping_fields):
                    snapshot = payment.approval.snapshot
                    entity = snapshot.get("company_name") if isinstance(snapshot,dict) else None
                    if isinstance(entity,str) and entity:
                        result["payment_history"][-1]["operating_mapping"] = mapping_label(entity,payment.paid_on.replace(day=1),
                            ":".join(("reimbursement",payment.category_code,payment.subcategory_code)))
        if states["approval_history"]=="PLAIN" and states["status_code"]=="PLAIN":
            result["approval_history"] = []
            for event in FinancialAction.objects.filter(resource=self.resource_code,object_id=row.pk).order_by("pk"):
                item = {"action":RULES[self.resource_code][event.action].label,"from_state":event.from_state,
                        "to_state":event.to_state,"created_at":event.created_at,"actor_id":event.created_by_id}
                if states["approval_round"]=="PLAIN":
                    item["approval_round"] = event.round_no
                if states["correction_reason"]=="PLAIN":
                    item["correction_reason"] = event.reason
                source_lines = event.snapshot.get("lines",[])
                projects = {part["project_id"] for part in source_lines if part.get("project_id")}
                if _full_expense_access(self.policy,row,projects):
                    # 单据内部名称快照也受权限边界约束，只输出财务声明允许的头行字段。
                    snap = {key:event.snapshot[key] for key in (*EXPENSE_CREATE,"total_amount","status_code")
                            if key in event.snapshot and key!="lines"}
                    snap["lines"] = [{key: v for key, v in line.items() if key in LINE_KEYS} for line in source_lines]
                    item["snapshot"] = snap
                result["approval_history"].append(item)
        return result


# 审批提交、待办列表和计数使用同一组明文字段。项目归属只检查明细所需的字段。
_EXPENSE_LINE_FIELDS = ("lines", *("line_" + key for key in LINE_KEYS))
_EXPENSE_HEAD_FIELDS = (*EXPENSE_CREATE, "total_amount", "status_code", *_EXPENSE_LINE_FIELDS[1:])


def _pending_approvals(policy, rows):
    """单据所属部门和全部明细的项目部门都须满足当前步骤授权，过滤完成后方可计数或分页。"""
    code = Reimbursements.resource_code
    heads = policy.departments_with_access(code, "view", plain_fields=_EXPENSE_HEAD_FIELDS)
    lines = policy.departments_with_access(code, "view", plain_fields=_EXPENSE_LINE_FIELDS)
    project_lines = ReimbursementLine.objects.filter(reimbursement_id=OuterRef("pk"), project_id__isnull=False)
    eligible = Q(pk__in=[])
    for state, (action, _, _) in APPROVAL.items():
        departments = policy.departments_with_access(code, action)
        outside = project_lines.exclude(project__department_id__in=departments)
        eligible |= Q(status_code=state, department_id__in=departments) & ~Exists(outside)
    return rows.filter(eligible, department_id__in=heads).filter(~Exists(project_lines.exclude(project__department_id__in=lines)))


class PendingApprovalCount(AuthorizationAPIView):
    """导航仅读当前身份可处理的数量；菜单与实际动作独立，已登录的只读账号可返回零。"""

    def get(self, request):
        validate_query(request)
        policy = for_user(request.user)
        try:
            count = _pending_approvals(policy, Reimbursement.objects.all()).count()
        except PolicyDenied as exc:
            if exc.reason != "module":
                raise
            count = 0
        return Response({"count": count})


def _full_expense_access(policy, row, projects, *, action=None):
    """覆盖原行、替换行及其项目，防止部分可见字段被预填空值覆盖。"""
    owners = [row]
    owners.extend(
        Ownership(department_id=dept)
        for dept in Project.objects.filter(pk__in=projects).values_list("department_id", flat=True).distinct()
    )
    try:
        for owner in owners:
            states = policy.read_fields("finance.reimbursement", "view", owner)
            fields = _EXPENSE_HEAD_FIELDS if owner is row else _EXPENSE_LINE_FIELDS
            if any(states[key] != "PLAIN" for key in fields):
                return False
            if action:
                policy.require_object("finance.reimbursement", action, owner)
                if action == "edit":
                    policy.require_write_fields("finance.reimbursement", action, owner, _EXPENSE_LINE_FIELDS)
    except PolicyDenied:
        return False
    return True


class ReimbursementPayableLines(ResourceAPIView):
    """付款选行沿用原单及其项目的办理权限，余额另检查付款历史明读范围。"""

    resource_code = "finance.reimbursement"
    action_map = {"get": "pay_line"}

    def get(self, request, pk):
        validate_query(request)
        with control_transaction():
            row = self.policy.scope(self.resource_code, "pay_line").get(Reimbursement.objects.select_for_update(), pk)
            return Response(payable_data(self.policy, row))


def payable_data(policy, row):
    """待付清单和报销原单采用同一终审快照、已付行与授权范围。"""
    code, action = "finance.reimbursement", "pay_line"
    policy.require_write_fields(code, action, row, RULES[code][action].fields)
    states = policy.read_fields(code, "view", row)
    if states["status_code"] != "PLAIN" or states["approved_line_no"] != "PLAIN":
        raise PolicyDenied("field")
    if row.status_code != "APPROVED":
        raise ValidationError("请先完成终审。")
    approval = payments.final_approval(row)
    projects = {line["project_id"] for line in approval.snapshot["lines"] if line["project_id"]}
    if not _full_expense_access(policy, row, projects, action=action):
        raise PolicyDenied()
    departments = Project.objects.filter(pk__in=projects).values_list("department_id", flat=True)
    for dept in departments.distinct():
        owner = Ownership(department_id=dept)
        policy.require_write_fields(code, action, owner, RULES[code][action].fields)
        if policy.read_fields(code, "view", owner)["approved_line_no"] != "PLAIN":
            raise PolicyDenied("field")
    balance_projects, department_balances = set(), False
    balance_keys = ("approved_line_no", "payment_history", "paid_amount")
    if all(states[key] == "PLAIN" for key in balance_keys):
        covered = policy.departments_with_access(code, "view", plain_fields=(*_EXPENSE_LINE_FIELDS, *balance_keys))
        balance_projects = set(Project.objects.filter(pk__in=projects, department_id__in=covered).values_list("pk", flat=True))
        # 部门费用后续可归属任一项目。判断可见性与实际是否已分摊无关，以免暴露范围外的付款。
        department_balances = not Project.objects.exclude(department_id__in=covered).exists()
    return {"action_version": maintenance.version(row),
                     "results": payments.payable_lines(approval, balance_projects, department_balances)}


class AllocationPreview(ResourceAPIView):
    """核销经办人须能读取对应应收余额及到账凭据，才能取得金额试算。"""

    resource_code = "finance.receivable"
    action_map = {"post": "allocate"}

    def post(self, request, pk):
        validate_query(request)
        fields = _data(request, ("receipt_id", "effective_on", "amount"))
        with control_transaction():
            row = self.policy.scope(self.resource_code, "allocate").get(Receivable.objects.all(), pk)
            row.project = _project(row.project_id)
            self.policy.require_write_fields(self.resource_code, "allocate", row, fields.keys())
            states = self.policy.read_fields(self.resource_code, "view", row)
            if any(states[key] != "PLAIN" for key in ("balance", "project_id", "status_code", "recognized_on")):
                raise PolicyDenied("field")
            receipts = SettlementFeedback.objects.filter(feedback_kind_code="COLLECTION")
            receipt = self.policy.scope("finance.receipt", "view").get(receipts, _positive_key(fields["receipt_id"]))
            states = self.policy.read_fields("finance.receipt", "view", receipt)
            if any(states[key] != "PLAIN" for key in ("collection_amount", "project_id", "status_code", "occurred_at")):
                raise PolicyDenied("field")
            if receipt.project_id != row.project_id:
                raise ValidationError("请选择本项目的到账凭据。")
            result = ar.preview_receivable_allocation(pk, receipt_id=receipt.pk, amount=fields["amount"],
                                                      effective_on=_date(fields["effective_on"]))
        return Response(result)


class FinanceCommand(ResourceAPIView):
    """固定路由决定命令，在统一授权锁和业务事务内同时验证来源、对象和字段。"""

    command = ""
    resource_code = "finance.receivable"

    def post(self, request, pk):
        validate_query(request)
        with control_transaction():
            if self.command in RULES.get(self.resource_code, {}):
                if self.command == "pay_line" and "account_ref" in request.data:
                    from .treasury_workbench import book_payment
                    values = dict(request.data)
                    account = values.pop("account_ref")
                    result = self.maintain(request, pk, submitted=values)
                    book_payment(self.policy, pk, values, account, request.user)
                    return result
                return self.maintain(request, pk)
            is_receipt = self.resource_code == "finance.receipt"
            rows = (
                SettlementFeedback.objects.filter(feedback_kind_code="COLLECTION")
                if is_receipt
                else Receivable.objects.all()
            )
            row = self.policy.scope(self.resource_code, self.command).get(rows, pk)
            if self.command == "confirm":
                data = _data(request, (), ("request_key", "action_version"))
                if data.get("action_version") is not None:
                    _project(row.project_id)
                    row = self.policy.scope(self.resource_code, self.command).get(rows.select_for_update(), pk)
                    if row.status_code == "DRAFT" and data["action_version"] != maintenance.version(row):
                        raise ValidationError("单据已经修改，请刷新后重新确认。")
                fn = confirm_settlement_feedback if is_receipt else ar.confirm_receivable
                fn(pk, actor_id=request.user.pk)
            else:
                apply = self.command == "allocate"
                origin = "receipt_id" if apply else "allocation_id"
                fields = _data(
                    request,
                    (origin, "effective_on", "amount", "request_key"),
                    ("action_version",) if apply else ("refund_id", "action_version"),
                )
                fields.pop("action_version", None)
                self.policy.require_write_fields(self.resource_code, self.command, row, set(fields) - {"request_key"})
                _positive_key(fields[origin])
                if fields.get("refund_id") is not None:
                    _positive_key(fields["refund_id"])
                fields["effective_on"] = _date(fields["effective_on"])
                fn = ar.allocate_receivable if apply else ar.reverse_receivable
                fn(pk, **fields, actor_id=request.user.pk)
            record_change(
                actor=request.user,
                action="policy.write",
                target=row,
                resource=self.resource_code + ".action." + self.command,
            )
        return Response(status=204)

    def maintain(self, request, pk, submitted=None):
        """锁后复核全套动作与版本，同一来源请求重送不会重复推进签审或生成修订。"""
        resource, action = self.resource_code, self.command
        rule = RULES[resource][action]
        model = {
            "finance.receivable": Receivable,
            "finance.receipt": SettlementFeedback,
            "finance.reimbursement": Reimbursement,
        }[resource]
        query = model.objects.all()
        if model is SettlementFeedback:
            query = query.filter(feedback_kind_code="COLLECTION")
        ref = self.policy.scope(resource, action).get(query, pk)
        if model is not Reimbursement:
            _project(ref.project_id)
        row = self.policy.scope(resource, action).get(query.select_for_update(), pk)
        actor = request.user
        body = _fields(submitted if submitted is not None else request.data, (*rule.fields, "request_key", "action_version"), rule.optional)
        key = _required_text(body.pop("request_key"), "request_key", 64)
        expected = body.pop("action_version")
        fingerprint = _digest([resource, pk, action, actor.pk, expected, body])
        event = FinancialAction.objects.filter(request_key=key).first()
        if event:
            if event.fingerprint != fingerprint:
                raise ValidationError("此请求标识已用于不同的单据操作。")
            return Response(status=204)
        if (
            expected != maintenance.version(row)
            or row.status_code not in rule.states
            or not maintenance.allowed_state(resource, action, row, actor)
        ):
            raise ValidationError("记录版本或办理步骤已变化，请刷新后重试。")
        states = self.policy.read_fields(resource, "view", row)
        if states["status_code"] != "PLAIN":
            raise PolicyDenied()
        if body:
            self.policy.require_write_fields(resource, action, row, body.keys())
        if resource == "finance.receivable" and action == "edit" and "settlement_feedback_id" in body:
            check_settlement_link(self.policy, row.project_id, body["settlement_feedback_id"])
        if action == "send_back":
            self.policy.require_object(resource, APPROVAL[row.status_code][0], row)
        if model is Reimbursement:
            projects = set(row.lines.exclude(project_id=None).values_list("project_id", flat=True))
            if action in ("share_payment","company_payment"):
                payment = payments.selected(row, body["payment_line_id"])
                projects.update(payments.target_projects(payment))
                if action == "share_payment":
                    projects.add(_project(body["project_id"]).pk)
            if action in payments.PAYMENT_ACTIONS:
                for department_id in Project.objects.filter(pk__in=projects).values_list("department_id", flat=True).distinct():
                    self.policy.require_write_fields(resource, action, Ownership(department_id=department_id), body.keys())
            if action == "edit":
                if not isinstance(body["lines"], list) or not 1 <= len(body["lines"]) <= 100:
                    raise ValidationError("需填写有效的报销明细。")
                for part in body["lines"]:
                    if not isinstance(part, dict) or set(part) - set(LINE_KEYS):
                        raise ValidationError("明细字段无效。")
                    if part.get("project_id") is not None:
                        projects.add(_positive_key(part["project_id"]))
                on = body["reimbursement_date"] = _date(body["reimbursement_date"])
                if not applicant_belongs_on(row.applicant_id, row.department_id, on):
                    raise ValidationError("报销日期的员工任用与单据部门不一致。")
            if not _full_expense_access(self.policy, row, projects, action=action):
                raise PolicyDenied()
        reason = body.get("correction_reason", "")
        if "correction_reason" in rule.fields:
            reason = _required_text(reason, "correction_reason", 4000)
        elif not isinstance(reason, str) or len(reason) > 4000:
            raise ValidationError("办理说明过长。")
        event = FinancialAction.objects.create(
            resource=resource,
            object_id=pk,
            action=action,
            request_key=key,
            fingerprint=fingerprint,
            from_state=row.status_code,
            to_state=row.status_code,
            reason=reason,
            created_by_id=actor.pk,
            updated_by_id=actor.pk,
        )
        handler = {
            Receivable: maintenance.update_receivable,
            SettlementFeedback: maintenance.update_receipt,
            Reimbursement: maintenance.update_expense,
        }[model]
        handler(row, action, body, event, actor)
        event.to_state = row.status_code
        event.save(update_fields=("to_state", "round_no", "snapshot", "updated_at"))
        record_change(actor=actor, action="policy.write", target=row, resource=resource + ".action." + action)
        return Response(status=204)
