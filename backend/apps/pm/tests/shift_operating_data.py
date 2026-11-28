"""班次日报样本含直接区间和同一来源的首末累计读数。"""

import secrets
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, Project, ProjectRoom, ProjectVersion, Shift
from apps.pm.services.metrics import (
    confirm_metric_capture,
    confirm_session_metric,
    record_metric_capture,
    record_session_metric,
)
from apps.pm.services.operations import confirm_live_session, record_live_session, record_project_member
from apps.pm.services.scheduling import create_shift, revise_shift
from apps.pm.services.workbench_live import register_interval


def seed_shift_operating(admin, catalog):
    month = date(2026, 11, 1)
    start = datetime(2026, 11, 11, 8, tzinfo=ZoneInfo("Asia/Shanghai"))
    dept = Department.objects.create(code="REPORT-OPS", name="日报运营部")
    client = Client.objects.create(
        client_code="REPORT-CLIENT",
        code_month=month,
        sequence_no=94501,
        create_request_key="report-client",
        create_request_fingerprint="c" * 64,
        name="日报客户",
    )
    project = Project.objects.create(
        client=client,
        project_code="REPORT-PROJECT",
        code_month=month,
        sequence_no=94501,
        create_request_key="report-project",
        create_request_fingerprint="d" * 64,
        name="日报项目",
        department=dept,
        starts_on=month,
    )
    version = ProjectVersion.objects.create(
        project=project,
        revision_no=1,
        effective_from_at=start - timedelta(days=3),
        department=dept,
        department_name_snapshot=dept.name,
        project_name_snapshot=project.name,
        project_status_code=Project.Status.ONGOING,
        recorded_at=timezone.now(),
    )
    room = LiveRoom.objects.create(room_code="REPORT-ROOM", name="日报直播间")
    binding = ProjectRoom.objects.create(
        project=project,
        room=room,
        valid_from=month,
        status_code=ConfirmationStatus.CONFIRMED,
        confirmed_at=timezone.now(),
    )
    for idx, (code, gmv, spend) in enumerate(
        (
            ("A", "1000", "200"),
            ("B", "0", "50"),
            ("C", "100", "0"),
            ("D", "200", "100"),
            ("E", "12345.60", "100"),
        )
    ):
        opening = start + timedelta(hours=idx)
        closing = opening + timedelta(hours=1)
        shift = Shift.objects.create(
            project_room=binding,
            project_version=version,
            shift_key="REPORT-" + code,
            shift_code=code,
            business_date=start.date(),
            planned_start_at=opening,
            planned_end_at=closing,
            status_code=Shift.Status.PUBLISHED,
            last_changed_at=start,
        )
        session = confirm_live_session(
            record_live_session(
                project_room_id=binding.pk,
                planned_shift_id=shift.pk,
                session_key="REPORT-" + code,
                actual_start_at=opening,
                actual_end_at=closing,
                business_date=start.date(),
            ).pk
        )
        if code == "E":
            readings = []
            for key, time, value, expense in (
                ("start", opening, "10000", "380"),
                ("end", closing, "22345.60", "480"),
            ):
                reading = record_metric_capture(
                    project_id=project.pk,
                    scope_code="SESSION",
                    session_id=session.pk,
                    source_record_key="report-E-" + key,
                    source_version_key="1",
                    series_key="REPORT-E",
                    reading_kind_code="CUMULATIVE",
                    coverage_start_at=start,
                    coverage_end_at=time,
                    captured_at=time,
                    gmv=value,
                    ad_spend=expense,
                )
                readings.append(confirm_metric_capture(reading.pk))
            metric = record_session_metric(
                session_id=session.pk,
                interval_start_at=opening,
                interval_end_at=closing,
                baseline_capture_id=readings[0].pk,
                end_capture_id=readings[1].pk,
            )
        else:
            metric = register_interval(
                session,
                opening,
                closing,
                {"gmv": gmv, "ad_spend": spend, "source_reference": "当班平台报表"},
                "report-" + code,
                admin.pk,
            )
        confirm_session_metric(metric.pk)
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(
        admin=admin,
        catalog=catalog,
        username="browser_shift_report",
        password=password,
        department=dept,
        department_ids=(dept.pk,),
        rights={"pm.shift": "view", "pm.live_session": "view", "pm.live_interval": "view"},
        menus=("pm.shift",),
    )
    return {"MBOSS_E2E_SHIFT_REPORT_PASSWORD": password, "MBOSS_E2E_SHIFT_REPORT_E": str(shift.pk)}


def seed_shift_review(admin, catalog):
    """两天前的跨日计划由原经办人提报改时，普通审核员在正式工作台签审。"""
    day = timezone.localdate() - timedelta(days=2)
    first = day - timedelta(days=7)
    start = datetime.combine(day, time(22), tzinfo=ZoneInfo("Asia/Shanghai"))
    department = Department.objects.create(code="SHIFT-REVIEW", name="排班复核部")
    project = Project.objects.create(client=Client.objects.get(client_code="REPORT-CLIENT"),
        project_code="REVIEW-SHIFT", code_month=day.replace(day=1), sequence_no=94502, name="跨日排班复核项目",
        create_request_key="review-shift", create_request_fingerprint="9"*64, department=department, starts_on=first)
    ProjectVersion.objects.create(project=project, revision_no=1, effective_from_at=start-timedelta(days=7),
        department=department, department_name_snapshot=department.name, project_name_snapshot=project.name,
        project_status_code=Project.Status.ONGOING, recorded_at=timezone.now())
    room = ProjectRoom.objects.create(project=project, room=LiveRoom.objects.create(room_code="REVIEW-ROOM", name="夜班房间"),
        valid_from=first, status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
    host = hire_employee(full_name="轮班审核主播", employee_no="REVIEW-HOST", hired_on=first,
                         assignment=AssignmentDetails(department.pk, "主播", "REGULAR")).employee
    record_project_member(project_id=project.pk, project_room_id=room.pk, employee_id=host.pk, role_code="HOST", valid_from=first)
    shift = create_shift(project_room_id=room.pk, shift_key="review-overnight", business_date=day, shift_code="E",
        planned_start_at=start, planned_end_at=start+timedelta(hours=2), participants=[{"role_code":"HOST","employee_id":host.pk}])
    revise_shift(shift_id=shift.pk, base_revision_no=1, planned_end_at=start+timedelta(hours=2,minutes=30),
                 reason="补核夜班延长半小时", actor_id=admin.pk)
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username="browser_shift_reviewer", password=password,
        department=department, department_ids=(department.pk,), menus=("pm.shift",),
        rights={"pm.shift":"view approve reject", "pm.project":"view", "pm.project_room":"view", "pm.member":"view", "hr.employee":"view"})
    return {"MBOSS_E2E_SHIFT_REVIEW_PASSWORD":password, "MBOSS_E2E_SHIFT_REVIEW_ID":str(shift.pk)}
