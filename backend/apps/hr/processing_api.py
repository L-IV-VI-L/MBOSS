"""正式工作台工资和人员成本。每次写入在权限控制事务内重查记录及关联归属。"""
from functools import cache

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.urls import path

from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from .employee_cost_models import EmployeeMonthCost
from .adopted_documents import SourceDocuments, cost_documents, payroll_documents
from .models import Assignment, RecordStatus
from .attendance_api import query_month
from .manual_adjustment_declaration import RESOURCE as PERFORMANCE_SOURCE
from .payroll_models import PayrollAdjustment, PayrollLine
from apps.pm.models import Project
from .pay_period_api import PayPeriodAssignments
from .payroll_models import PayrollRecord
from .payroll_workspace import ATTENDANCE, COST, PAY, RUN, PayrollWorkspaceStage, filter_context
from .processing_declaration import COST_CREATE, RUN_COMMANDS, RUN_CREATE
from .services.employee_costs import confirm_employee_month_cost, get_employee_month_cost_amount, prepare_employee_month_cost
from .services.payroll import confirm_payroll_gross, confirm_payroll_net, payroll_amounts, tax_feedback_amount
from .services.wage_entries import require_adoption
from .services.manual_adjustments import current_results, candidate_departments
from .services.performance_inputs import performance_sources_need_review
from .services.performance_results import get_performance_item_amounts
from .services.payroll_versions import effective_payroll_records
from .services.payroll_processing import (
    enter_tax, latest_social, latest_tax, payroll_assignments, source_ids, trial_for_assignment, whole_month, workbench_batch_code,
)


def joined_ids(values):
    return "、".join(str(value) for value in values if value is not None)


def runs():
    return PayrollRecord.objects.filter(employment__isnull=False).exclude(status_code=RecordStatus.VOID).select_related(
        "employment", "employee", "batch", "assignment")


class WorkspacePagination(APIPagination):
    """从工资月工作区进入台账时，部门按原单的历史归属过滤。"""
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month", "workspace_department")


class PayrollRuns(BusinessListView):
    resource_code = "hr.payroll_run"
    writable_fields = RUN_CREATE
    required_fields = ("assignment_id", "period_month")
    pagination_class = WorkspacePagination

    def queryset(self):
        return filter_context(self.policy, self.resource_code, runs(), self.request.query_params)

    def prepare_page(self, rows):
        from .attendance_models import AttendanceMonth
        keys = {r.attendance_month_id for r in rows if r.attendance_month_id and
                self.policy.read_fields(self.resource_code, "view", r).get("attendance_id") == "PLAIN"}
        self.attendance_versions = {}
        if keys:
            try:
                allowed = self.policy.scope(ATTENDANCE, "view").filter(AttendanceMonth.objects.filter(pk__in=keys))
                for source in allowed:
                    version = self.policy.project(ATTENDANCE, "view", source, {"revision_no": source.revision_no})
                    if type(version.get("revision_no")) is int:
                        self.attendance_versions[source.pk] = version["revision_no"]
            except PolicyDenied:
                pass

    def present(self, row):
        # 明文获准后才解密；采用编号和记录日期也由各自字段独立裁剪。
        values = {
            "id": row.pk, "period_month": row.batch.period_month, "assignment_id": row.assignment_id,
            "employee_name": row.employee_name_snapshot, "department_name": row.department_name_snapshot,
            "batch_code": row.batch.batch_code, "batch_revision": row.batch.revision_no, "status_code": row.status_code,
            "gross_confirmed_at": row.gross_confirmed_at, "confirmed_at": row.confirmed_at, "attendance_id": row.attendance_month_id,
            "gross_amount": "待核", "net_amount": "待核" if row.confirmed_at else None, "wage_sources": True,
            "social_input_id": row.social_input_id, "tax_input_id": row.adopted_tax_id, "tax_amount": "***",
            "performance_ids": True, "adjustment_ids": True,
        }
        # 授权后才取反馈。同一行的编号与金额共用一个版本，确认实发后只展示实际采用的回执。
        @cache
        def tax_source():
            if row.confirmed_at:
                return row.adopted_tax
            return latest_tax(row) if row.gross_confirmed_at else None

        latest_pk = lambda current: current.pk if current else None
        detail = self.policy.project(self.resource_code, "view", row, values, plain_loaders={
            "gross_amount": lambda r: payroll_amounts(r).get("gross_amount") if r.amount_ciphertext else None,
            "net_amount": lambda r: payroll_amounts(r).get("net_amount") if r.confirmed_at else None,
            "wage_sources": lambda r: "、".join(f"#{pk} v{version}" for pk, version in r.lines.filter(
                wage_standard__isnull=False).values_list("wage_standard_id", "wage_standard__version_no").distinct()),
            "performance_ids": lambda r: joined_ids(r.lines.values_list("performance_item_id", flat=True)),
            "adjustment_ids": lambda r: joined_ids(r.lines.values_list("adjustment_id", flat=True)),
            "social_input_id": lambda r: r.social_input_id or latest_pk(latest_social(r)),
            "tax_input_id": lambda r: r.adopted_tax_id or latest_pk(tax_source()),
            "tax_amount": lambda r: tax_feedback_amount(tax_source()),
        })
        # 只用已获明文的状态决定按钮，隐藏字段不能借操作可用性被推断。
        states = self.policy.read_fields(self.resource_code, "view", row)
        version = getattr(self, "attendance_versions", {}).get(detail.get("attendance_id"))
        if version is not None:
            detail["source_revisions"] = {"attendance_id": version}
        def available(action):
            if action == "revise":
                return states.get("batch_code") == "PLAIN" and row.batch.batch_code.startswith("WB-")
            if states.get("gross_confirmed_at") != "PLAIN" or states.get("confirmed_at") != "PLAIN":
                return False
            if action == "confirm_gross":
                return row.gross_confirmed_at is None
            return row.gross_confirmed_at is not None and row.confirmed_at is None
        detail.update(command_projection(self.policy, self.resource_code, row, RUN_COMMANDS, available=available))
        return detail

    def create(self, context, data):
        assignment = related(context, "hr.employee", Assignment.objects.filter(status_code=RecordStatus.CONFIRMED),
                             pk=positive_id(data["assignment_id"]))
        check_target(context, self.resource_code, assignment.department_id, data)
        month = whole_month(data["period_month"])
        require_adoption(context, source_ids(data.get("adjustment_ids", [])), assignment.employment_id, month)
        result = trial_for_assignment(assignment, month, data, context.current_user().pk)
        if result.department_id != assignment.department_id:
            raise PolicyDenied()
        if result.assignment_id != assignment.pk:
            raise ValidationError("试算结果的任职与所选任职不一致，请核对任职变更和原工资记录。")
        return result


class PayrollAssignments(PayPeriodAssignments):
    """可选择该工资月任职的经办人须能填写工资试算的两个必填项。"""
    resource_code = PayrollRuns.resource_code
    required_fields = PayrollRuns.required_fields


class PayrollPerformancePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "assignment_id", "period_month")


class PayrollPerformanceChoices(ResourceAPIView):
    """按工资任用、月份及原绩效权限筛选候选，采用时仍走工资试算原有校验。"""

    resource_code = PayrollRuns.resource_code
    action_map = {"get": "create"}

    @report_snapshot()
    def get(self, request, pk=None):
        allowed = PayrollPerformancePagination.allowed_query_params if pk is None else APIPagination.allowed_query_params
        validate_query(request, allowed)
        policy = self.policy
        policy.require_action(PERFORMANCE_SOURCE, "view")
        if pk is None:
            month = query_month(request.query_params.get("period_month"))
            raw = request.query_params.get("assignment_id", "")
            if not raw.isascii() or not raw.isdecimal() or len(raw) > 19:
                raise ValidationError("请选择计薪任职。")
            policy.require_query_fields("hr.employee", "view", ("hired_on", "left_on", "effective_on"))
            assignment = related(policy, "hr.employee", payroll_assignments(month), pk=positive_id(int(raw)))
            check_target(policy, self.resource_code, assignment.department_id, dict.fromkeys(
                ("assignment_id", "period_month", "performance_ids")))
        else:
            record = policy.scope(self.resource_code, "revise").filter(runs()).filter(pk=pk).first()
            if not record or "performance_ids" not in policy.object_write_fields(
                    self.resource_code, "revise", record, ("performance_ids",)):
                raise PolicyDenied()
            month, assignment = record.batch.period_month, record.assignment
            if assignment is None:
                raise PolicyDenied()
            policy.require_object("hr.employee", "view", assignment)
        job = assignment.employment
        other_batches = PayrollRecord.objects.filter(employment=job).exclude(batch__batch_code=workbench_batch_code(job, month))
        used = PayrollLine.objects.filter(
            payroll_record_id__in=effective_payroll_records("gross", other_batches),
            performance_item__item_key=OuterRef("item_key"),
        )
        rows = list(current_results().filter(employment=job, period_month=month)
                    .filter(~Exists(used), ~performance_sources_need_review("performance_input_id"))
                    .filter(plan_version__role_merge_policy__isnull=True)
                    .select_related("member_plan__project", "member_plan__project_room").order_by("category_code", "pk"))
        departments = candidate_departments(rows, month)
        candidates = []
        for item in rows:
            target = PayrollAdjustment(manual_result=item, employment_id=item.employment_id,
                                       manual_department_id=departments[item.employment_id])
            try:
                policy.require_object(PERFORMANCE_SOURCE, "view", target)
            except PolicyDenied:
                continue
            readable = policy.read_fields(PERFORMANCE_SOURCE, "view", target)
            if readable.get("result_id") == "PLAIN" and readable.get("business_month") == "PLAIN":
                candidates.append((item, target))
        pagination = PayrollPerformancePagination()
        page = pagination.paginate_queryset(candidates, request)
        projects = {}
        # 房间岗位的项目从项目房间取，管理岗位直接取项目；二者都按项目权限展示名称。
        def project_id(item):
            binding = item.member_plan
            if binding is None:
                return None
            return binding.project_room.project_id if binding.project_room_id else binding.project_id

        project_ids = {pid for item, _ in page if (pid := project_id(item))}
        if project_ids:
            try:
                for p in policy.scope("pm.project", "view").filter(Project.objects.filter(pk__in=project_ids)):
                    label = policy.project("pm.project", "view", p, {"name": p.name}).get("name")
                    if label and label != "***":
                        projects[p.pk] = label
            except PolicyDenied:
                pass
        options = []
        for item, target in page:
            values = policy.project(PERFORMANCE_SOURCE, "view", target, {
                "result_id": item.pk, "result_kind": item.get_category_code_display(),
                "result_version": item.revision_no, "original_amount": True,
            }, plain_loaders={"original_amount": lambda _, result=item: format(get_performance_item_amounts(result).net_amount, ".2f")})
            if project_id(item) in projects:
                values["project_name"] = projects[project_id(item)]
            options.append(values)
        response = pagination.get_paginated_response(options)
        response["Cache-Control"] = "private, no-store"
        return response


class PayrollCommand(RowCommand):
    resource_code = "hr.payroll_run"
    specs = RUN_COMMANDS

    def get_queryset(self):
        return runs()

    def apply(self, context, row, data):
        actor = context.current_user().pk
        if self.action == "confirm_gross":
            return confirm_payroll_gross(row.pk, actor_id=actor)
        if self.action == "register_tax":
            return enter_tax(row, data, actor)
        if self.action == "confirm_net":
            social = latest_social(row)
            tax = latest_tax(row)
            if not social or not tax or (social.pk, tax.pk) != (
                positive_id(data["social_input_id"]), positive_id(data["tax_input_id"])
            ):
                raise ValidationError("请重新核对当前员工、计薪月及应发版本对应的社保和税额。")
            return confirm_payroll_net(row.pk, social_input_id=social.pk, tax_input_id=tax.pk, actor_id=actor)
        # 更正按原试算选项带出已采用绩效和奖扣；行操作受自身归属和授权限制。
        prior = payroll_amounts(row).get("request", [])
        if len(prior) >= 5:
            data.setdefault("performance_ids", prior[1])
            data.setdefault("adjustment_ids", prior[2])
            data.setdefault("performance_merge_basis", prior[4])
        require_adoption(context, source_ids(data.get("adjustment_ids", [])), row.employment_id, row.batch.period_month)
        return trial_for_assignment(row.assignment, row.batch.period_month, data, actor, prior=row)


COST_COMMANDS = {"confirm_cost": ((), ())}


class EmployeeCosts(BusinessListView):
    resource_code = "hr.employee_cost"
    writable_fields = COST_CREATE
    required_fields = ("payroll_record_ids", "social_input_id")
    pagination_class = WorkspacePagination

    def queryset(self):
        return filter_context(self.policy, self.resource_code, EmployeeMonthCost.objects.select_related("employee"),
                              self.request.query_params)

    def present(self, row):
        values = {"id": row.pk, "period_month": row.period_month, "revision_no": row.revision_no,
                  "employee_name": row.employee.full_name, "cost_amount": True, "status_code": row.status_code,
                  "incomplete_reason": row.incomplete_reason, "payroll_record_ids": True, "social_input_id": True}
        result = self.policy.project(self.resource_code, "view", row, values, plain_loaders={
            "cost_amount": get_employee_month_cost_amount,
            "payroll_record_ids": lambda r: joined_ids(r.lines.values_list("payroll_record_id", flat=True)),
            "social_input_id": lambda r: r.lines.filter(social_input__isnull=False).values_list("social_input_id", flat=True).first(),
        })
        result.update(command_projection(self.policy, self.resource_code, row, COST_COMMANDS,
                                         available=lambda _: result.get("status_code") == RecordStatus.DRAFT))
        return result

    def create(self, context, data):
        ids = source_ids(data["payroll_record_ids"])
        if not ids:
            raise ValidationError("请选择已确认应发来源。")
        rows = list(context.scope("hr.payroll_run", "view").filter(runs().filter(pk__in=ids)).order_by("pk"))
        if len(rows) != len(ids):
            raise PolicyDenied()
        first = rows[0]
        depts = {r.department_id for r in rows}
        check_target(context, self.resource_code, depts.pop() if len(depts) == 1 else None, data)
        social = latest_social(first)
        if social is None or social.pk != positive_id(data["social_input_id"]):
            raise ValidationError("请选择工资所属员工和月份的最新确认社保版本。")
        prior = data.get("prior_cost_id")
        if prior is not None:
            related(context, self.resource_code, self.queryset().filter(employee_id=first.employee_id, period_month=first.batch.period_month),
                    pk=positive_id(prior))
        return prepare_employee_month_cost(employee_id=first.employee_id, period_month=first.batch.period_month,
                                           payroll_record_ids=ids, social_input_id=social.pk, supersedes_id=prior,
                                           correction_reason=data.get("change_reason"), actor_id=context.current_user().pk)


class PayrollSources(SourceDocuments, PayrollRuns):
    source_fields = ("attendance_id", "wage_sources", "performance_ids", "adjustment_ids", "social_input_id", "tax_input_id")
    documents = staticmethod(payroll_documents)


class EmployeeCostSources(SourceDocuments, EmployeeCosts):
    source_fields = ("payroll_record_ids", "social_input_id")
    documents = staticmethod(cost_documents)


class CostCommand(RowCommand):
    resource_code = "hr.employee_cost"
    specs = COST_COMMANDS

    def get_queryset(self):
        return EmployeeMonthCost.objects.all()

    def apply(self, context, row, data):
        return confirm_employee_month_cost(row.pk, actor_id=context.current_user().pk)


urlpatterns = [
    path("payroll-runs/<int:pk>/sources/<slug:field>/", PayrollSources.as_view()),
    path("employee-costs/<int:pk>/sources/<slug:field>/", EmployeeCostSources.as_view()),
    path("payroll-workspace/attendance/", PayrollWorkspaceStage.as_view(resource_code=ATTENDANCE)),
    path("payroll-workspace/runs/", PayrollWorkspaceStage.as_view(resource_code=RUN)),
    path("payroll-workspace/results/", PayrollWorkspaceStage.as_view(resource_code=PAY)),
    path("payroll-workspace/costs/", PayrollWorkspaceStage.as_view(resource_code=COST)),
    path("payroll-runs/", PayrollRuns.as_view()),
    path("payroll-runs/assignments/", PayrollAssignments.as_view()),
    path("payroll-runs/performance-choices/", PayrollPerformanceChoices.as_view()),
    path("payroll-runs/<int:pk>/performance-choices/", PayrollPerformanceChoices.as_view(action_map={"get": "revise"})),
    path("employee-costs/", EmployeeCosts.as_view()),
]
for slug, handler in (("payroll-runs", PayrollCommand), ("employee-costs", CostCommand)):
    urlpatterns += [path(f"{slug}/<int:pk>/{action}/", handler.as_view(action_map={"post": action}))
                    for action in handler.specs]
