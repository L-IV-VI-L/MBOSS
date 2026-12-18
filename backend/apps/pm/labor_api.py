"""以确认实播的完整项目集分摊人员成本，在工作台逐项目呈现已采用的版本。"""
from django.db.models import Exists, OuterRef
from django.urls import path

from apps.rbac.api.business import projected_list
from apps.rbac.api.business import BusinessListView
from apps.hr.adopted_documents import SourceDocuments, cost_documents, doc, project_source
from apps.hr.services.employee_costs import get_employee_month_cost_amount
from apps.rbac.services.policy import PolicyDenied
from .allocation_models import LaborAllocation, LaborAllocationBatch
from .labor_declaration import COUNT_WRITE, LABOR_WRITE, MANAGEMENT_WRITE
from .management_share_api import ManagementShare
from .multirole_share_api import MultiRoleShare
from .count_share_api import CountShareReview, CountShareSave
from .live_share_api import LiveShareReview, LiveShareSave, process_host_share
from .models import ConfirmationStatus, Project
from .services.allocations import labor_cost_needs_review
from .services.count_shares import labor_basis_changed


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

    @projected_list
    def get(self, request):
        response = super().get(request)
        capability = self.policy.create_capabilities(self.resource_code, (*COUNT_WRITE,"department_ids"), action="count_share")
        fields = set(capability["create_fields"])
        response.data["count_share"] = set(COUNT_WRITE).issubset(fields)
        management = self.policy.create_capabilities(self.resource_code, MANAGEMENT_WRITE, action='manage_share')
        response.data['manage_share'] = set(MANAGEMENT_WRITE).issubset(management['create_fields'])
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
        batch = process_host_share(context, data, legacy=True)
        return LaborAllocation.objects.filter(source__batch=batch, project_id__isnull=False).order_by("project_id").first()



class LaborDocuments(SourceDocuments, LaborShares):
    source_fields = ("cost_id", "allocation_batch_id", "payroll_versions", "social_versions")

    @staticmethod
    def documents(policy, row, field):
        cost, batch = row.source.employee_month_cost, row.source.batch
        if field == "allocation_batch_id":
            values = project_source(policy, "pm.labor_share", row, {"period_month": batch.period_month,
                "revision_no": batch.revision_no, "allocated_amount": row.allocated_amount})
            return [doc("项目人工分摊", values)]
        values = project_source(policy, "hr.employee_cost", cost, {"period_month": cost.period_month,
            "revision_no": cost.revision_no, "cost_amount": True}, {"cost_amount": get_employee_month_cost_amount})
        if field == "cost_id":
            return [doc("人员月成本", values)] if values else []
        source = "payroll_record_ids" if field == "payroll_versions" else "social_input_id"
        if policy.read_fields("hr.employee_cost", "view", cost).get(source) != "PLAIN":
            return []
        return cost_documents(policy, cost, field)


urlpatterns = [path("labor-shares/", LaborShares.as_view()),
    path("labor-shares/<int:pk>/sources/<slug:field>/", LaborDocuments.as_view()),
    path("labor-shares/live-review/", LiveShareReview.as_view()),
    path("labor-shares/live-confirm/", LiveShareSave.as_view()),
    path("labor-shares/count-review/", CountShareReview.as_view()),
    path("labor-shares/count-confirm/", CountShareSave.as_view()),
    *(path(f'labor-shares/multi-{operation}/',MultiRoleShare.as_view(operation=operation))
      for operation in ('basis','preview','confirm','history')),
    *(path(f'labor-shares/management-{operation}/',ManagementShare.as_view(operation=operation))
      for operation in ('history','review','confirm'))]
