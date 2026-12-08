"""项目人工工作台多岗预览、试算、确认和逐版回查。"""

from django.core.exceptions import ValidationError
from rest_framework.response import Response

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee
from apps.hr.services.project_payroll_costs import project_commission_lines
from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.org.models import Department
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from kit import money
from .allocation_models import LaborAllocationBatch
from .count_share_api import require_plain
from .labor_declaration import COUNT_WRITE
from .models import Project
from .services import multirole_shares as shares


def check_departments(policy, ids, manager):
    """经理岗选择部门仍按既有最高权限规则；凭据中的原部门同样鉴权。"""
    if not isinstance(ids, list):
        raise ValidationError("请选择部门范围。")
    departments = sorted(positive_id(i) for i in ids)
    if manager:
        if not policy.current_user().is_superuser:
            raise PolicyDenied("action")
        if not departments or len(set(departments)) != len(departments):
            raise ValidationError("请勾选经理岗参与分摊的部门。")
        for pk in departments:
            row = related(policy, "hr.department", Department.objects.all(), pk=pk)
            require_plain(policy, "hr.department", row, ("name",))
    elif departments:
        raise ValidationError("仅部门经理岗需要选择分摊部门。")
    return departments


def project_rights(policy, ids, *, manager, commission, live, history=False):
    """完整分母、曾经采用的项目和提成归属均须有权办理，避免跨部门拼接。"""
    names = {}
    fields = [
        "project_id",
        "personnel_group_code",
        "allocated_amount",
        "method_code",
        "allocation_batch_id",
        "revision_no",
    ]
    if commission:
        fields.append("project_commission")
    if live:
        fields.extend(("numerator", "denominator"))
    if history:
        fields.append("change_reason")
    for pk in sorted(ids):
        project = related(policy, "pm.project", Project.objects.select_for_update(), pk=pk)
        require_plain(policy, "pm.project", project, ("name",))
        owner = Ownership(department_id=project.department_id)
        require_plain(policy, "pm.labor_share", owner, fields)
        policy.require_write_fields(
            "pm.labor_share", "count_share", owner, (*COUNT_WRITE, "department_ids") if manager else COUNT_WRITE
        )
        names[pk] = project.name
    return names


def require_host_action(policy, roles, previous, old_ids):
    """兼主播的项目仍需原有主播人工动作；只有项目数权限不能借多岗入口改写实播份额。"""
    host_ids = {p["id"] for role in roles if role["group"] == "HOST" for p in role["projects"]}
    if previous:
        if previous.rule_version in ("WB-LIVE-TIME-V1", "WB-HOST-MANUAL-V1"):
            host_ids.update(old_ids)
        elif previous.coverage_snapshot.get("multi_role_basis", {}).get("has_host"):
            record = shares.frozen(previous)
            host_ids.update(
                p["id"] for role in record["roles"] if role["group"] == "HOST" for p in role["projects"]
            )
    fields = {"cost_id": True, "change_reason": True}
    if previous:
        fields["prior_batch_id"] = True
    for department_id in (
        Project.objects.filter(pk__in=host_ids).values_list("department_id", flat=True).distinct()
    ):
        check_target(policy, "pm.labor_share", department_id, fields)


class MultiRoleShare(ResourceAPIView):
    """预览与确认都在项目、员工及权限锁内重读当期原单。"""

    resource_code = "pm.labor_share"
    action_map = {"post": "count_share"}
    operation = "basis"

    def post(self, request):
        validate_query(request)
        data = request.data
        keys = {"cost_id"}
        if self.operation != "history":
            keys.add("department_ids")
        if self.operation in ("preview", "confirm"):
            keys.update(("basis", "roles"))
        if self.operation == "confirm":
            keys.update(("prior_batch_id", "reason"))
        if not isinstance(data, dict) or set(data) != keys:
            raise ValidationError("请核对多岗人工分摊字段。")
        with control_transaction():
            policy = for_user(request.user)
            cost = related(
                policy,
                "hr.employee_cost",
                EmployeeMonthCost.objects.filter(status_code="CONFIRMED"),
                pk=positive_id(data["cost_id"]),
            )
            require_plain(policy, "hr.employee_cost", cost, ("period_month", "status_code", "cost_amount"))
            code, prior = shares.active_chain(cost)
            if self.operation == "history":
                response = self.history(policy, code)
            else:
                response = self.process(policy, cost, prior, data)
            if self.operation != "confirm":
                record_read(actor=request.user, resource=self.resource_code, action="count_share", target=cost.pk)
            return response

    def history(self, policy, code):
        """只解密已授权版本的加密岗位金额，目录改名不影响分摊基数。"""
        result = []
        for batch in LaborAllocationBatch.objects.filter(
            batch_code=code, rule_version="WB-MULTI-V1", status_code="CONFIRMED"
        ).order_by("-revision_no"):
            snapshot = batch.coverage_snapshot["multi_role_basis"]
            departments = snapshot["departments"]
            check_departments(policy, departments, bool(departments))
            source = batch.sources.get()
            original = related(
                policy, "hr.employee_cost", EmployeeMonthCost.objects.all(), pk=source.employee_month_cost_id
            )
            require_plain(policy, "hr.employee_cost", original, ("period_month", "status_code", "cost_amount"))
            names = project_rights(
                policy,
                batch.coverage_snapshot["project_ids"],
                manager=bool(departments),
                commission=project_commission_lines(original).exists(),
                live=snapshot.get("has_host", True),
                history=True,
            )
            doc = shares.frozen(batch)
            result.append(
                {
                    "id": batch.pk,
                    "revision": batch.revision_no,
                    "cost_id": original.pk,
                    "reason": doc["reason"],
                    "roles": doc["roles"],
                    "projects": doc["projects"],
                    "names": names,
                }
            )
        return Response({"versions": result}, headers={"Cache-Control": "private, no-store"})

    def process(self, policy, cost, prior, data):
        groups = shares.role_groups(cost)
        if len(groups) < 2 and not (prior and prior.rule_version == "WB-MULTI-V1" and groups):
            raise ValidationError("该员工本月未确认多个分摊岗位，请核对任期或使用单岗分摊入口。")
        manager = "DEPT_MANAGER" in groups
        departments = check_departments(policy, data["department_ids"], manager)
        roles, ids, digest = shares.structure(cost, departments)
        old_ids = set()
        if prior:
            old = prior.coverage_snapshot
            old_ids.update(old.get("project_ids", []))
            old_ids.update(old.get("suggestion_project_ids", []))
            # 原主播零实播选择待分摊时没有项目金额行，仍须核对曾选项目与旧人员成本权限。
            if old.get("host_manual"):
                old_ids.add(old["host_manual"]["project_id"])
            previous_cost = related(
                policy,
                "hr.employee_cost",
                EmployeeMonthCost.objects.all(),
                pk=prior.sources.get().employee_month_cost_id,
            )
            require_plain(
                policy, "hr.employee_cost", previous_cost, ("period_month", "status_code", "cost_amount")
            )
            old_manager = old.get("multi_role_basis", {}).get("departments") or old.get("count_basis", {}).get(
                "department_ids"
            )
            if old_manager:
                check_departments(policy, old_manager, True)
        names = project_rights(
            policy,
            ids | old_ids,
            manager=manager,
            commission=project_commission_lines(cost).exists(),
            live="HOST" in groups,
        )
        require_host_action(policy, roles, prior, old_ids)
        Employee.objects.select_for_update().get(pk=cost.employee_id)
        roles, again, current = shares.structure(cost, departments)
        _, now = shares.active_chain(cost)
        if ids != again or digest != current or (prior and prior.pk) != (now and now.pk):
            raise ValidationError("项目范围或分摊依据已变化，请重新核对。")
        total, direct, common = shares.available(cost)
        report = {
            "basis": digest,
            "period_month": cost.period_month,
            "names": names,
            "roles": roles,
            "cost_amount": money.fmt(total),
            "common": money.fmt(common),
            "commission": money.fmt(total - common),
            "direct": {str(pk): money.fmt(amount) for pk, amount in direct.items()},
            "prior_batch_id": prior.pk if prior else None,
        }
        if self.operation != "basis":
            if data["basis"] != digest:
                raise ValidationError("原单或岗位依据已变化，请重新核对。")
            calculation = shares.calculate(cost, roles, direct, common, data["roles"])
            report["calculation"] = calculation
            if self.operation == "confirm":
                prior_id = data["prior_batch_id"]
                if prior_id is not None:
                    prior_id = positive_id(prior_id)
                batch = shares.save(
                    cost, calculation, digest, departments, prior_id, data["reason"], policy.current_user().pk
                )
                if not prior or batch.pk != prior.pk:
                    record_change(
                        actor=policy.current_user(),
                        resource="pm.labor_share.action.count_share",
                        action="policy.write",
                        target=batch,
                    )
                return Response(
                    {"id": batch.pk, "revision": batch.revision_no}, headers={"Cache-Control": "private, no-store"}
                )
        return Response(report, headers={"Cache-Control": "private, no-store"})
