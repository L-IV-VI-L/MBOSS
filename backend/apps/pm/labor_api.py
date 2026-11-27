"""以确认实播的完整项目集分摊人员成本，在工作台逐项目呈现已采用的版本。"""
from calendar import monthrange
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.urls import path

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.services.policy import PolicyDenied
from .allocation_models import LaborAllocation, LaborAllocationBatch
from .labor_declaration import COUNT_WRITE, LABOR_WRITE
from .count_share_api import CountShareReview, CountShareSave
from .models import ConfirmationStatus, LiveParticipant, Project
from .services.allocations import (
    confirm_labor_allocation_batch, labor_cost_needs_review, record_labor_allocation_batch, suggest_labor_allocation,
)
from .services.count_shares import labor_basis_changed
from .services.live_fact_versions import with_current_live_participants


def source_versions(cost, name):
    """返回所采用来源的编号和版本；对应的明文字段获准后才读取。"""
    if name == "payroll":
        rows = cost.lines.exclude(payroll_record=None).values_list("payroll_record_id", "payroll_record__batch__revision_no")
    else:
        rows = cost.lines.exclude(social_input=None).values_list("social_input_id", "social_input__revision_no")
    return "、".join(f"#{pk} v{version}" for pk, version in rows.distinct())


class LaborShares(BusinessListView):
    resource_code = "pm.labor_share"
    writable_fields = LABOR_WRITE
    required_fields = ("cost_id",)

    def queryset(self):
        later = LaborAllocationBatch.objects.filter(batch_code=OuterRef("source__batch__batch_code"),
                                                   revision_no__gt=OuterRef("source__batch__revision_no"),
                                                   status_code=ConfirmationStatus.CONFIRMED)
        return LaborAllocation.objects.filter(project_id__isnull=False, source__batch__status_code=ConfirmationStatus.CONFIRMED
                                               ).filter(~Exists(later)).annotate(
            needs_review=labor_cost_needs_review("source__")
        ).select_related("source__employee_month_cost__employee", "source__batch", "project")

    def get(self, request):
        response = super().get(request)
        capability = self.policy.create_capabilities(self.resource_code, (*COUNT_WRITE,"department_ids"), action="count_share")
        fields = set(capability["create_fields"])
        response.data["count_share"] = set(COUNT_WRITE).issubset(fields)
        response.data["choose_departments"] = (response.data["count_share"] and request.user.is_superuser
                                               and "department_ids" in fields)
        return response

    def prepare_page(self, rows):
        # 项目名取现行档案，只为当前页查询有名称读权的项目。
        self.project_names = {}
        if rows:
            try:
                departments = self.policy.departments_with_access("pm.project", "view", plain_fields=("name",))
            except PolicyDenied:
                pass
            else:
                self.project_names = dict(Project.objects.filter(pk__in={r.project_id for r in rows},
                    department__in=departments).values_list("pk", "name"))
        checked = {}
        for row in rows:
            batch = row.source.batch
            if batch.pk not in checked:
                checked[batch.pk] = labor_basis_changed(batch)
            row.needs_review = row.needs_review or checked[batch.pk]

    def present(self, row):
        cost, batch = row.source.employee_month_cost, row.source.batch
        values = {"id": row.pk, "project_id": row.project_id, "period_month": batch.period_month,
                  "employee_name": cost.employee.full_name, "personnel_group_code": row.source.personnel_group_code,
                  "method_code": row.method_code, "allocated_amount": True, "cost_id": cost.pk,
                  "cost_version": cost.revision_no, "revision_no": batch.revision_no, "allocation_batch_id": batch.pk,
                  "numerator": row.numerator, "denominator": row.denominator, "payroll_versions": True, "social_versions": True,
                  "needs_review": row.needs_review}
        if row.project_id in self.project_names:
            values["project_name"] = self.project_names[row.project_id]
        return self.policy.project(self.resource_code, "view", row, values, plain_loaders={
            "allocated_amount": lambda r: r.allocated_amount,
            "payroll_versions": lambda r: source_versions(cost, "payroll"), "social_versions": lambda r: source_versions(cost, "social"),
        })

    def create(self, context, data):
        cost = related(context, "hr.employee_cost", EmployeeMonthCost.objects.filter(status_code=ConfirmationStatus.CONFIRMED),
                       pk=positive_id(data["cost_id"]))
        month = cost.period_month
        last = month.replace(day=monthrange(month.year, month.month)[1])
        facts = with_current_live_participants(LiveParticipant.objects.filter(
            employee_id=cost.employee_id, role_code="HOST", left_at__isnull=False, session__business_date__range=(month, last)))
        def current_projects():
            return sorted(set(facts.values_list("session__project_room__project_id", flat=True)))

        project_ids = current_projects()
        code = f"WB-LIVE-{month:%Y%m}-{cost.employee_id}"
        prior = None
        old_projects = set()
        if data.get("prior_batch_id") is not None:
            prior = LaborAllocationBatch.objects.filter(batch_code=code, pk=positive_id(data["prior_batch_id"])).first()
            if not prior:
                raise ValidationError("请核对被更正的分摊批次。")
            old_projects = set(prior.coverage_snapshot.get("suggestion_project_ids", ()))
        # 沿用分摊服务按项目、人员加锁的顺序。修订还须检查旧目的项目，不能越权移出成本。
        for pk in sorted(set(project_ids) | old_projects):
            project = related(context, "pm.project", Project.objects.select_for_update(), pk=pk)
            check_target(context, self.resource_code, project.department_id, data)
        Employee.objects.select_for_update().get(pk=cost.employee_id)
        if not project_ids or project_ids != current_projects():
            raise ValidationError("本月已确认实播项目为空或已变化，请复核后重试。")
        suggestion = suggest_labor_allocation(employee_month_cost_id=cost.pk, period_month=month, basis={
            "method_code": "LIVE_TIME", "date_from": month.isoformat(), "date_to": last.isoformat(),
            "project_ids": project_ids, "destination_project_ids": project_ids,
        })
        if suggestion["status"] != "READY":
            raise ValidationError("实播时长缺失或跨项目时段重叠，暂不能确认分摊。")
        source = {"employee_month_cost_id": cost.pk, "personnel_group_code": "HOST", "basis_note": "按全月确认的主播实播时长",
                  "destinations": [], "suggestion": {"basis": suggestion["basis"], "digest": suggestion["digest"]}}
        if data.get("remainder_project_id") is not None:
            remainder = positive_id(data["remainder_project_id"])
            if remainder not in project_ids:
                raise ValidationError("尾差承担项目须属于本次分摊。")
            source["rounding_remainder_line"] = project_ids.index(remainder) + 1
        actor = context.current_user().pk
        batch = record_labor_allocation_batch(batch_code=code, period_month=month, coverage_code="COMPANY",
                                              rule_version="WB-LIVE-TIME-V1", sources=[source], actor_id=actor,
                                              supersedes_id=prior.pk if prior else None, change_reason=data.get("change_reason"))
        if batch.rounding_difference:
            raise ValidationError("按分舍入产生尾差，请选择承担尾差的项目后再确认。")
        confirm_labor_allocation_batch(batch.pk, actor_id=actor)
        return LaborAllocation.objects.get(source__batch=batch, project_id=project_ids[0])


urlpatterns = [path("labor-shares/", LaborShares.as_view()),
    path("labor-shares/count-review/", CountShareReview.as_view()),
    path("labor-shares/count-confirm/", CountShareSave.as_view())]
