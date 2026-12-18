"""银行认领台账。原件按财务经办部门授权，项目到账和应收逐项复核原资源权限。"""
import csv
import io
from django.core.exceptions import ValidationError
from django.db.models import F, Sum
from django.utils import timezone
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.finance import bank_models as bank
from apps.finance.declaration import CASH_CREATE
from apps.finance.models import Receivable
from apps.finance.services import bank_entries, receivables
from apps.finance.workbench import _data, _date, _positive_key
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.pm.models import Project
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from kit import money

BANK = "finance.bank_entry"
RECEIPT = "finance.receipt"
AR = "finance.receivable"
ORIGINAL = ("account_ref", "bank_reference", "payer", "occurred_at", "amount")
CREATE = ("department_id", *ORIGINAL)
CLAIM = ("project_id", "amount")
BALANCES = ("amount", "remaining", "claimed")
AR_FIELDS = ("receivable_no", "amount", "project_id", "balance", "status_code", "recognized_on")
RECEIPT_FIELDS = ("project_id", "financial_record_key", "collection_amount", "occurred_at", "status_code")
CSV_HEADERS = dict(zip(("收款账户", "银行流水号", "付款方", "到账时间", "到账金额"), ORIGINAL))


def plain(policy, resource, row, keys):
    states = policy.read_fields(resource, "view", row)
    if any(states.get(key) != "PLAIN" for key in keys):
        raise PolicyDenied("field")


def claim_rights(policy, row):
    plain(policy, BANK, row, (*ORIGINAL, *BALANCES, "claims"))
    policy.require_write_fields(BANK, "claim", row, CLAIM)
    if not row.active_slot:
        raise ValidationError("该流水已撤销。")


def void_rights(policy, row):
    """须能核对原件和认领情况，且在原部门有独立撤销权。"""
    plain(policy, BANK, row, (*ORIGINAL, *BALANCES, "claims"))
    policy.require_write_fields(BANK, "void_unclaimed", row, ("correction_reason",))


def project_rights(policy, project):
    plain(policy, "pm.project", project, ("name", "client_id"))
    owner = policy.require_create(RECEIPT, {"department_id": project.department_id})
    policy.require_write_fields(RECEIPT, "create", owner, CASH_CREATE)
    policy.require_object(RECEIPT, "confirm", owner)
    plain(policy, RECEIPT, owner, RECEIPT_FIELDS)


def ar_rights(policy, row):
    plain(policy, AR, row, AR_FIELDS)
    policy.require_write_fields(AR, "allocate", row, ("receipt_id", "amount", "effective_on"))


class BankEntries(ResourceAPIView):
    resource_code = BANK
    action_map = {"get":"view", "post":"create"}

    def present(self, row, reconciled):
        used = row.used or money.ZERO
        values = {key:getattr(row, key) for key in ("id", *CREATE)}
        values.update(claimed=money.fmt(used), remaining=money.fmt(money.sub(row.amount, used) if row.active_slot else money.ZERO))
        result = self.policy.project(BANK, "view", row, values)
        if not row.active_slot:
            plain(self.policy, BANK, row, BALANCES)
            return {**result, "can_claim":False, "voided":True}
        if row.used is None and row.pk not in reconciled:
            try:
                void_rights(self.policy, row)
                result["can_void"] = True
            except PolicyDenied:
                pass
        try:
            claim_rights(self.policy, row)
            result["can_claim"] = used < row.amount
        except PolicyDenied:
            result["can_claim"] = False
        return result

    @projected_list
    def get(self, request, pk=None):
        rows = self.policy.scope(BANK, "view").filter(bank.BankEntry.objects.all()).annotate(used=Sum("claims__amount"))
        if pk is not None:
            validate_query(request)
            row = rows.filter(pk=pk).first()
            if row is None:
                raise PolicyDenied()
            result = self.present(row, bank_entries.reconciled_ids([row]))
            if self.policy.read_fields(BANK, "view", row).get("claims") == "PLAIN":
                result["parts"] = []
                for part in row.claims.select_related("receipt__project").order_by("id"):
                    receipt = part.receipt
                    try:
                        plain(self.policy, RECEIPT, receipt, RECEIPT_FIELDS)
                        plain(self.policy, "pm.project", receipt.project, ("name",))
                    except PolicyDenied:
                        continue
                    result["parts"].append({"brand":receipt.project.name, "receipt":receipt.financial_record_key,
                                            "amount":money.fmt(part.amount), "receipt_id":receipt.pk})
            return Response(result)
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params,"status")
        state = request.query_params.get("status")
        rows = rows.filter(active_slot=None if state == "void" else True)
        if state:
            self.policy.require_query_fields(BANK,"view",BALANCES)
            if state=="pending":
                rows = rows.filter(used__isnull=True)
            elif state=="partial":
                rows = rows.filter(used__gt=0,used__lt=F("amount"))
            elif state=="done":
                rows = rows.filter(used=F("amount"))
            elif state!="void":
                raise ValidationError("无效的认领状态。")
        page = pager.paginate_queryset(rows.order_by("-occurred_at", "-pk"), request)
        reconciled = bank_entries.reconciled_ids(page)
        response = pager.get_paginated_response([self.present(row, reconciled) for row in page])
        try:
            depts = self.policy.departments_with_access(BANK,"create",writable_fields=CREATE)
            response.data["departments"] = list(depts.order_by("name","pk").values("id","name"))
        except PolicyDenied:
            response.data["departments"] = []
        return response

    def post(self, request):
        validate_query(request)
        imported = "csv" in request.data
        data = _data(request, ("department_id", "csv") if imported else CREATE)
        dept = _positive_key(data["department_id"])
        with control_transaction():
            owner = self.policy.require_create(BANK, {"department_id":dept})
            self.policy.require_write_fields(BANK,"create",owner,CREATE)
            plain(self.policy,BANK,owner,ORIGINAL)
            rows = [data]
            if imported:
                raw = data["csv"]
                if not isinstance(raw,str) or len(raw)>250000:
                    raise ValidationError("文件过大。")
                try:
                    reader = csv.DictReader(io.StringIO(raw.lstrip("\ufeff")), strict=True)
                    if reader.fieldnames != list(CSV_HEADERS):
                        raise ValidationError("请使用模板列名及顺序。")
                    rows = []
                    for item in reader:
                        if None in item or len(rows)>=500:
                            raise ValidationError("每次最多 500 行，请核对列数。")
                        rows.append({field:item[label] for label,field in CSV_HEADERS.items()})
                except csv.Error:
                    raise ValidationError("CSV 格式不完整。") from None
                if not rows:
                    raise ValidationError("缺少流水。")
            created = 0
            for values in rows:
                entry, new = bank_entries.register(dept, request.user.pk, values)
                if new:
                    record_change(actor=request.user, action="policy.write", target=entry, resource=BANK+".action.create")
                created += int(new)
        return Response({"created":created, "duplicates":len(rows)-created})


class VoidBankEntry(ResourceAPIView):
    """提交必须重新读取原件，不信任客户端展示的待认领余额。"""
    resource_code = BANK
    action_map = {"post": "void_unclaimed"}

    def post(self, request, pk):
        validate_query(request)
        data = _data(request, ("request_key", "correction_reason"))
        with control_transaction():
            policy = for_user(request.user)
            row = policy.scope(BANK, "view").get(bank.BankEntry.objects.select_for_update(), pk)
            void_rights(policy, row)
            if bank_entries.void_unclaimed(row, request.user, data):
                record_change(actor=request.user, action="policy.write", target=row, resource=BANK+".action.void_unclaimed")
        return Response(status=204)


class BankClaimView(ResourceAPIView):
    resource_code = BANK
    action_map = {"get":"claim", "post":"claim"}

    def get(self, request, pk):
        """候选项目、应收只从能办理的范围中选，并按品牌和单号继续缩小。"""
        validate_query(request, ("q","project","ar_q","page","page_size"))
        row = self.policy.scope(BANK,"view").get(bank.BankEntry.objects.all(),pk)
        claim_rights(self.policy,row)
        project_id = request.query_params.get("project")
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params, "q","project","ar_q")
        if project_id:
            try:
                ident = int(project_id)
            except ValueError:
                raise ValidationError("无效项目。") from None
            project = self.policy.scope("pm.project","view").get(Project.objects.all(),ident)
            project_rights(self.policy,project)
            try:
                depts = self.policy.departments_with_access(AR,"view",plain_fields=AR_FIELDS)
                allowed = self.policy.departments_with_access(AR,"allocate",writable_fields=("receipt_id","effective_on","amount"))
                items = Receivable.objects.filter(
                    project=project,project__department_id__in=depts)
                items = items.filter(project__department_id__in=allowed, status_code="CONFIRMED",
                                     receivable_no__icontains=request.query_params.get("ar_q","")[:128])
                items = receivables._dated(items,timezone.localdate()).order_by("due_on","pk")
            except PolicyDenied:
                items = Receivable.objects.none()
            page = pager.paginate_queryset(items,request)
            options = []
            for item in page:
                ar_rights(self.policy,item)
                info = receivables.receivable_payload(item,timezone.localdate())
                options.append({"id":item.pk,"label":item.receivable_no,"balance":info["balance"]})
        else:
            depts = self.policy.departments_with_access("pm.project","view",plain_fields=("name","client_id"))
            projects = Project.objects.filter(department_id__in=depts)
            for action, keys in (("create",CASH_CREATE),("confirm",()),("view",RECEIPT_FIELDS)):
                kwargs = {"writable_fields":keys} if action=="create" else {"plain_fields":keys}
                projects = projects.filter(department_id__in=self.policy.departments_with_access(RECEIPT,action,**kwargs))
            first = row.claims.select_related("receipt__project").order_by("pk").first()
            if first:
                projects = projects.filter(client_id=first.receipt.project.client_id)
            projects = projects.filter(name__icontains=request.query_params.get("q","")[:128]).order_by("name","pk")
            page = pager.paginate_queryset(projects,request)
            options = []
            for proj in page:
                project_rights(self.policy,proj)
                fields = self.policy.project("pm.project","view",proj,{"name":proj.name,"project_code":proj.project_code})
                options.append({"id":proj.pk,"label":" · ".join(v for v in (fields["name"],fields.get("project_code")) if v and v!="***")})
        return pager.get_paginated_response(options)

    def post(self, request, pk):
        validate_query(request)
        data = _data(request,("request_key","project_id","amount","business_period_month","settlement_period_month"),
                     ("receivable_id","effective_on"))
        if ("receivable_id" in data) != ("effective_on" in data):
            raise ValidationError("应收和核销日期须同时填报。")
        with control_transaction():
            row = self.policy.scope(BANK,"view").get(bank.BankEntry.objects.select_for_update(),pk)
            claim_rights(self.policy,row)
            project = self.policy.scope("pm.project","view").get(Project.objects.select_for_update(),_positive_key(data["project_id"]))
            project_rights(self.policy,project)
            ar = None
            if "receivable_id" in data:
                ar = self.policy.scope(AR,"allocate").get(Receivable.objects.all(),_positive_key(data["receivable_id"]))
                ar_rights(self.policy,ar)
            part = bank_entries.claim(row.pk,project,data["amount"],_date(data["business_period_month"]),
                _date(data["settlement_period_month"]),data["request_key"],request.user.pk,receivable=ar,
                effective_on=_date(data["effective_on"]) if ar else None)
            record_change(actor=request.user,action="policy.write",target=part,resource=BANK+".action.claim")
        return Response(status=204)
