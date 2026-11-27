"""人工成本来源防重、明确尾差、加密金额及月结读取。"""

from base64 import b64encode
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee, RecordStatus
from apps.hr.services.payroll_crypto import open_payroll_payload, seal_payroll_payload
from apps.org.models import Department
from apps.pm.allocation_models import LaborAllocation
from apps.pm.models import Client, LiveParticipant, LiveRoom, LiveSession, Project, ProjectMember, ProjectRoom, ProjectVersion
from apps.pm.services.allocations import (
    confirm_labor_allocation_batch, get_confirmed_project_allocations, record_labor_allocation_batch, suggest_labor_allocation,
)


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test", MBOSS_PAYROLL_KEYS={"test": b64encode(b"a" * 32).decode()})
class LaborAllocationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.month = date(2026, 10, 1)
        cls.department = Department.objects.create(code="ops", name="运营")
        customer = Client.objects.create(
            client_code="C2026100001", code_month=cls.month, sequence_no=1, create_request_key="labor-customer",
            create_request_fingerprint="a" * 64, name="分摊样例客户",
        )
        cls.projects = [Project.objects.create(
            client=customer, project_code=f"P202610{number:04d}", code_month=cls.month, sequence_no=number,
            create_request_key=f"labor-project-{number}", create_request_fingerprint="b" * 64, name=f"分摊品牌{number}",
            department=cls.department, starts_on=cls.month,
        ) for number in (1, 2, 3)]
        cls.employee = Employee.objects.create(full_name="分摊样例人员")

    def _cost(self, amount, previous=None):
        revision = previous.revision_no + 1 if previous else 1
        encrypted, version = seal_payroll_payload(
            {"cost_amount": amount}, purpose="employee-month-cost",
            identity=[self.employee.pk, self.month.isoformat(), revision],
        )
        return EmployeeMonthCost.objects.create(
            employee=self.employee, department=self.department, period_month=self.month, revision_no=revision, supersedes=previous,
            cost_basis_code="TEST", input_manifest_digest="c" * 64, amount_ciphertext=encrypted, key_version=version,
            status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now(),
        )

    def _record(self, cost, lines, *, code="batch-a", remainder=None, supersedes=None):
        return record_labor_allocation_batch(
            batch_code=code, period_month=self.month, rule_version="approved-v1", coverage_code="COMPANY",
            sources=[{"employee_month_cost_id": cost.pk, "personnel_group_code": "HOST", "basis_note": "人工确认覆盖范围",
                      "destinations": lines, "rounding_remainder_line": remainder}],
            supersedes_id=supersedes.pk if supersedes else None, change_reason="明确尾差去向" if supersedes else None,
        )

    def test_rounding_remainder_is_retained_or_assigned_to_explicit_destination(self):
        cost = self._cost("0.01")
        lines = [{"project_id": project.pk, "numerator": "1", "denominator": "3"} for project in self.projects]
        original = confirm_labor_allocation_batch(self._record(cost, lines).pk)
        self.assertEqual((original.allocated_total, original.unallocated_total, original.rounding_difference),
                         (Decimal(0), Decimal(0), Decimal("0.01")))
        new = confirm_labor_allocation_batch(self._record(cost, lines, remainder=2, supersedes=original).pk)
        self.assertEqual((new.allocated_total, new.rounding_difference), (Decimal("0.01"), Decimal(0)))
        for index, project in enumerate(self.projects):
            rows = get_confirmed_project_allocations(batch_id=new.pk, project_id=project.pk, period_month=self.month)
            self.assertEqual(rows[0].allocated_amount, Decimal("0.01") if index == 1 else Decimal(0))
        with self.assertRaises(ValidationError):
            get_confirmed_project_allocations(batch_id=original.pk, project_id=self.projects[0].pk, period_month=self.month)

    def test_equal_count_can_adjust_several_cents_without_negative_project_cost(self):
        # 成本 0.03 元分给五个项目，四舍五入后要分别扣回两分钱。
        projects = list(self.projects)
        first = projects[0]
        for n in (4,5):
            projects.append(Project.objects.create(client=first.client, project_code=f"LB-TINY-{n}", code_month=self.month,
                sequence_no=n,create_request_key=f"tiny-{n}",create_request_fingerprint="c"*64,name=f"尾差项目{n}",
                department=self.department,starts_on=self.month))
        cost = self._cost("0.03")
        source = {"employee_month_cost_id":cost.pk,"personnel_group_code":"CONTENT","basis_note":"逐分指定",
            "destinations":[{"project_id":p.pk,"method_code":"PROJECT_COUNT","numerator":"1","denominator":"5"} for p in projects]}
        def save(lines):
            return record_labor_allocation_batch(batch_code="TINY",period_month=self.month,coverage_code="COMPANY",
                rule_version="SAMPLE",sources=[{**source,"rounding_cent_lines":lines}])
        for invalid in ([1], [1,1], [1,6]):
            with self.assertRaises(ValidationError):
                save(invalid)
        batch = confirm_labor_allocation_batch(save([2,4]).pk)
        rows = batch.sources.get().allocations.order_by("line_no")
        self.assertEqual([r.allocated_amount for r in rows],[Decimal("0.01"),0,Decimal("0.01"),0,Decimal("0.01")])

    def test_unallocated_and_global_employee_period_consumption_are_preserved(self):
        cost = self._cost("100.01")
        lines = [{"project_id": self.projects[0].pk, "allocated_amount": "45"}]
        batch = self._record(cost, lines)
        self.assertEqual(self._record(cost, lines).pk, batch.pk)
        confirm_labor_allocation_batch(batch.pk)
        source = batch.sources.get()
        remainder = source.allocations.get(destination_code=LaborAllocation.Destination.UNALLOCATED)
        self.assertEqual(remainder.allocated_amount, Decimal("55.01"))
        self.assertEqual(source.read_amounts()["source_amount"], Decimal("100.01"))
        self.assertNotIn(b"55.01", bytes(remainder.amount_ciphertext))
        duplicate = self._record(cost, [{"project_id": self.projects[1].pk, "allocated_amount": "10"}], code="batch-b")
        with self.assertRaises(ValidationError):
            confirm_labor_allocation_batch(duplicate.pk)
        self._cost("100.02", previous=cost)
        with self.assertRaises(ValidationError):
            get_confirmed_project_allocations(batch_id=batch.pk, project_id=self.projects[0].pk, period_month=self.month)

    def test_refuses_overallocation_zero_denominator_and_duplicate_destinations(self):
        cost = self._cost("100")
        project_id = self.projects[0].pk
        for lines in (
            [{"project_id": project_id, "allocated_amount": "101"}],
            [{"project_id": project_id, "numerator": "0", "denominator": "0"}],
            [{"project_id": project_id, "allocated_amount": "20"}, {"project_id": project_id, "allocated_amount": "30"}],
        ):
            with self.subTest(lines=lines), self.assertRaises(ValidationError):
                self._record(cost, lines)

    def _member(self, project, key, role):
        room = ProjectRoom.objects.create(
            project=project, room=LiveRoom.objects.create(room_code=key, name=key), valid_from=self.month,
            status_code="CONFIRMED", confirmed_at=timezone.now(),
        )
        return ProjectMember.objects.create(
            project=project, project_room=room, employee=self.employee, role_code=role, role_name_snapshot=role,
            valid_from=self.month, status_code="CONFIRMED", confirmed_at=timezone.now(),
        )

    def _live(self, project, key, start_hour, end_hour):
        member = self._member(project, key, "HOST")
        start = datetime(2026, 10, 4, start_hour, tzinfo=ZoneInfo("Asia/Shanghai"))
        end = start.replace(hour=end_hour)
        version, _ = ProjectVersion.objects.get_or_create(
            project=project, revision_no=1, defaults={
                "effective_from_at": start - timedelta(days=2), "department": self.department,
                "department_name_snapshot": self.department.name, "project_name_snapshot": project.name,
                "project_status_code": Project.Status.ONGOING, "recorded_at": timezone.now(),
            },
        )
        session = LiveSession.objects.create(
            project_room=member.project_room, project_version=version, session_key=key, business_date=start.date(),
            actual_start_at=start, actual_end_at=end, duration_seconds=(end_hour - start_hour) * 3600,
            status_code="CONFIRMED", confirmed_at=timezone.now(),
        )
        return LiveParticipant.objects.create(
            session=session, employee=self.employee, member=member, role_code="HOST", joined_at=start, left_at=end,
            duration_seconds=session.duration_seconds, status_code="CONFIRMED", confirmed_at=timezone.now(),
        )

    def _basis(self, method, **overrides):
        return {
            "method_code": method, "date_from": "2026-10-01", "date_to": "2026-10-31",
            "project_ids": [project.pk for project in self.projects[:2]],
            "destination_project_ids": [self.projects[0].pk], **overrides,
        }

    def _adopt(self, cost, suggestion, *, code):
        return record_labor_allocation_batch(
            batch_code=code, period_month=self.month, rule_version="confirmed-facts-v1", coverage_code="COMPANY",
            sources=[{"employee_month_cost_id": cost.pk, "personnel_group_code": "HOST", "basis_note": "复核所选事实",
                      "destinations": [], "suggestion": {"basis": suggestion["basis"], "digest": suggestion["digest"]}}],
        )

    def test_live_time_unions_same_project_keeps_denominator_and_rechecks_changed_facts(self):
        first, second = self.projects[:2]
        first_participant = self._live(first, "allocation-live-a", 9, 10)
        self._live(first, "allocation-live-a-repeat", 9, 10)
        self._live(second, "allocation-live-b", 11, 13)
        cost = self._cost("300.00")
        basis = self._basis("LIVE_TIME")
        params = {"employee_month_cost_id": cost.pk, "period_month": self.month, "basis": basis}
        suggestion = suggest_labor_allocation(**params)
        self.assertEqual((suggestion["status"], suggestion["total_weight"]), ("READY", "10800.000000"))
        batch = self._adopt(cost, suggestion, code="suggested-time")
        self.assertEqual((batch.allocated_total, batch.unallocated_total), (Decimal("100"), Decimal("200")))
        self.assertEqual(self._adopt(cost, suggestion, code="suggested-time").pk, batch.pk)
        saved = open_payroll_payload(batch.request_ciphertext, batch.key_version, purpose="pm-labor-batch",
                                     identity=[batch.batch_code, batch.revision_no])
        self.assertEqual(saved["suggestion_evidence"][0]["facts"][0][0], first_participant.pk)
        self.assertEqual(batch.coverage_snapshot["suggestion_project_ids"], [first.pk, second.pk])

        self._live(second, "allocation-live-b-overlap", 9, 10)
        with self.assertRaisesMessage(ValidationError, "所用事实已有变化"):
            confirm_labor_allocation_batch(batch.pk)
        with self.assertRaisesMessage(ValidationError, "所用事实已有变化"):
            self._adopt(cost, suggestion, code="stale-time")
        conflict = suggest_labor_allocation(**params)
        self.assertEqual((conflict["status"], conflict["destinations"]), ("OVERLAP", []))
        unallocated = confirm_labor_allocation_batch(self._adopt(cost, conflict, code="unresolved-time").pk)
        self.assertEqual((unallocated.allocated_total, unallocated.unallocated_total), (Decimal("0"), Decimal("300")))

    def test_project_count_preview_adoption_and_missing_project(self):
        first, second, third = self.projects
        self._member(first, "allocation-project-a", "PM")
        self._member(first, "allocation-project-a-repeat", "PM")
        self._member(second, "allocation-project-b", "PM")
        cost = self._cost("100.00")
        params = {"employee_month_cost_id": cost.pk, "period_month": self.month.isoformat(),
                  "basis": self._basis("PROJECT_COUNT", role_code="PM")}
        path = "/api/preview/labor-allocations/suggestion/"
        self.assertEqual(self.client.post(path, params, content_type="application/json").status_code, 404)
        with override_settings(ROOT_URLCONF="apps.pm.tests.allocation_preview_urls", MBOSS_BUSINESS_PREVIEW=True):
            response = self.client.post(path, params, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            suggestion = response.json()
            self.assertEqual(suggestion["total_weight"], "2")
            self.assertEqual(suggestion["destinations"][0]["numerator"], "1")
            source = {"employee_month_cost_id": cost.pk, "personnel_group_code": "PM", "basis_note": "已核对负责范围",
                      "destinations": [], "suggestion": {"basis": suggestion["basis"], "digest": suggestion["digest"]}}
            payload = {"batch_code": "suggested-count", "period_month": self.month.isoformat(), "rule_version": "approved",
                       "coverage_code": "COMPANY", "sources": [source]}
            draft = self.client.post("/api/preview/labor-allocations/", payload, content_type="application/json")
            self.assertEqual(draft.status_code, 201)
            self.assertEqual((draft.json()["allocated_total"], draft.json()["unallocated_total"]), ("50.00", "50.00"))
            confirm_url = f"/api/preview/labor-allocations/{draft.json()['id']}/confirm/"
            self.assertEqual(self.client.post(confirm_url, {}, content_type="application/json").status_code, 200)
            self.assertEqual(self.client.post(path, params | {"basis": params["basis"] | {
                "destination_project_ids": [third.pk],
            }}, content_type="application/json").status_code, 400)
        missing = suggest_labor_allocation(
            employee_month_cost_id=cost.pk, period_month=self.month,
            basis=self._basis("PROJECT_COUNT", role_code="PM", project_ids=[first.pk, second.pk, third.pk]),
        )
        self.assertEqual((missing["status"], missing["missing_project_ids"]), ("MISSING", [third.pk]))
