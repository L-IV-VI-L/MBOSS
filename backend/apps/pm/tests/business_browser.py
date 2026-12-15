"""显式启动的浏览器夹具，使用真实业务服务和随机测试库。"""

from datetime import datetime, time, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
from shutil import copytree
import subprocess
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import LiveServerTestCase, override_settings
from django.utils import timezone
from openpyxl import Workbook

from apps.hr.models import Assignment, AttendanceMonth, Employee, EmployeeMonthCost, EmployeePrivate, Employment, MemberPlan, PayrollAdjustment, PayrollRecord, PerformanceInput, PerformanceItem, RosterImportSource, SocialInput, SpecialEvent, TaxInput, WageStandard
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.employee_costs import get_employee_month_cost_handoff
from apps.hr.services.employee_numbers import number_base
from apps.hr.services.performance import create_plan, create_plan_version
from apps.hr.services.performance_results import get_performance_component_snapshot, get_performance_item_amounts
from apps.hr.services.payroll import _open, payroll_amounts, payroll_line_details, payroll_role_group_snapshot
from apps.hr.services.payroll_attendance_corrections import attendance_correction_snapshot, review_attendance_correction
from apps.hr.services.payroll_inputs import get_social_input_amounts
from apps.hr.services.payroll_wage_import import WAGE_IMPORT_COLUMNS, WAGE_IMPORT_SHEET
from apps.hr.services.payroll_role_group_corrections import role_group_correction_snapshot
from apps.hr.services.positions import create_position
from apps.hr.services.roster_import import ROSTER_IMPORT_COLUMNS, ROSTER_IMPORT_SHEET
from apps.org.models import Department
from apps.pm.models import BusinessDayReview, Client, ExpenseAllocation, LiveRoom, LiveSession, MetricCapture, MonthlyMetric, MonthResult, PerformanceAttribution, Project, ProjectRevenueEstimate, ScheduleNotification, ScheduleRelease, SessionMetric, SettlementFeedback, Violation
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.pm.services.projects import ProjectOpening, create_client, create_project


def _workbook_fixture(path, title, header, rows):
    """写入带说明页、非首行表头及合成业务行的验收文件。"""
    workbook = Workbook()
    workbook.active.title = "说明"
    workbook.active.append(["联验文件，数据见指定工作表"])
    source = workbook.create_sheet(title)
    source.append(["本行是导出说明"])
    source.append([])
    source.append(header)
    for row in rows:
        source.append(row)
    workbook.save(path)
    workbook.close()


@override_settings(
    ALLOWED_HOSTS=["127.0.0.1", "localhost"],
    MBOSS_BUSINESS_PREVIEW=True,
    ROOT_URLCONF="apps.pm.tests.business_browser_urls",
)
class BusinessBrowserTests(LiveServerTestCase):
    """只在测试模式开放业务入口，样例和浏览器由测试生命周期管理。"""

    host = "127.0.0.1"

    def setUp(self):
        self.assertRegex(settings.DATABASES["default"]["NAME"], r"^mboss_model_test_[a-f0-9]{12}$")
        root = Path(__file__).resolve().parents[4]
        self.root = root
        preview_dist = root / ".cache/business-preview/build"
        self.assertTrue((preview_dist / "business-preview.html").is_file())
        snapshot = Path(self.enterContext(TemporaryDirectory(prefix="mboss_business_ui_")))
        copytree(preview_dist, snapshot, dirs_exist_ok=True)
        # 每个测试窗口使用自己的产物副本，后续重建不会混用不同版本的前后端。
        self.enterContext(override_settings(MBOSS_BUSINESS_PREVIEW_DIST=snapshot))
        today = timezone.localdate()
        start = today.replace(day=1)
        operations = Department.objects.create(code="yy", name="样例运营部")
        content = Department.objects.create(code="nr", name="样例内容部")
        create_position(department_id=content.pk, code="content", name="内容运营")
        self.employee_nos = {}
        for code, name, position_name in (
            ("manager", "样例负责人", "运营经理"),
            ("host", "样例主播", "主播"),
        ):
            position = create_position(department_id=operations.pk, code=code, name=position_name)
            job = hire_employee(
                full_name=name, hired_on=start,
                assignment=AssignmentDetails(
                    department_id=operations.pk, position_id=position.pk,
                    employment_type_code=Assignment.EmploymentType.REGULAR,
                ),
            )
            self.employee_nos[code] = job.employee_no
        client = create_client(request_key="preview-client-a", name="样例品牌客户")
        LiveRoom.objects.bulk_create([
            LiveRoom(room_code=str(number), name=f"{number} 号直播间") for number in range(1, 21 if os.environ.get("MBOSS_BUSINESS_VISIBLE") == "1" else 20)
        ])
        plan = create_plan(plan_code="preview_gsv", name="样例 GSV 计提")
        create_plan_version(
            plan_id=plan.pk, valid_from=start,
            input_schema=[{"code": "personal_gsv", "value_type": "DECIMAL", "unit_code": "CNY"}],
            parameter_values=[{"code": "rate", "value_type": "DECIMAL", "unit_code": "RATIO", "value": "0.01"}],
            expression={"kind": "call", "operator": "MUL", "arguments": [
                {"kind": "input", "code": "personal_gsv"}, {"kind": "parameter", "code": "rate"},
            ]},
        )
        fixed = create_plan(plan_code="preview_fixed", name="样例固定额")
        create_plan_version(
            plan_id=fixed.pk, valid_from=start, input_schema=[], parameter_values=[],
            expression={"kind": "constant", "value_type": "DECIMAL", "unit_code": "CNY", "value": "100.00"},
        )
        if os.environ.get("MBOSS_BUSINESS_VISIBLE") == "1":
            self._sample_projects(client.pk, operations.pk, today)

    def _sample_projects(self, client_id, department_id, today):
        """可见预览展示两个虚构品牌，自动化验收仍从空项目列表建档。"""
        leader_id = Employee.objects.get(full_name="样例负责人").pk
        host_id = Employee.objects.get(full_name="样例主播").pk
        rooms = dict(LiveRoom.objects.values_list("room_code", "pk"))
        for key, name, room_codes, gsv, settlement, roi, status in (
            ("home", "溪岸家居 · 旗舰店", ("1", "2"), "580000", "42000", "3.2", Project.Status.ONGOING),
            ("food", "春岭食品 · 品牌自播", ("3",), "195000", "16000", "2.4", Project.Status.ENDED),
        ):
            create_project(request_key=f"visible-sample-{key}", opening=ProjectOpening(
                name=name, client_id=client_id, department_id=department_id,
                starts_on=today.replace(day=1), ends_on=today if status == Project.Status.ENDED else None,
                status_code=status, room_ids=tuple(rooms[code] for code in room_codes),
                leader_id=leader_id, host_ids=(host_id,), target_month=today.replace(day=1),
                target_gsv=gsv, target_settlement=settlement, target_roi=roi,
                base_service_fee="3000", commission_rate="0.025",
            ))

    def test_round_one_database_operations(self):
        """从隔离界面登记并核销应收，核对同页余额及经营和工资入口。"""
        if os.environ.get("MBOSS_BUSINESS_VISIBLE") == "1" or os.environ.get("MBOSS_BUSINESS_LAYOUT_ONLY") == "1":
            self.skipTest("此用例使用独立无头界面联验，人工或布局预览沿用现有入口。")
        today = timezone.localdate()
        self._sample_projects(Client.objects.get(name="样例品牌客户").pk,
                              Department.objects.get(code="yy").pk, today)
        project = Project.objects.get(name="溪岸家居 · 旗舰店")
        receipt = record_settlement_feedback(
            project_id=project.pk, feedback_key="preview-round-one-receipt", business_period_month=today.replace(day=1),
            settlement_period_month=today.replace(day=1), feedback_kind_code="COLLECTION", financial_record_key="联验到账-01",
            occurred_at=timezone.now(), source_record_key="preview-round-one-bank", source_version_key="1", collection_amount="300.00",
        )
        confirm_settlement_feedback(receipt.pk)
        node = self.root / ".tools/node-v24.22.2-win-x64/node.exe"
        subprocess.run([str(node), "tests/round-one-browser.mjs"], cwd=self.root / "frontend",
                       env={**os.environ, "MBOSS_BUSINESS_URL": self.live_server_url,
                            "MBOSS_ROUND_ONE_DATE": today.isoformat()}, check=True, timeout=120)
        from apps.finance.models import Receivable

        self.assertEqual(Receivable.objects.get(project=project).movements.get().amount, Decimal("300.00"))

    def test_business_pages(self):
        node = self.root / ".tools/node-v24.22.2-win-x64/node.exe"
        self.assertTrue(node.is_file())
        environment = {**os.environ, "MBOSS_BUSINESS_URL": self.live_server_url}
        visible = environment.get("MBOSS_BUSINESS_VISIBLE") == "1"
        layout_only = environment.get("MBOSS_BUSINESS_LAYOUT_ONLY") == "1"
        today = timezone.localdate()
        hired = today.replace(day=1)
        # 与浏览器中同月两次任用的日期一致。月初前三天改用上月末。
        rehired = today if today.day > 3 else hired - timedelta(days=1)
        numbers = {
            **self.employee_nos,
            "first": number_base("联验员工", rehired - timedelta(days=3)),
            "second": number_base("联验员工", rehired),
            "trial": number_base("联验试用员工", today - timedelta(days=5)),
            "segmented": number_base("联验分段员工", hired),
            "imported": number_base("联验导入同名员工", hired),
        }
        environment["MBOSS_BUSINESS_EMPLOYEE_NOS"] = json.dumps(numbers)
        if not (visible or layout_only):
            files = Path(self.enterContext(TemporaryDirectory(prefix="mboss_workbook_fixture_")))
            metric_file, attendance_file = files / "live.xlsx", files / "attendance.xlsx"
            room_file = files / "room-day.xlsx"
            tomorrow = today + timedelta(days=1)
            _workbook_fixture(metric_file, "场次经营", ["导出行", "成交金额", "成交金额", "读取时间", "区间开始", "区间结束", "投放", "备注"], [
                ["0007", 9999.99, 345.678901, datetime.combine(tomorrow, time(3, 14)), datetime.combine(today, time(22)),
                 datetime.combine(tomorrow, time(3)), 0, "=1+1"],
            ])
            _workbook_fixture(room_file, "直播间经营", ["原始行", "归属日", "读取时间", "投放额"], [
                ["DAY-1", today, datetime.combine(tomorrow, time(3, 30)), 0],
            ])
            _workbook_fixture(attendance_file, "出勤汇总", ["计薪日", "任用编号", "应出勤日", "原单行", "备注"], [
                [2, numbers["first"], 2, "0001", "=1+1"], [], [2, numbers["second"], 2, "0002", "=1+1"],
            ])
            environment.update(MBOSS_METRIC_WORKBOOK=str(metric_file), MBOSS_ATTENDANCE_WORKBOOK=str(attendance_file),
                               MBOSS_ROOM_WORKBOOK=str(room_file))
            # 两条同名人员来自不同稳定行，并覆盖 Excel 日期值和 ISO 文本日期。
            for key, filename, first_name, second_position in (
                ("MBOSS_ROSTER_WORKBOOK", "roster.xlsx", "联验导入同名员工", "HOST"),
                ("MBOSS_ROSTER_BAD_WORKBOOK", "roster-bad.xlsx", "联验导入同名员工", "MISSING"),
                ("MBOSS_ROSTER_CHANGED_WORKBOOK", "roster-changed.xlsx", "联验导入错误覆盖", "HOST"),
            ):
                path = files / filename
                book = Workbook()
                sheet = book.active
                sheet.title = ROSTER_IMPORT_SHEET
                sheet.append(ROSTER_IMPORT_COLUMNS)
                sheet.append(("ROW-1", first_name, "YY", "HOST", "REGULAR", hired))
                sheet.append(("ROW-2", "联验导入同名员工", "YY", second_position, "REGULAR", hired.isoformat()))
                book.save(path)
                book.close()
                environment[key] = str(path)
            next_month = (hired + timedelta(days=32)).replace(day=1)
            # 同一任用的当前月有两项工资构成，下月起的另一版与其首尾相邻。
            for key, filename, fixed_policy in (
                ("MBOSS_WAGE_WORKBOOK", "wage-standards.xlsx", "NOT_PRORATE"),
                ("MBOSS_WAGE_BAD_WORKBOOK", "wage-standards-bad.xlsx", "UNKNOWN"),
            ):
                path = files / filename
                book = Workbook()
                sheet = book.active
                sheet.title = WAGE_IMPORT_SHEET
                sheet.append(WAGE_IMPORT_COLUMNS)
                sheet.append(("CURRENT-WAGE", numbers["manager"], hired, next_month, "BASE", "联验工资底薪", 6000, "PRORATE"))
                sheet.append(("CURRENT-WAGE", numbers["manager"], hired.isoformat(), next_month.isoformat(), "FIXED", "联验固定补贴", 200, fixed_policy))
                sheet.append(("NEXT-WAGE", numbers["manager"], next_month, None, "BASE", "联验下月工资", 7000, "PRORATE"))
                book.save(path)
                book.close()
                environment[key] = str(path)
        result = subprocess.run(
            [str(node), "tests/business-browser.mjs"],
            cwd=self.root / "frontend", env=environment,
            timeout=4 * 60 * 60 + 60 if visible else 540,
        )
        self.assertEqual(result.returncode, 0, "项目管理或 HR 浏览器联验失败。")
        # 仅验证布局时，浏览器不会建档或录入全流程的业务夹具。
        if not (visible or layout_only):
            project = Project.objects.get(name="联验品牌项目")
            self.assertEqual(project.room_links.count(), 2)
            self.assertEqual(project.client.name, "联验品牌客户")
            self.assertEqual(LiveRoom.objects.get(room_code="20").name, "联验第 20 号直播间")
            self.assertEqual(project.monthly_targets.get(revision_no=1).target_gsv, Decimal("123456.789012"))
            target = project.monthly_targets.get(revision_no=2)
            self.assertEqual(target.target_gsv, Decimal("150000.000000"))
            self.assertEqual(target.breakdowns.get().target_value, Decimal("10000.000000"))
            binding = MemberPlan.objects.get(project_room__project=project)
            self.assertEqual(binding.trial_snapshot["samples"][0]["actual"], "100.01")
            management = MemberPlan.objects.get(project=project)
            self.assertEqual(management.trial_snapshot["samples"][0]["actual"], "100.00")
            self.assertEqual(binding.valid_to, management.valid_to)
            self.assertEqual(
                list(ScheduleRelease.objects.filter(project=project).order_by("revision_no").values_list("revision_no", flat=True)),
                [1, 2],
            )
            notification = ScheduleNotification.objects.get(release__project=project, recipient_key="联验排班接收对象")
            self.assertEqual(notification.release.revision_no, 1)
            self.assertEqual(notification.status_code, "FAILED")
            self.assertEqual(notification.attempt_count, 1)
            session = LiveSession.objects.get(project_room__project=project, project_room__room__room_code="1", revision_no=1)
            revised_session = LiveSession.objects.get(supersedes=session, revision_no=2)
            self.assertEqual((revised_session.business_date, revised_session.duration_seconds),
                             (session.business_date + timedelta(days=1), 18900))
            self.assertEqual(revised_session.status_code, "CONFIRMED")
            original_participation = session.participants.get(employee__full_name="样例主播", revision_no=1)
            revised_participation = session.participants.get(supersedes=original_participation, revision_no=2)
            self.assertEqual((original_participation.duration_seconds, revised_participation.duration_seconds), (18000, 17400))
            self.assertEqual(session.planned_shift.project_room_id, session.project_room_id)
            capture = MetricCapture.objects.get(source_record_key="联验CSV经营读数")
            self.assertEqual(capture.session_id, session.pk)
            self.assertEqual(capture.gsv, Decimal("123.456789"))
            self.assertEqual(capture.ad_spend, Decimal("0"))
            self.assertIsNone(capture.gmv)
            self.assertEqual(capture.status_code, "CONFIRMED")
            mapped_capture = MetricCapture.objects.get(source_record_key="联验原表经营读数")
            self.assertEqual((mapped_capture.session_id, mapped_capture.source_line_key), (session.pk, "export-01"))
            self.assertEqual((mapped_capture.gsv, mapped_capture.ad_spend), (Decimal("234.567890"), Decimal("0")))
            self.assertIsNone(mapped_capture.gmv)
            self.assertEqual(mapped_capture.status_code, "CONFIRMED")
            self.assertNotIn("平台备注", mapped_capture.raw_payload)
            workbook_capture = MetricCapture.objects.get(source_record_key="联验工作簿经营读数")
            self.assertEqual((workbook_capture.session_id, workbook_capture.source_line_key), (session.pk, "0007"))
            self.assertEqual((workbook_capture.gsv, workbook_capture.ad_spend), (Decimal("345.678901"), Decimal("0")))
            self.assertIsNone(workbook_capture.gmv)
            self.assertEqual(workbook_capture.status_code, "CONFIRMED")
            self.assertNotIn("=1+1", workbook_capture.raw_payload.values())
            room_capture = MetricCapture.objects.get(source_record_key="联验房间日工作簿")
            self.assertEqual((room_capture.scope_code, room_capture.project_room.room.room_code, room_capture.business_date),
                             ("ROOM_DAY", "2", session.business_date))
            self.assertEqual((room_capture.session_id, room_capture.live_participant_id, room_capture.ad_spend), (None, None, Decimal(0)))
            funnel = MetricCapture.objects.get(project=project, source_record_key="联验漏斗原表", revision_no=1)
            revised_funnel = MetricCapture.objects.get(supersedes=funnel, revision_no=2)
            self.assertEqual((funnel.source_system_code, funnel.scope_code, funnel.status_code), ("MANUAL_FUNNEL", "ROOM_DAY", "INCOMPLETE"))
            self.assertEqual(revised_funnel.status_code, "CONFIRMED")
            self.assertEqual(revised_funnel.raw_payload["fields"][0]["raw_value"], "000")
            self.assertEqual(revised_funnel.raw_payload["fields"][1]["raw_value"], "12.5%")
            value = revised_funnel.values.get()
            self.assertEqual((value.metric_definition.metric_code, value.integer_value), ("funnel_browser_viewers", 0))
            self.assertFalse(SessionMetric.objects.filter(end_capture=revised_funnel).exists())
            receipt = SettlementFeedback.objects.get(financial_record_key="联验跨月到账")
            refund = SettlementFeedback.objects.get(financial_record_key="联验零元退款")
            self.assertEqual((receipt.status_code, receipt.collection_amount), ("CONFIRMED", Decimal("72.50")))
            self.assertEqual((refund.status_code, refund.collection_amount), ("CONFIRMED", Decimal(0)))
            self.assertEqual(receipt.related_financial_record_key, "联验品牌整月结款")
            self.assertGreater(receipt.settlement_period_month, receipt.business_period_month)
            attribution = PerformanceAttribution.objects.get(live_participant__session=session, revision_no=1)
            self.assertEqual(attribution.attributed_gsv, Decimal("1234.567891"))
            self.assertEqual(attribution.gsv_source_capture.live_participant_id, attribution.live_participant_id)
            self.assertEqual(attribution.session_metric.roi, Decimal("2.750000"))
            self.assertEqual(attribution.session_metric.calculation_snapshot["roi_source"]["reference"], "联验同区间投放平台报告")
            monthly = MonthlyMetric.objects.get(project=project, revision_no=1)
            self.assertEqual(monthly.final_gsv, Decimal("7345.123456"))
            self.assertEqual(monthly.status_code, "CONFIRMED")
            rollup = MonthlyMetric.objects.get(project=project, revision_no=2)
            self.assertIsNotNone(rollup.live_fact_invalidated_at)
            self.assertEqual((rollup.status_code, rollup.live_duration_seconds), ("CONFIRMED", 36000))
            self.assertEqual((rollup.total_gmv, rollup.total_ad_spend), (Decimal("8120.000000"), Decimal("920.000000")))
            self.assertEqual((rollup.final_gsv, rollup.gsv_confirmation_note), (monthly.final_gsv, monthly.gsv_confirmation_note))
            self.assertEqual(rollup.input_manifest["gsv_basis"]["id"], monthly.pk)
            sessions = rollup.input_manifest["rollup"]["days"][0]["sessions"]
            self.assertCountEqual([interval["revision_no"] for row in sessions for interval in row["intervals"]], [1, 2, 2])
            attendance = AttendanceMonth.objects.get(employment__employee_no=numbers["host"], revision_no=1)
            revised_attendance = AttendanceMonth.objects.get(supersedes=attendance)
            self.assertEqual((attendance.credited_units, revised_attendance.credited_units), (Decimal("19"), Decimal("18")))
            self.assertEqual((attendance.status_code, revised_attendance.status_code), ("CONFIRMED", "CONFIRMED"))
            original_evidence, revised_evidence = attendance.evidence.get(), revised_attendance.evidence.get()
            self.assertEqual(original_evidence.live_participant_id, attribution.live_participant_id)
            self.assertEqual(original_evidence.duration_seconds, 18000)
            frozen_evidence_fields = ("live_participant_id", "business_date", "started_at", "ended_at", "duration_seconds",
                                      "source_system_code", "source_record_key", "source_version_key", "source_line_key")
            self.assertEqual([getattr(revised_evidence, key) for key in frozen_evidence_fields],
                             [getattr(original_evidence, key) for key in frozen_evidence_fields])
            performance = PerformanceInput.objects.get(member_plan=binding, revision_no=1)
            self.assertEqual(performance.employment_id, attendance.employment_id)
            if performance.status_code == "CONFIRMED":
                self.assertEqual(performance.sources.get().attribution_id, attribution.pk)
                self.assertEqual(performance.personal_gsv, attribution.attributed_gsv)
            payroll = PayrollRecord.objects.get(batch__batch_code="联验工资批次", employment_id=attendance.employment_id)
            self.assertEqual(payroll.attendance_month_id, attendance.pk)
            self.assertEqual(payroll.adopted_tax.gross_fingerprint, payroll.gross_fingerprint)
            self.assertEqual(payroll_amounts(payroll)["tax_amount"], "0.00")
            self.assertEqual(payroll_amounts(payroll)["net_amount"], "5262.35" if performance.status_code == "CONFIRMED" else "5250.00")
            self.assertIsNotNone(payroll.batch.closed_at)
            self.assertEqual(payroll.paymentfeedback_entries.get().payment_status_code, "PAID")
            reward = payroll.lines.get(adjustment__special_event__source_record_key="联验专项")
            deduction = payroll.lines.get(adjustment__violation_party__violation__source_record_key="联验违规来源")
            self.assertEqual(payroll_line_details(reward)["amount"], "75.00")
            self.assertEqual(payroll_line_details(deduction)["amount"], "-25.00")
            self.assertEqual((reward.source_snapshot["special_event_revision"], deduction.source_snapshot["violation_party_revision"]), (1, 1))
            if performance.status_code == "CONFIRMED":
                updated_input = PerformanceInput.objects.get(member_plan=binding, revision_no=2)
                self.assertEqual(updated_input.personal_gsv, Decimal("2234.567891"))
                self.assertEqual(updated_input.sources.get().attribution.revision_no, 2)
                delta = PayrollAdjustment.objects.get(original_performance_line__payroll_record=payroll)
                self.assertEqual(delta.original_performance_line.performance_item.performance_input_id, performance.pk)
                self.assertEqual(delta.revised_performance_item.performance_input_id, updated_input.pk)
                delta_payroll = PayrollRecord.objects.get(batch__batch_code="联验绩效补差批次")
                self.assertEqual(payroll_amounts(delta_payroll)["gross_amount"], "10.00")
                self.assertIsNotNone(delta_payroll.gross_confirmed_at)
                self.assertIsNone(delta_payroll.adopted_tax_id)
            room_day = LiveSession.objects.get(project_room__project=project, project_room__room__room_code="2")
            points = SessionMetric.objects.filter(session=room_day).order_by("interval_start_at", "revision_no")
            self.assertEqual(list(points.values_list("revision_no", "gmv")), [
                (1, Decimal("80")), (2, Decimal("90")), (1, Decimal("40")), (2, Decimal("30")),
            ])
            self.assertTrue(all(point.gsv is None for point in points))
            self.assertEqual(MetricCapture.objects.get(source_record_key="联验房间日中点", revision_no=2).business_date, room_day.business_date)
            supplement = PayrollRecord.objects.get(batch__batch_code="联验补差批次", employment_id=attendance.employment_id)
            self.assertIsNone(supplement.attendance_month_id)
            self.assertEqual(payroll_amounts(supplement)["net_amount"], "71.50")
            self.assertEqual(supplement.lines.get().source_snapshot["original_gross_fingerprint"], payroll.gross_fingerprint)
            self.assertIsNotNone(supplement.batch.closed_at)
            employee_cost = EmployeeMonthCost.objects.get(employee_id=payroll.employee_id)
            self.assertEqual(get_employee_month_cost_handoff(employee_cost.pk).cost_amount,
                             Decimal("6412.35" if performance.status_code == "CONFIRMED" else "6400.00"))
            month_result = MonthResult.objects.get(project=project, revision_no=1)
            self.assertEqual(month_result.profit_amount, Decimal("3287.65" if performance.status_code == "CONFIRMED" else "3300.00"))
            self.assertEqual(month_result.status_code, "CONFIRMED")
            self.assertIsNone(month_result.sources.get(source_kind_code="LABOR").used_amount)
            brand_b = Project.objects.get(name="联验档位品牌")
            unrecorded_room = brand_b.room_links.get(room__room_code="5", status_code="CONFIRMED")
            self.assertFalse(LiveSession.objects.filter(project_room=unrecorded_room).exists())
            roster_imports = list(RosterImportSource.objects.filter(source_record_key="VERIFY-HR-ROSTER").select_related(
                "employment__employee",
            ).order_by("first_row_number"))
            self.assertEqual([(line.source_line_key.upper(), line.first_row_number) for line in roster_imports],
                             [("ROW-1", 2), ("ROW-2", 3)])
            self.assertEqual(len({line.employment.employee_id for line in roster_imports}), 2)
            self.assertEqual([line.employment.employee_no for line in roster_imports],
                             [numbers["imported"], numbers["imported"] + "-02"])
            for line in roster_imports:
                self.assertEqual((line.employment.employee.full_name, line.employment.episode_no), ("联验导入同名员工", 1))
            self.assertFalse(Employee.objects.filter(full_name="联验导入错误覆盖").exists())
            wage_imports = list(WageStandard.objects.filter(
                source_system_code="IMPORT", source_record_key="VERIFY-WAGE-XLSX",
            ).select_related("employment").order_by("valid_from"))
            self.assertEqual(len(wage_imports), 2)
            current_wage, next_wage = wage_imports
            self.assertEqual((current_wage.status_code, next_wage.status_code), ("CONFIRMED", "DRAFT"))
            self.assertEqual((current_wage.employment.employee_no, next_wage.employment_id),
                             (numbers["manager"], current_wage.employment_id))
            self.assertEqual(current_wage.valid_to, next_wage.valid_from)
            self.assertCountEqual(current_wage.items.values_list("attendance_policy_code", flat=True), ["PRORATE", "NOT_PRORATE"])
            imported_wage_payroll = PayrollRecord.objects.get(
                batch__batch_code="联验导入标准试算", employment=current_wage.employment,
            )
            self.assertIsNotNone(imported_wage_payroll.gross_confirmed_at)
            self.assertEqual(payroll_amounts(imported_wage_payroll)["gross_amount"], "4700.00")
            self.assertEqual(imported_wage_payroll.lines.get(line_code="ATTENDANCE").wage_standard_id, current_wage.pk)
            rent_v1 = ExpenseAllocation.objects.get(expense_input__source_record_key="联验共享租金", revision_no=1)
            rent_v2 = ExpenseAllocation.objects.get(expense_input__source_record_key="联验共享租金", revision_no=2)
            self.assertEqual((rent_v2.status_code, rent_v2.supersedes_id), ("CONFIRMED", rent_v1.pk))
            self.assertEqual((rent_v2.allocated_amount, rent_v2.unallocated_amount), (Decimal("900.00"), Decimal("100.00")))
            for brand, revision, previous, new_amount in ((project, 3, "600.00", "400.00"), (brand_b, 2, "400.00", "500.00")):
                current = MonthResult.objects.get(project=brand, revision_no=revision)
                self.assertEqual(current.status_code, "CONFIRMED")
                self.assertEqual(current.sources.get(expense_allocation=rent_v2).used_amount, Decimal(new_amount))
                self.assertEqual(current.supersedes.sources.get(expense_allocation=rent_v1).used_amount, Decimal(previous))
            estimate = ProjectRevenueEstimate.objects.get(project__name="联验档位品牌", revision_no=1)
            self.assertEqual((estimate.status_code, estimate.estimated_amount), ("CONFIRMED", Decimal("605.00")))
            segments = estimate.calculation_snapshot["segments"]
            self.assertEqual([item["terms"][0]["revision_no"] for item in segments], [1, 2])
            self.assertEqual([item["estimated_amount"] for item in segments], ["325.00", "280.00"])
            self.assertEqual(SpecialEvent.objects.get(source_record_key="联验专项").status_code, "CONFIRMED")
            original_receipt = SettlementFeedback.objects.get(financial_record_key="联验结算单", revision_no=1)
            revised_receipt = SettlementFeedback.objects.get(financial_record_key="联验结算单", revision_no=2)
            self.assertEqual((original_receipt.settlement_amount, revised_receipt.settlement_amount),
                             (Decimal("10000.00"), Decimal("10250.00")))
            self.assertEqual((revised_receipt.supersedes_id, revised_receipt.status_code), (original_receipt.pk, "CONFIRMED"))
            self.assertEqual((original_receipt.recognized_income_amount, revised_receipt.recognized_income_amount),
                             (Decimal("1200.00"), Decimal("1200.00")))
            revised_month = MonthResult.objects.get(project=project, revision_no=4)
            original_month = revised_month.supersedes
            self.assertEqual((revised_month.status_code, original_month.revision_no, original_month.status_code),
                             ("CONFIRMED", 3, "CONFIRMED"))
            self.assertEqual(original_month.sources.get(settlement_feedback=original_receipt).used_amount, Decimal("10000.00"))
            self.assertEqual(revised_month.sources.get(settlement_feedback=revised_receipt).used_amount, Decimal("10250.00"))
            self.assertEqual(revised_month.total_cost, original_month.total_cost)
            self.assertEqual(revised_month.profit_amount, original_month.profit_amount + Decimal("250.00"))
            imported_bills = list(SocialInput.objects.filter(source_record_key="联验社保合计原表").select_related(
                "employee",
            ).order_by("source_version_key", "source_line_key"))
            self.assertEqual(len(imported_bills), 3)
            by_source = {(row.source_version_key, row.source_line_key): row for row in imported_bills}
            host_first, host_revised, manager_bill = (
                by_source[("1", "HOST-ZERO")], by_source[("2", "HOST-ZERO")], by_source[("1", "MANAGER-EMPLOYER")],
            )
            self.assertEqual((host_first.employee.full_name, manager_bill.employee.full_name), ("样例主播", "样例负责人"))
            self.assertEqual((host_first.status_code, host_revised.status_code, manager_bill.status_code),
                             ("CONFIRMED", "CONFIRMED", "DRAFT"))
            self.assertEqual(host_revised.supersedes_id, host_first.pk)
            for bill, personal, employer in (
                (host_first, Decimal("0.00"), None), (host_revised, Decimal("12.34"), None),
                (manager_bill, None, Decimal("25.00")),
            ):
                amounts = get_social_input_amounts(bill)
                self.assertEqual((amounts.personal_amount, amounts.employer_amount), (personal, employer))
                self.assertEqual((bill.source_system_code, bill.detail_level_code), ("IMPORT", "TOTAL_ONLY"))
            self.assertEqual(Violation.objects.get(project=project).status_code, "CONFIRMED")
            first = Employment.objects.get(employee_no=numbers["first"])
            second = Employment.objects.get(employee_no=numbers["second"])
            self.assertEqual(first.employee_id, second.employee_id)
            tax_feedbacks = list(TaxInput.objects.filter(source_record_key="联验批量税额反馈").select_related(
                "payroll_record__batch",
            ).order_by("source_line_key"))
            self.assertEqual(
                [(tax.source_line_key, tax.payroll_record.employment_id, _open(tax)["tax_amount"]) for tax in tax_feedbacks],
                [("row-1", first.pk, "0.00"), ("row-2", second.pk, "12.50")],
            )
            for tax in tax_feedbacks:
                self.assertEqual((tax.status_code, tax.source_system_code, tax.source_version_key), ("CONFIRMED", "FINANCE", "1"))
                self.assertEqual((tax.payroll_record.batch.batch_code, tax.payroll_record.batch.revision_no), ("联验两次任用批次", 1))
                self.assertEqual(tax.gross_fingerprint, tax.payroll_record.gross_fingerprint)
            original_rehire_payroll = tax_feedbacks[1].payroll_record
            original_rehire_attendance = original_rehire_payroll.attendance_month
            self.assertEqual((original_rehire_attendance.revision_no, original_rehire_attendance.credited_units), (2, Decimal("2")))
            self.assertEqual(original_rehire_payroll.adopted_tax_id, tax_feedbacks[1].pk)
            self.assertEqual(payroll_amounts(original_rehire_payroll)["net_amount"], "1587.50")
            attendance_line = original_rehire_payroll.lines.get(line_code="ATTENDANCE")
            review = review_attendance_correction(attendance_line.pk)
            self.assertEqual((review.revised.revision_no, review.revised.credited_units), (5, Decimal("2.25")))
            self.assertEqual((review.original_amount, review.baseline_amount, review.delta),
                             (Decimal("1600.00"), Decimal("1800.00"), Decimal("0.00")))
            attendance_supplement = PayrollRecord.objects.get(batch__batch_code="联验出勤更正补差批次", employment=second)
            self.assertIsNotNone(attendance_supplement.batch.closed_at)
            supplement_amounts = payroll_amounts(attendance_supplement)
            self.assertEqual((supplement_amounts["gross_amount"], supplement_amounts["tax_amount"], supplement_amounts["net_amount"]),
                             ("200.00", "5.00", "195.00"))
            supplement_line = attendance_supplement.lines.get()
            self.assertEqual(supplement_line.source_snapshot["original_attendance_line_id"], attendance_line.pk)
            self.assertEqual(supplement_line.adjustment.original_payroll_record_id, original_rehire_payroll.pk)
            voided = PayrollAdjustment.objects.get(
                original_payroll_record=original_rehire_payroll, source_system_code="ATTENDANCE_DELTA", status_code="VOID",
            )
            self.assertIsNotNone(voided.supersedes_id)
            self.assertFalse(voided.payroll_lines.exists())
            evidence = attendance_correction_snapshot(supplement_line.adjustment)
            self.assertEqual((evidence["original_attendance_id"], evidence["revised_attendance_id"], evidence["amount"]),
                             (original_rehire_attendance.pk, review.revised.pk, "200.00"))
            self.assertIsNotNone(first.left_on)
            self.assertEqual(first.assignments.order_by("valid_from").last().position.code.upper(), "CONTENT")
            self.assertEqual(second.assignments.get().position.department.code, "D0001")
            trial = Employment.objects.get(employee_no=numbers["trial"])
            self.assertEqual(list(trial.assignments.order_by("valid_from").values_list("employment_type_code", flat=True)),
                             [Assignment.EmploymentType.PROBATION, Assignment.EmploymentType.REGULAR])
            self.assertIsNotNone(trial.regularized_on)
            restricted = EmployeePrivate.objects.get(employee_id=trial.employee_id)
            self.assertNotIn(b"SAMPLE-00001", bytes(restricted.identity_ciphertext))
            self.assertNotIn(b"13900000001", bytes(restricted.contact_ciphertext))
            commission = PerformanceItem.objects.get(
                member_plan__plan__name="联验 GSV 佣金档位", employment__employee_no=numbers["manager"],
                revision_no=1,
            )
            self.assertEqual(commission.status_code, "CONFIRMED")
            self.assertEqual(commission.member_plan.scope_code, MemberPlan.Scope.MANAGED_PROJECTS)
            self.assertEqual(get_performance_item_amounts(commission).net_amount, Decimal("50.00"))
            updated_commission = PerformanceItem.objects.get(supersedes=commission)
            self.assertEqual(updated_commission.status_code, "CONFIRMED")
            self.assertEqual(get_performance_item_amounts(updated_commission).net_amount, Decimal("62.50"))
            weight_target = Project.objects.get(name="联验档位品牌").monthly_targets.get(revision_no=2)
            self.assertEqual((weight_target.target_gsv, weight_target.target_roi), (Decimal("16000.000001"), Decimal("2")))
            settlement_feedbacks = list(SettlementFeedback.objects.filter(
                project=brand_b, financial_record_key="联验品牌整月结款",
            ).order_by("revision_no"))
            self.assertEqual(
                [(source.revision_no, source.settlement_amount) for source in settlement_feedbacks],
                [(1, Decimal("800.00")), (2, Decimal("900.00"))],
            )
            prior_result = None
            for source, expected_amount, expected_ratio in zip(settlement_feedbacks, ("64.00", "81.00"), ("0.8", "0.9"), strict=True):
                item = PerformanceItem.objects.get(
                    member_plan__plan__name="联验品牌结款方案", employment__employee_no=numbers["manager"],
                    revision_no=source.revision_no,
                )
                self.assertEqual((item.status_code, source.status_code, item.member_plan.scope_code),
                                 ("CONFIRMED", "CONFIRMED", MemberPlan.Scope.PROJECT))
                self.assertEqual(item.supersedes, prior_result)
                self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal(expected_amount))
                adopted = item.performance_input
                line = adopted.sources.get(source_kind_code="PROJECT_SETTLEMENT")
                self.assertEqual((line.settlement_feedback_id, line.adopted_value), (source.pk, source.settlement_amount))
                self.assertEqual((line.covered_from, line.covered_to), (adopted.business_period_start, adopted.business_period_end))
                self.assertEqual(line.covered_from, source.business_period_month)
                self.assertEqual((adopted.target_id, adopted.target_amount), (weight_target.pk, Decimal("1000.00")))
                manifest = adopted.extra_source_manifest["project_settlement"]
                self.assertEqual(manifest["settlement_period_month"], source.settlement_period_month.isoformat())
                self.assertTrue(manifest["coverage_note"])
                trace, = get_performance_component_snapshot(item.components.get())["completion_evaluation_snapshot"]
                self.assertEqual((trace["code"], Decimal(trace["ratio"])), ("project_settlement_completion", Decimal(expected_ratio)))
                prior_result = item
            expected = {
                "DAY": ("5333.333333", "10666.666668", "333.33", "666.67"),
                "ROOM": ("10666.666667", "5333.333334", "666.66", "333.34"),
                "EMPLOYEE": ("8000.000000", "8000.000001", "500.00", "500.00"),
            }
            self.assertEqual(weight_target.breakdowns.count(), 12)
            for scope, values in expected.items():
                rows = weight_target.breakdowns.filter(target_scope_code=scope)
                self.assertCountEqual(rows.values_list("target_value", flat=True), [Decimal(value) for value in values])
            self.assertEqual(weight_target.breakdowns.get(
                target_scope_code="ROOM", project_room__room__room_code="4", metric_code="GSV",
            ).target_value, Decimal("5333.333334"))
            self.assertEqual(weight_target.breakdowns.get(
                target_scope_code="EMPLOYEE", member__employee__full_name="样例主播", metric_code="GSV",
            ).target_value, Decimal("8000.000001"))
            self.assertEqual(updated_commission.performance_input.sources.get(source_kind_code="PROJECT_TARGET").target_id, weight_target.pk)
            configured = PerformanceItem.objects.get(member_plan__plan__name="联验 GSV 组合方案", employment__employee_no=numbers["manager"])
            self.assertEqual((configured.status_code, configured.member_plan.role_code), ("CONFIRMED", "DEPUTY_GENERAL_MANAGER"))
            self.assertEqual(get_performance_item_amounts(configured).net_amount, Decimal("55.00"))
            self.assertCountEqual([get_performance_component_snapshot(item)["amount"] for item in configured.components.all()], ["50.00", "5.00"])
            imported_attendance = AttendanceMonth.objects.get(employment__employee_no=numbers["segmented"])
            self.assertEqual(imported_attendance.source_record_key, "联验CSV出勤")
            self.assertEqual(imported_attendance.source_line_key, "attendance-1")
            self.assertEqual(imported_attendance.status_code, "CONFIRMED")
            originals = PayrollRecord.objects.filter(batch__batch_code="联验分段工资批次", employment=imported_attendance.employment)
            stale = originals.get(batch__revision_no=1)
            self.assertIsNone(stale.gross_confirmed_at)
            self.assertEqual(payroll_amounts(stale)["gross_amount"], "5000.00")
            segmented = originals.get(batch__revision_no=2)
            self.assertEqual(segmented.batch.supersedes_id, stale.batch_id)
            self.assertEqual(segmented.attendance_month_id, imported_attendance.pk)
            self.assertEqual(payroll_amounts(segmented)["gross_amount"], "6310.01")
            self.assertIsNotNone(segmented.gross_confirmed_at)
            self.assertEqual([payroll_line_details(line)["allocation_reference"] for line in segmented.lines.filter(line_code="ATTENDANCE")],
                             ["前段核定单", "后段核定单"])
            group, = payroll_role_group_snapshot(segmented)
            self.assertEqual((group["policy_code"], group["role_codes"], group["adopted_amount"]), ("VERIFY_ROOM_ROLES", ["CONTENT", "CONTROL"], "60.00"))
            self.assertEqual([(item["role_code"], item["selected"]) for item in group["candidates"]], [("CONTENT", True), ("CONTROL", False)])
            self.assertIsNotNone(segmented.batch.closed_at)
            self.assertEqual(payroll_amounts(segmented)["net_amount"], "6310.01")
            correction_payroll = PayrollRecord.objects.get(batch__batch_code="联验角色组补差批次")
            correction = role_group_correction_snapshot(correction_payroll.lines.get().adjustment)
            self.assertEqual((correction["original_amount"], correction["baseline_amount"], correction["revised_amount"], correction["delta_amount"]),
                             ("60.00", "60.00", "90.00", "30.00"))
            self.assertEqual(payroll_amounts(correction_payroll)["gross_amount"], "30.00")
            self.assertEqual(payroll_amounts(correction_payroll)["net_amount"], "28.50")
            self.assertIsNotNone(correction_payroll.batch.closed_at)
            self.assertEqual(correction["current"]["role_codes"], ["CONTROL", "CONTENT"])
            self.assertEqual(correction["current"]["policy_revision"], 2)
            no_live = list(BusinessDayReview.objects.filter(project=brand_b).order_by("revision_no"))
            self.assertEqual([(item.revision_no, item.decision_code) for item in no_live],
                             [(1, "NO_LIVE"), (2, "NO_LIVE"), (3, "REVOKED"), (4, "NO_LIVE")])
            self.assertEqual(no_live[-1].invalidated_by_session.status_code, "DRAFT")
            self.assertIsNotNone(no_live[-1].invalidated_at)
            staff_releases = list(ScheduleRelease.objects.filter(
                project=brand_b, publish_note__startswith="联验人员变动发布 V",
            ).order_by("revision_no"))
            self.assertEqual([release.revision_no for release in staff_releases], [1, 2, 3])
            staff_items = [release.items.get() for release in staff_releases]
            self.assertEqual([item.shift_revision_no for item in staff_items], [1, 2, 2])
            self.assertEqual(staff_items[0].shift_id, staff_items[1].shift_id)
            self.assertNotEqual(staff_items[1].shift_id, staff_items[2].shift_id)
            staffing = [item.published_snapshot["staffing_review"] for item in staff_items]
            self.assertEqual([source["mode"] for source in staffing], ["INITIAL", "RECONFIRMED", "RECONFIRMED"])
            people = [source["participants"][0] for source in staffing]
            self.assertEqual([person["role_code"] for person in people], ["HOST", "HOST", "HOST"])
            self.assertEqual([person["department_name"] for person in people], ["样例运营部", "样例内容部", "样例运营部"])
            self.assertEqual(people[0]["employment_id"], people[1]["employment_id"])
            self.assertNotEqual(people[1]["employment_id"], people[2]["employment_id"])
            self.assertEqual(staffing[2]["reason"], "联验核对再入职任用后继续安排主播班次")
