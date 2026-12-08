"""岗位人工分摊的范围预览及正式确认。每次提交重新核对完整分母和权限。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework.response import Response

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee
from apps.hr.services.project_payroll_costs import project_commission_lines
from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.org.models import Department
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .allocation_models import LaborAllocationBatch
from .labor_declaration import COUNT_WRITE
from .models import Project
from .services.count_shares import ROLES, project_basis, review, save_count_share


def require_plain(context, resource, row, keys):
    states = context.read_fields(resource,"view",row)
    if any(states.get(key) != "PLAIN" for key in keys):
        raise PolicyDenied("field")


class CountShareReview(ResourceAPIView):
    """所有目的项目都需授权，避免只按可见项目重算分母。"""
    resource_code = "pm.labor_share"
    action_map = {"post":"count_share"}
    save = False

    def post(self, request):
        validate_query(request)
        data = request.data
        keys = {"cost_id","personnel_group_code","department_ids"}
        if self.save:
            keys |= {"basis","lines","change_reason","cent_projects","prior_batch_id"}
        if not isinstance(data,dict) or set(data)-keys:
            raise ValidationError("分摊字段无效。")
        with transaction.atomic(), control_transaction():
            return self.process(for_user(request.user),data)

    def process(self, context, data):
        group = data.get("personnel_group_code")
        departments = data.get("department_ids",[])
        if not isinstance(group,str) or group not in ROLES or not isinstance(departments,list):
            raise ValidationError("请选择分摊人员分类。")
        fields = list(COUNT_WRITE)
        if group=="DEPT_MANAGER":
            if not context.current_user().is_superuser:
                raise PolicyDenied("action")
            fields.append("department_ids")
            departments = sorted(positive_id(i) for i in departments)
            if not departments or len(departments)!=len(set(departments)):
                raise ValidationError("请选择部门。")
            for pk in departments:
                dept = related(context,"hr.department",Department.objects.all(),pk=pk)
                require_plain(context,"hr.department",dept,("name",))
        elif departments:
            raise ValidationError("该岗位按个人负责项目分摊。")
        cost = related(context,"hr.employee_cost",EmployeeMonthCost.objects.filter(status_code="CONFIRMED"),pk=positive_id(data.get("cost_id")))
        require_plain(context,"hr.employee_cost",cost,("cost_amount","period_month","status_code"))
        prior = LaborAllocationBatch.objects.filter(batch_code=f"WB-COUNT-{cost.period_month:%Y%m}-{cost.employee_id}").order_by("-revision_no").first()
        if prior and prior.rule_version=="WB-MULTI-V1":
            raise ValidationError("此月已按多岗核定，请从多岗人工分摊更正并保留旧版明细。")
        if prior and not context.current_user().is_superuser and prior.sources.filter(personnel_group_code="DEPT_MANAGER").exists():
            raise PolicyDenied("action")
        projects, _, _, _ = project_basis(cost,group,departments)
        ids = {p.pk for p in projects}
        previous_ids = prior.coverage_snapshot["project_ids"] if prior else []
        # 更正时须有权办理此前所有去向；即使某项目已移出，本次也核对它。
        for pk in sorted(ids.union(previous_ids)):
            project = related(context,"pm.project",Project.objects.select_for_update(),pk=pk)
            require_plain(context,"pm.project",project,("name",))
            owner = Ownership(department_id=project.department_id)
            require_plain(context,self.resource_code,owner,("project_id","personnel_group_code","method_code","allocated_amount"))
            context.require_write_fields(self.resource_code,"count_share",owner,fields)
        Employee.objects.select_for_update().get(pk=cost.employee_id)
        projects, manual, ranges, facts = project_basis(cost,group,departments)
        if ids!={p.pk for p in projects}:
            raise ValidationError("项目范围已变化。")
        if project_commission_lines(cost).exists():
            for project in projects:
                require_plain(context, self.resource_code, Ownership(department_id=project.department_id), ("project_commission",))
        report = review(cost,group,departments,projects,manual,ranges,facts)
        report["prior_batch_id"] = prior.pk if prior else None
        actor = context.current_user()
        if not self.save:
            record_read(actor=actor,resource=self.resource_code,action="count_share",target=cost.pk)
            return Response(report,headers={"Cache-Control":"private, no-store"})
        prior_id = data.get("prior_batch_id")
        if prior_id is not None:
            positive_id(prior_id)
        # 服务按原批次和完整请求判断重送，过期且内容不同的提交不能覆盖新版本。
        batch = save_count_share(cost,data,report,actor.pk)
        record_change(actor=actor,resource="pm.labor_share.action.count_share",action="policy.write",target=batch)
        return Response(status=204)


class CountShareSave(CountShareReview):
    """确认本次已预览的个人成本分摊。"""
    save = True
