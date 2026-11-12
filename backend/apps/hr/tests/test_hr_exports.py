"""核对绩效采用与复核状态、成本范围和明确的历史交付。"""

import csv
import re
from base64 import b64encode
from datetime import date, datetime
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Assignment, RecordStatus
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employee_costs import confirm_employee_month_cost, prepare_employee_month_cost
from apps.hr.services.employment import AssignmentDetails, hire_employee, transfer_assignment
from apps.hr.services.hr_exports import (
    export_employee_month_costs_csv, export_performance_results_csv, get_employee_costs_export_status,
    get_performance_results_export_status, list_employee_cost_export_departments,
)
from apps.hr.services.payroll import confirm_payroll_gross, create_payroll_batch, prepare_payroll
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.performance import confirm_member_plan, create_plan, create_plan_version
from apps.hr.services.performance_inputs import record_performance_input
from apps.hr.services.performance_results import calculate_performance_result, confirm_performance_result
from apps.hr.services.special_events import confirm_special_event, record_special_event
from apps.org.models import Department
from apps.pm.models import Client, MonthlyMetric, Project, ProjectVersion
from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric, record_project_member


MONTH = date(2026, 11, 1)
END = date(2026, 12, 1)
HIRED_ON = date(2026, 10, 1)


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="export-test", MBOSS_PAYROLL_KEYS={"export-test": b64encode(b"z" * 32).decode()})
class HrExportsTests(TestCase):
    def setUp(self):
        self.department = Department.objects.create(code="OPS", name="历史部门甲")
        self.other_department = Department.objects.create(code="NEW", name="历史部门乙")
        self.job = self._employee("000723")

    def _employee(self, employee_no):
        return hire_employee(full_name="交接测试人员", employee_no=employee_no, hired_on=HIRED_ON,
                             assignment=AssignmentDetails(self.department.pk, "运营", Assignment.EmploymentType.REGULAR))

    def _event(self, *, job=None, source="export-event", amount="25", previous=None):
        return record_special_event(
            event_type_code="MANUAL", period_month=MONTH, occurred_on=MONTH, beneficiary_employment_id=(job or self.job).pk,
            source_system_code="MANUAL", source_record_key=source, source_version_key="v2" if previous else "v1",
            source_reference="专项已核对", manual_amount=amount,
            supersedes_id=previous.pk if previous else None, correction_reason="专项来源已更正" if previous else None,
        )

    def _batch(self, previous=None):
        return create_payroll_batch(batch_code="HR-EXPORTS-202611", period_month=MONTH, business_period_start=MONTH,
                                    business_period_end=END, supersedes_id=previous.pk if previous else None,
                                    change_reason="核对新归属" if previous else "")

    def _attendance(self):
        wage = record_wage_standard(
            employee_id=self.job.employee_id, employment_id=self.job.pk, valid_from=HIRED_ON,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": "1000.00", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key="exports-wage", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        return confirm_attendance_month(record_attendance_month(
            employee_id=self.job.employee_id, employment_id=self.job.pk, period_month=MONTH,
            source=AttendanceSource("MANUAL", "exports-attendance", "1"), unit_code="DAY", required_units="20", credited_units="20",
        ).pk)

    def _read(self, payload):
        self.assertTrue(payload.startswith(b"\xef\xbb\xbf"))
        self.assertTrue(payload.endswith(b"\r\n"))
        return list(csv.DictReader(StringIO(payload.decode("utf-8-sig"), newline="")))

    def _check_export_http(self, base, *, allowed, invalid):
        # 允许当前测试库模拟隔离服务，同时实测运行开关和回环限制。
        configured_name = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured_name))):
            for scope, filename, contents in allowed:
                with self.subTest(scope=scope):
                    status = self.client.get(base + "/", scope)
                    self.assertEqual(status.status_code, 200)
                    self.assertIn("no-store", status["Cache-Control"])
                    self.assertTrue(status.json()["can_export"])
                    self.assertNotIn("net_amount", status.json())
                    self.assertNotIn("cost_amount", status.json())
                    downloaded = self.client.get(base + ".csv", scope)
                    self.assertEqual(downloaded.status_code, 200)
                    self.assertIn("no-store", downloaded["Cache-Control"])
                    self.assertEqual(downloaded["Content-Type"], "text/csv; charset=utf-8")
                    self.assertEqual(downloaded["Content-Disposition"], f'attachment; filename="{filename}"')
                    self.assertEqual(downloaded.content, contents)
            for scope in invalid:
                for suffix in ("/", ".csv"):
                    with self.subTest(scope=scope, suffix=suffix):
                        rejected = self.client.get(base + suffix, scope)
                        self.assertEqual(rejected.status_code, 400)
                        self.assertNotIn("Content-Disposition", rejected)
            scope = allowed[0][0]
            for suffix in ("/", ".csv"):
                self.assertEqual(self.client.get(base + suffix, scope, REMOTE_ADDR="192.0.2.12").status_code, 404)
                with override_settings(MBOSS_BUSINESS_PREVIEW=False):
                    self.assertEqual(self.client.get(base + suffix, scope).status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_not_an_isolated_test_database"):
            for suffix in ("/", ".csv"):
                self.assertEqual(self.client.get(base + suffix, scope).status_code, 404)

    @override_settings(ROOT_URLCONF="apps.pm.tests.business_browser_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_performance_csv_http_validates_month_and_explicit_confirmed_result(self):
        event = confirm_special_event(self._event().pk)
        result = confirm_performance_result(calculate_performance_result(special_event_id=event.pk).pk)
        draft_event = confirm_special_event(self._event(source="export-draft").pk)
        draft = calculate_performance_result(special_event_id=draft_event.pk)
        self._check_export_http("/api/preview/performance-results/export", allowed=[
            ({"period_month": MONTH}, "performance-results-2026-11.csv", export_performance_results_csv(period_month=MONTH)),
            ({"period_month": MONTH, "result_id": result.pk}, f"performance-results-2026-11-result-{result.pk}.csv",
             export_performance_results_csv(period_month=MONTH, result_id=result.pk)),
        ], invalid=[
            {"period_month": MONTH, "result_id": draft.pk},
            {"period_month": END, "result_id": result.pk},
            {"period_month": "2026-11-02"},
        ])

    @override_settings(ROOT_URLCONF="apps.pm.tests.business_browser_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_cost_csv_http_requires_one_confirmed_cost_scope(self):
        payroll = confirm_payroll_gross(prepare_payroll(
            batch_id=self._batch().pk, employment_id=self.job.pk, attendance_id=self._attendance().pk,
        ).pk)
        social = confirm_social_input(record_social_input(
            employee_id=self.job.employee_id, period_month=MONTH, source_system_code="FINANCE", source_record_key="export-http-social",
            source_version_key="1", personal_amount="0", employer_amount="100",
        ).pk)
        cost = confirm_employee_month_cost(prepare_employee_month_cost(
            employee_id=self.job.employee_id, period_month=MONTH, payroll_record_ids=[payroll.pk], social_input_id=social.pk,
        ).pk)
        self._check_export_http("/api/preview/employee-costs/export", allowed=[
            ({"period_month": MONTH, "department_id": self.department.pk}, f"employee-costs-2026-11-department-{self.department.pk}.csv",
             export_employee_month_costs_csv(period_month=MONTH, department_id=self.department.pk)),
            ({"period_month": MONTH, "cost_id": cost.pk}, f"employee-costs-2026-11-cost-{cost.pk}.csv",
             export_employee_month_costs_csv(period_month=MONTH, cost_id=cost.pk)),
        ], invalid=[
            {"period_month": MONTH},
            {"period_month": MONTH, "department_id": self.department.pk, "cost_id": cost.pk},
            {"period_month": END, "cost_id": cost.pk},
        ])

    def test_performance_reconciles_frozen_wage_adoption_and_exact_historical_revision(self):
        event = confirm_special_event(self._event().pk)
        draft = calculate_performance_result(special_event_id=event.pk)
        self.assertFalse(get_performance_results_export_status(period_month=MONTH)["can_export"])
        with self.assertRaisesMessage(ValidationError, "没有已确认的绩效结果"):
            export_performance_results_csv(period_month=MONTH, result_id=draft.pk)
        original = confirm_performance_result(draft.pk)
        payroll = prepare_payroll(batch_id=self._batch().pk, employment_id=self.job.pk, attendance_id=self._attendance().pk,
                                  performance_ids=[original.pk])
        self.assertEqual(self._read(export_performance_results_csv(period_month=MONTH))[0]["payroll_adoption_code"], "NOT_ADOPTED")
        confirm_payroll_gross(payroll.pk)
        original_fields = self._read(export_performance_results_csv(period_month=MONTH))[0]
        self.assertEqual(original_fields, {
            "performance_item_id": str(original.pk), "revision_no": "1", "period_month": "2026-11-01",
            "employee_id": str(self.job.employee_id), "employment_id": str(self.job.pk), "employee_no": "000723",
            "category_code": "MANUAL", "member_plan_id": "", "plan_version_id": "", "performance_input_id": "",
            "special_event_id": str(event.pk), "net_amount": "25.00", "version_state_code": "CURRENT", "payroll_adoption_code": "ADOPTED",
        })
        corrected_event = self._event(amount="30", previous=event)
        self.assertEqual(self._read(export_performance_results_csv(period_month=MONTH)), [original_fields])
        confirm_special_event(corrected_event.pk)
        self.assertEqual(get_performance_results_export_status(period_month=MONTH)["needs_review_count"], 1)
        pending = self._read(export_performance_results_csv(period_month=MONTH))[0]
        self.assertEqual(pending, original_fields | {"version_state_code": "NEEDS_REVIEW"})
        draft_v2 = calculate_performance_result(special_event_id=corrected_event.pk, supersedes_id=original.pk, correction_reason="专项更正")
        self.assertEqual(self._read(export_performance_results_csv(period_month=MONTH)), [pending])
        newer = confirm_performance_result(draft_v2.pk)
        current = self._read(export_performance_results_csv(period_month=MONTH))[0]
        self.assertEqual((current["performance_item_id"], current["net_amount"], current["version_state_code"], current["payroll_adoption_code"]),
                         (str(newer.pk), "30.00", "CURRENT", "NOT_ADOPTED"))
        historic = self._read(export_performance_results_csv(period_month=MONTH, result_id=original.pk))
        self.assertEqual(historic, [original_fields | {"version_state_code": "HISTORICAL"}])
        self.assertEqual(get_performance_results_export_status(period_month=MONTH, result_id=original.pk)["historical_count"], 1)
        with self.assertRaises(ValidationError):
            export_performance_results_csv(period_month=END, result_id=original.pk)

    def test_invalidated_brand_month_marks_only_affected_confirmed_performance_for_review(self):
        client = Client.objects.create(
            client_code="C2026110001", code_month=MONTH, sequence_no=1, name="导出品牌客户",
            create_request_key="export-client", create_request_fingerprint="a" * 64,
        )
        project = Project.objects.create(
            client=client, department=self.department, starts_on=MONTH, project_code="P2026110001", code_month=MONTH, sequence_no=1,
            name="导出测试品牌", create_request_key="export-project", create_request_fingerprint="b" * 64,
        )
        version = ProjectVersion.objects.create(
            project=project, revision_no=1, effective_from_at=datetime(2026, 11, 1, tzinfo=timezone.get_default_timezone()),
            department=self.department, department_name_snapshot=self.department.name, project_name_snapshot=project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        metric = confirm_monthly_metric(record_monthly_metric(
            project_id=project.pk, project_version_id=version.pk, period_month=MONTH, source_system_code="PM",
            source_record_key="export-gmv", source_version_key="v1", source_line_key="ROOT", live_duration_seconds=3600,
            input_manifest={}, total_gmv="55.00",
        ).pk)
        member = record_project_member(project_id=project.pk, employee_id=self.job.employee_id, role_code="MANAGER", valid_from=MONTH)
        plan = create_plan(plan_code="EXPORT_GMV", name="按品牌月汇总核对")
        plan_version = create_plan_version(
            plan_id=plan.pk, valid_from=MONTH, input_schema=[{"code": "project_gmv", "unit_code": "CNY", "value_type": "DECIMAL"}],
            parameter_values=[], expression={"kind": "input", "code": "project_gmv"},
        )
        binding = confirm_member_plan(version_id=plan_version.pk, scope_code="PROJECT", scope_id=project.pk, role_code="MANAGER",
                                      valid_from=MONTH, samples=[{"inputs": {"project_gmv": "55"}, "expected": "55"}])
        source = record_performance_input(
            input_key="export-gmv", period_month=MONTH, business_period_start=MONTH, business_period_end=END,
            employee_id=self.job.employee_id, employment_id=self.job.pk, member_plan_id=binding.pk, plan_version_id=plan_version.pk,
            member_id=member.pk, monthly_metric_id=metric.pk, source_system_code="PM", source_record_key="export-perf-gmv",
            source_version_key="v1", confirm=True,
        )
        result = confirm_performance_result(calculate_performance_result(performance_input_id=source.pk).pk)
        unaffected = confirm_performance_result(calculate_performance_result(special_event_id=confirm_special_event(self._event().pk).pk).pk)
        MonthlyMetric.objects.filter(pk=metric.pk).update(no_live_invalidated_at=timezone.now())
        rows = {row["performance_item_id"]: row for row in self._read(export_performance_results_csv(period_month=MONTH))}
        self.assertEqual(rows[str(result.pk)]["version_state_code"], "NEEDS_REVIEW")
        self.assertEqual(rows[str(result.pk)]["net_amount"], "55.00")
        self.assertEqual(rows[str(result.pk)]["performance_input_id"], str(source.pk))
        self.assertEqual(rows[str(unaffected.pk)]["version_state_code"], "CURRENT")
        self.assertEqual(get_performance_results_export_status(period_month=MONTH)["needs_review_count"], 1)

    def test_performance_csv_protects_employee_text_and_keeps_signed_net_amount(self):
        employee_no = '\ufeff\t＝SUM(1,2),"测试"\r\n@NEXT'
        job = self._employee(employee_no)
        event = confirm_special_event(self._event(job=job, source="formula-test", amount="-12.34").pk)
        confirm_performance_result(calculate_performance_result(special_event_id=event.pk).pk)
        rows = self._read(export_performance_results_csv(period_month=MONTH))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["employee_no"], "'" + employee_no)
        self.assertEqual(rows[0]["net_amount"], "-12.34")

    def test_cost_department_scope_uses_only_latest_confirmed_and_keeps_exact_history(self):
        batch = self._batch()
        attendance = self._attendance()
        payroll = confirm_payroll_gross(prepare_payroll(batch_id=batch.pk, employment_id=self.job.pk, attendance_id=attendance.pk).pk)
        social = confirm_social_input(record_social_input(
            employee_id=self.job.employee_id, period_month=MONTH, source_system_code="FINANCE", source_record_key="exports-social",
            source_version_key="1", personal_amount="100.00", employer_amount="200.00",
        ).pk)
        first = confirm_employee_month_cost(prepare_employee_month_cost(
            employee_id=self.job.employee_id, period_month=MONTH, payroll_record_ids=[payroll.pk], social_input_id=social.pk,
        ).pk)
        first_data = self._read(export_employee_month_costs_csv(period_month=MONTH, department_id=self.department.pk))[0]
        self.assertEqual(first_data, {
            "employee_month_cost_id": str(first.pk), "revision_no": "1", "period_month": "2026-11-01",
            "employee_id": str(self.job.employee_id), "department_id": str(self.department.pk), "cost_basis_code": first.cost_basis_code,
            "currency_code": "CNY", "cost_amount": "1200.00", "version_state_code": "CURRENT",
        })
        transfer_assignment(employment_id=self.job.pk, effective_on=MONTH,
                            assignment=AssignmentDetails(self.other_department.pk, "运营", Assignment.EmploymentType.REGULAR))
        revised_batch = self._batch(previous=batch)
        revised_payroll = confirm_payroll_gross(prepare_payroll(
            batch_id=revised_batch.pk, employment_id=self.job.pk, attendance_id=attendance.pk,
        ).pk)
        draft = prepare_employee_month_cost(employee_id=self.job.employee_id, period_month=MONTH, payroll_record_ids=[revised_payroll.pk],
                                            social_input_id=social.pk, supersedes_id=first.pk, correction_reason="按修订应发确认归属")
        self.assertEqual(list_employee_cost_export_departments(MONTH), [{"id": self.department.pk, "label": self.department.name}])
        with self.assertRaisesMessage(ValidationError, "没有已确认的人员成本"):
            export_employee_month_costs_csv(period_month=MONTH, cost_id=draft.pk)
        second = confirm_employee_month_cost(draft.pk)
        self.assertEqual(list_employee_cost_export_departments(MONTH), [{"id": self.other_department.pk, "label": self.other_department.name}])
        self.assertFalse(get_employee_costs_export_status(period_month=MONTH, department_id=self.department.pk)["can_export"])
        with self.assertRaisesMessage(ValidationError, "没有已确认的人员成本"):
            export_employee_month_costs_csv(period_month=MONTH, department_id=self.department.pk)
        latest_data = self._read(export_employee_month_costs_csv(period_month=MONTH, department_id=self.other_department.pk))[0]
        self.assertEqual((latest_data["employee_month_cost_id"], latest_data["department_id"], latest_data["revision_no"]),
                         (str(second.pk), str(self.other_department.pk), "2"))
        self.assertEqual(self._read(export_employee_month_costs_csv(period_month=MONTH, cost_id=first.pk)),
                         [first_data | {"version_state_code": "HISTORICAL"}])
        self.assertEqual(get_employee_costs_export_status(period_month=MONTH, cost_id=first.pk)["historical_count"], 1)
        with self.assertRaisesMessage(ValidationError, "一个明确成本版本"):
            export_employee_month_costs_csv(period_month=MONTH, department_id=self.department.pk, cost_id=first.pk)
        with self.assertRaises(ValidationError):
            export_employee_month_costs_csv(period_month=END, cost_id=first.pk)

        EmployeeMonthCost.objects.filter(pk=second.pk).update(amount_ciphertext=b"corrupt")
        self.assertTrue(get_employee_costs_export_status(period_month=MONTH, cost_id=second.pk)["can_export"])
        with self.assertRaisesMessage(ValidationError, "无法安全处理"):
            export_employee_month_costs_csv(period_month=MONTH, cost_id=second.pk)
