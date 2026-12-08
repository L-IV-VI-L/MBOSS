"""主播人工分摊预览与确认，先核对完整项目范围，再读取各项目的金额。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework.response import Response

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee
from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import for_user
from .allocation_models import LaborAllocationBatch
from .count_share_api import require_plain
from .labor_declaration import LABOR_WRITE
from .models import Project
from .services.host_shares import host_basis, live_projects, review_host_share, save_host_share


def prior_projects(batch):
    """人工待分摊没有项目金额行，更正时也须核对原来审阅的项目。"""
    if not batch:
        return set()
    snapshot = batch.coverage_snapshot
    ids = set(snapshot.get("project_ids", [])) | set(snapshot.get("suggestion_project_ids", []))
    if snapshot.get("host_manual"):
        ids.add(snapshot["host_manual"]["project_id"])
    return ids


def process_host_share(context, data, *, preview=False, legacy=False):
    """项目、员工依次加锁。旧接口仍支持凭成本编号按确认实播办理。"""
    cost = related(context, "hr.employee_cost", EmployeeMonthCost.objects.filter(status_code="CONFIRMED"),
                   pk=positive_id(data.get("cost_id")))
    if not legacy:
        require_plain(context, "hr.employee_cost", cost, ("cost_amount","period_month","status_code"))
    chain = LaborAllocationBatch.objects.filter(batch_code=f"WB-LIVE-{cost.period_month:%Y%m}-{cost.employee_id}")
    latest = chain.order_by("-revision_no").first()
    from .services.multirole_shares import role_groups
    if (latest and latest.rule_version=="WB-MULTI-V1") or len(role_groups(cost))>1:
        raise ValidationError("本成本月涉及多个岗位，请进入多岗人工分摊按岗位核定普通人工。")
    prior_id = data.get("prior_batch_id")
    if prior_id is not None:
        prior_id = positive_id(prior_id)
    if data.get("remainder_project_id") is not None:
        positive_id(data["remainder_project_id"])
    if not preview and ((not latest and prior_id is not None) or
                        (latest and prior_id not in (latest.pk, latest.supersedes_id))):
        raise ValidationError("分摊版本已变化，请重新核对。")
    if legacy:
        ids, digest = live_projects(cost), None
        if not ids:
            raise ValidationError("本月没有已确认的实播时长，请进入主播人工核对。")
    else:
        ids, digest = host_basis(cost)
    fields = {key:True for key in data if key in LABOR_WRITE and data[key] is not None}
    if not legacy and (digest or latest):
        fields["change_reason"] = True
    if latest and not legacy:
        fields["prior_batch_id"] = True
    previous = chain.filter(pk=prior_id).first() if prior_id else None
    names = {}
    can_read_reason = bool(preview and latest and latest.coverage_snapshot.get("host_manual"))
    for pk in sorted(set(ids) | prior_projects(previous) | prior_projects(latest)):
        project = related(context, "pm.project", Project.objects.select_for_update(), pk=pk)
        check_target(context, "pm.labor_share", project.department_id, fields)
        if not legacy:
            require_plain(context, "pm.project", project, ("name",))
            keys = ["project_id","project_name","allocated_amount","numerator","denominator","method_code","personnel_group_code"]
            if latest:
                keys.extend(("allocation_batch_id","revision_no"))
            scope = Ownership(department_id=project.department_id)
            require_plain(context, "pm.labor_share", scope, keys)
            if can_read_reason:
                can_read_reason = context.read_fields("pm.labor_share", "view", scope).get("change_reason") == "PLAIN"
            names[pk] = project.name
    Employee.objects.select_for_update().get(pk=cost.employee_id)
    latest_id = chain.order_by("-revision_no").values_list("pk", flat=True).first()
    if (host_basis(cost) != (ids,digest) or latest_id != (latest.pk if latest else None)):
        raise ValidationError("项目范围或分摊版本已变化，请重新核对。")
    source, report = review_host_share(cost, ids, digest)
    if preview:
        for project in report["projects"]:
            project["name"] = names[project["id"]]
        report.update(period_month=cost.period_month.isoformat()[:7], prior_batch_id=latest_id,
                      prior_revision=latest.revision_no if latest else None,
                      prior_decision=latest.coverage_snapshot.get("host_manual",{}).get("decision") if latest else None)
        if can_read_reason:
            report["prior_reason"] = latest.change_reason
        return report
    if not legacy and data.get("basis") != report["basis"]:
        raise ValidationError("分摊依据已变化，请重新核对。")
    return save_host_share(cost, source, report, data, context.current_user().pk)


class LiveShareReview(ResourceAPIView):
    """使用既有主播分摊权限，预览不产生分摊记录。"""
    resource_code = "pm.labor_share"
    action_map = {"post":"create"}
    save = False

    def post(self, request):
        validate_query(request)
        data = request.data
        keys = set(LABOR_WRITE) | {"basis","decision"} if self.save else {"cost_id"}
        if not isinstance(data,dict) or set(data)-keys or (self.save and not {"basis","prior_batch_id"} <= data.keys()):
            raise ValidationError("主播分摊字段无效。")
        with transaction.atomic(), control_transaction():
            context = for_user(request.user)
            result = process_host_share(context, data, preview=not self.save)
            if self.save:
                record_change(actor=request.user, resource="pm.labor_share.action.create", action="policy.write", target=result)
                return Response(status=204)
            record_read(actor=request.user, resource=self.resource_code, action="create", target=data["cost_id"])
            return Response(result,headers={"Cache-Control":"private, no-store"})


class LiveShareSave(LiveShareReview):
    """重新计算已核对依据并冻结经办人的选择。"""
    save = True
