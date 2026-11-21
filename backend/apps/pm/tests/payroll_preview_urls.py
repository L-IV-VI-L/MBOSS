"""回环隔离预览的核算与财务交接入口。"""

from datetime import timedelta

from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.urls import path

from apps.hr.models import AttendanceMonth, Employment, PayrollAdjustment, PayrollBatch, PayrollRecord, PerformanceItem, RecordStatus, SocialInput
from apps.hr.services.attendance import AttendanceLiveEvidenceError, attendance_live_evidence_needs_review
from apps.hr.services.payroll import (
    FeedbackSource, WageCalculationError, WageSegmentAllocation, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross,
    confirm_payroll_net, create_payroll_batch, get_payroll_wage_segments, payroll_adjustment_amount, payroll_amounts,
    payroll_finance_handoff, payroll_line_details, payroll_role_group_snapshot,
    prepare_payroll, preview_payroll_role_groups, record_payment_feedback, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_adjustment_sources import (
    linked_adjustment_needs_review, list_payroll_adjustment_sources, special_label, violation_label,
)
from apps.hr.services.payroll_attendance_corrections import (
    ATTENDANCE_DELTA_SOURCE, attendance_correction_needs_review, attendance_correction_snapshot,
    list_attendance_correction_lines, record_attendance_correction, review_attendance_correction,
)
from apps.hr.services.payroll_corrections import (
    list_performance_correction_lines, record_performance_correction, review_performance_correction,
)
from apps.hr.services.payroll_batch_coverage import get_payroll_batch_coverage
from apps.hr.services.payroll_employee_summary import (
    get_employee_month_payroll_summary, get_month_payment_overview, list_employee_month_payroll_options,
)
from apps.hr.services.payroll_exports import export_payroll_gross_handoff_csv, get_payroll_gross_handoff_status
from apps.hr.services.payroll_net_archive import export_payroll_net_archive_csv, get_payroll_net_archive_status
from apps.hr.services.payroll_reconciliation import get_payroll_batch_reconciliation
from apps.hr.services.payroll_readiness import get_payroll_readiness, list_payroll_readiness_options
from apps.hr.services.payroll_role_group_corrections import (
    ROLE_GROUP_DELTA_SOURCE, list_role_group_correction_lines, record_role_group_correction, review_role_group_correction,
    role_group_correction_needs_review, role_group_correction_snapshot,
)
from apps.hr.services.payroll_role_groups import RoleGroupError
from apps.hr.services.payroll_slip import get_payroll_slip
from apps.hr.services.payroll_tax_import import (
    MAX_CSV_BYTES as MAX_TAX_CSV_BYTES, TAX_IMPORT_COLUMNS, commit_payroll_tax_import, preflight_payroll_tax_import,
)
from apps.hr.services.performance_inputs import performance_sources_need_review
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _id, _private_csv, _private_export_status, _query, _text, preview_endpoint,
)
from apps.pm.tests.schedule_preview_urls import _local_datetime
from kit.money import fmt


def _month(value):
    month = _date(value)
    if month.day != 1:
        raise PreviewRequestError(400)
    return month


def _ids(items):
    if type(items) is not list or len(items) > 80:
        raise PreviewRequestError(400)
    return [_id(item) for item in items]


def _origin(data, system):
    return FeedbackSource(system, _text(data["source_record_key"], 128), _text(data["source_version_key"], 64))


def _wage_response(action, status=200):
    try:
        payload = action()
    except (AttendanceLiveEvidenceError, WageCalculationError) as error:
        # 与导入预检一样返回可处理的业务校验结果，平台 HTTP 错误仍使用统一信封。
        return JsonResponse({"wage_validation": error.code})
    except RoleGroupError as error:
        return _role_group_error_response(error)
    return JsonResponse(payload, status=status)


def _role_group_error_response(error):
    return JsonResponse({"role_group_validation": error.code, "role_group_message": error.message})


def _row(row):
    amounts = payroll_amounts(row)
    latest_tax = row.taxinput_entries.order_by("-revision_no").first()
    payment = row.paymentfeedback_entries.order_by("-revision_no").first()
    return {"id": row.pk, "employment_id": row.employment_id, "employee_id": row.employee_id, "employee_no": row.employee_no_snapshot,
            "employee_name": row.employee_name_snapshot, "status_code": row.status_code, "gross_amount": amounts.get("gross_amount"),
            "net_amount": amounts.get("net_amount"), "incomplete_reason": row.incomplete_reason,
            "gross_fingerprint": row.gross_fingerprint or None, "latest_tax_id": latest_tax.pk if latest_tax else None,
            "attendance_live_evidence_needs_review": getattr(row, "attendance_live_evidence_needs_review", False),
            "payment_status": payment.get_payment_status_code_display() if payment else None}


def _performance_option(row):
    binding, source = row.member_plan, row.performance_input
    room = binding.project_room if binding else None
    return {
        "id": row.pk, "employment_id": row.employment_id, "label": f"{row.get_category_code_display()} · #{row.pk} V{row.revision_no}",
        "project_room_id": room.pk if room else None, "project_room_label": f"{room.project.name} · {room.room.name}" if room else None,
        "role_code": binding.role_code if binding else None, "role_merge_policy": row.plan_version.role_merge_policy if row.plan_version_id else None,
        "business_period_start": source.business_period_start if source else None,
        "business_period_end": source.business_period_end if source else None,
    }


def _adjustment_option(row):
    latest = not hasattr(row, "successor") and row.status_code != RecordStatus.VOID
    is_attendance = row.source_system_code == ATTENDANCE_DELTA_SOURCE
    adopted = row.attendance_adopted if is_attendance else row.adopted
    group_stale = (latest and not adopted and row.source_system_code == ROLE_GROUP_DELTA_SOURCE
                   and role_group_correction_needs_review(row))
    attendance_stale = latest and not adopted and is_attendance and attendance_correction_needs_review(row)
    stale = row.stale_delta or row.stale_linked or group_stale or attendance_stale
    return {"id": row.pk, "employment_id": row.employment_id, "status_code": row.status_code,
            "category": row.adjustment_category_code, "amount": payroll_adjustment_amount(row), "reason": row.reason,
            "current": latest and not stale, "needs_review": latest and not adopted and stale,
            "job_label": f"{row.employment.employee.full_name} · {row.employment.employee_no}",
            "original_label": _original_label(row.original_payroll_record) if row.original_payroll_record_id else None,
            "label": _adjustment_label(row)}


@preview_endpoint("GET")
def context(request):
    query = _query(request, {"period_month"})
    month = _month(query.get("period_month"))
    until = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    jobs = Employment.objects.filter(status_code=RecordStatus.CONFIRMED, hired_on__lt=until).filter(
        Q(left_on__isnull=True) | Q(left_on__gte=month),
    ).select_related("employee").order_by("employee__full_name", "-hired_on", "pk")
    batches = PayrollBatch.objects.filter(period_month=month).order_by("-id")
    confirmed_attendance = AttendanceMonth.objects.filter(period_month=month, status_code=RecordStatus.CONFIRMED)
    latest_attendance = confirmed_attendance.filter(
        employee_id=OuterRef("employee_id"), employment_id=OuterRef("employment_id"),
        revision_no__gt=OuterRef("revision_no"),
    )
    attendance = confirmed_attendance.filter(
        employment_id__isnull=False,
    ).filter(~Exists(latest_attendance), ~attendance_live_evidence_needs_review("pk")).order_by("-revision_no", "pk")
    confirmed_results = PerformanceItem.objects.filter(status_code=RecordStatus.CONFIRMED)
    latest_results = ~Exists(confirmed_results.filter(item_key=OuterRef("item_key"), revision_no__gt=OuterRef("revision_no")))
    results = confirmed_results.filter(latest_results, ~performance_sources_need_review("performance_input_id"),
                                       period_month=month).select_related(
        "member_plan__project_room__project", "member_plan__project_room__room", "performance_input", "plan_version",
    ).order_by("-revision_no", "pk")
    newer_delta_result = confirmed_results.filter(item_key=OuterRef("revised_performance_item__item_key"),
                                                   revision_no__gt=OuterRef("revised_performance_item__revision_no"))
    stale_delta = Exists(newer_delta_result) | performance_sources_need_review("revised_performance_item__performance_input_id")
    adopted_adjustment = PayrollRecord.objects.filter(lines__adjustment_id=OuterRef("pk"), gross_confirmed_at__isnull=False)
    adopted_attendance = adopted_adjustment.exclude(Q(status_code=RecordStatus.VOID) | Q(batch__status_code=RecordStatus.VOID))
    adjustments = PayrollAdjustment.objects.filter(period_month=month).select_related(
        "employment__employee", "original_payroll_record__batch", "revised_performance_item", "successor", "special_event", "violation_party__violation__project",
    ).annotate(stale_delta=stale_delta, stale_linked=linked_adjustment_needs_review(), adopted=Exists(adopted_adjustment),
               attendance_adopted=Exists(adopted_attendance)).order_by("-id")
    socials = SocialInput.objects.filter(period_month=month, status_code=RecordStatus.CONFIRMED).order_by("-revision_no", "pk")
    rows = PayrollRecord.objects.filter(batch__period_month=month).annotate(
        attendance_live_evidence_needs_review=Q(gross_confirmed_at__isnull=True)
        & attendance_live_evidence_needs_review("attendance_month_id"),
    ).order_by("employee_name_snapshot", "id")
    return JsonResponse({
        "jobs": [{"id": row.pk, "employee_id": row.employee_id, "label": f"{row.employee.full_name} · {row.employee_no}"} for row in jobs[:MAX_ROWS]],
        "batches": [{"id": row.pk, "label": f"{row.batch_code} · V{row.revision_no}", "closed": bool(row.closed_at),
                     "kind": row.batch_kind_code, "batch_code": row.batch_code, "business_period_start": row.business_period_start,
                     "business_period_end": row.business_period_end, "status_code": row.status_code,
                     "current": not hasattr(row, "successor")} for row in batches[:MAX_ROWS]],
        "attendance": [{"id": row.pk, "employment_id": row.employment_id,
                        "label": f"出勤 V{row.revision_no} · {row.credited_units}/{row.required_units} {row.get_unit_code_display()}"}
                        for row in attendance[:MAX_ROWS]],
        "performance": [_performance_option(row) for row in results[:MAX_ROWS]],
        "adjustments": [_adjustment_option(row) for row in adjustments[:MAX_ROWS]],
        "socials": [{"id": row.pk, "employee_id": row.employee_id, "label": f"社保 V{row.revision_no} · {row.source_record_key}"}
                    for row in socials[:MAX_ROWS]],
        "rows": [{**_row(row), "batch_id": row.batch_id} for row in rows[:MAX_ROWS]],
    })


def _original_label(row):
    return f"{row.employee_name_snapshot} · {row.employee_no_snapshot} · {row.batch.batch_code} V{row.batch.revision_no}"


def _adjustment_origin(row):
    if row.special_event_id:
        return special_label(row.special_event)
    if row.violation_party_id:
        return violation_label(row.violation_party)
    return None


def _adjustment_label(row):
    if row.source_system_code == ATTENDANCE_DELTA_SOURCE:
        return f"出勤更正补差 · V{row.revision_no}"
    if row.source_system_code == ROLE_GROUP_DELTA_SOURCE:
        return f"互斥角色组补差 · V{row.revision_no}"
    if row.revised_performance_item_id:
        return f"绩效补差 · 结果 V{row.revised_performance_item.revision_no}"
    category = row.get_adjustment_category_code_display()
    if row.special_event_id or row.violation_party_id:
        return f"{category} · {_adjustment_origin(row)} · 调整 V{row.revision_no}"
    return f"{category} · {row.source_record_key} V{row.revision_no}"


@preview_endpoint("GET")
def history(request):
    query = _query(request, {"period_month"})
    rows = PayrollRecord.objects.filter(batch__period_month=_month(query.get("period_month")),
        status_code=RecordStatus.CONFIRMED, gross_confirmed_at__isnull=False,
    ).select_related("batch").order_by("employee_name_snapshot", "-id")
    return JsonResponse({"items": [{"id": row.pk, "employment_id": row.employment_id, "label": _original_label(row)}
                                   for row in rows[:MAX_ROWS]]})


@preview_endpoint("GET")
def employee_month_summary(request):
    """按一个稳定员工和工资归属月核对各任用结果。"""
    query = _query(request, {"employee_id", "period_month"})
    try:
        employee_id = _id(int(query.get("employee_id", "")))
    except ValueError:
        raise PreviewRequestError(400) from None
    summary = get_employee_month_payroll_summary(employee_id=employee_id, period_month=_month(query.get("period_month")))
    return JsonResponse(summary, headers={"Cache-Control": "private, no-store"})


@preview_endpoint("GET")
def employee_month_options(request):
    """按本月任用及已登记工资查询可选员工。"""
    query = _query(request, {"period_month", "q"})
    options = list_employee_month_payroll_options(period_month=_month(query.get("period_month")), q=query.get("q", ""))
    return JsonResponse(options, headers={"Cache-Control": "private, no-store"})


@preview_endpoint("GET")
def month_payment(request):
    """按工资归属月查看应发人员与实际付款回执。"""
    query = _query(request, {"period_month", "page"})
    raw_page = query.get("page", "1")
    if not raw_page.isascii() or not raw_page.isdecimal() or len(raw_page) > 9:
        raise PreviewRequestError(400)
    return _private_export_status(get_month_payment_overview(
        period_month=_month(query.get("period_month")), page=int(raw_page),
    ))


@preview_endpoint("GET", "POST")
def performance_corrections(request):
    if request.method == "GET":
        query = _query(request, {"period_month"})
        rows = list_performance_correction_lines(_month(query.get("period_month")))
        return JsonResponse({"items": [{
            "id": line.pk, "label": f"{_original_label(line.payroll_record)} · 绩效 V{line.performance_item.revision_no} · 明细 #{line.pk}",
        } for line in rows[:MAX_ROWS]]})
    data = _body(request, {"original_line_id", "revised_item_id", "period_month", "reason"}, {"replace_pending_id"})
    row = record_performance_correction(
        original_line_id=_id(data["original_line_id"]), revised_item_id=_id(data["revised_item_id"]),
        period_month=_month(data["period_month"]), reason=_text(data["reason"], 2000),
        replace_pending_id=_id(data["replace_pending_id"]) if "replace_pending_id" in data else None,
    )
    return JsonResponse({"id": row.pk}, status=201)


@preview_endpoint("GET")
def performance_correction_review(request, original_line_id):
    _query(request, set())
    review = review_performance_correction(_id(original_line_id))
    old = review.line.performance_item
    return JsonResponse({
        "original_label": _original_label(review.line.payroll_record), "original_item_id": old.pk,
        "original_revision": old.revision_no, "original_input_id": old.performance_input_id,
        "original_amount": fmt(review.original_amount), "baseline_item_id": review.baseline_item_id,
        "baseline_amount": fmt(review.baseline_amount), "revised_item_id": review.revised.pk,
        "revised_revision": review.revised.revision_no, "revised_input_id": review.revised.performance_input_id,
        "revised_amount": fmt(review.revised_amount), "delta": fmt(review.delta),
        "business_period_start": review.revised.performance_input.business_period_start,
        "business_period_end": review.revised.performance_input.business_period_end,
        "pending_id": review.pending.pk if review.pending else None,
        "pending_is_current": bool(review.pending and review.pending.revised_performance_item_id == review.revised.pk),
        "waiting_for_payroll": review.waiting_for_payroll, "manual_corrections": review.manual_corrections,
        "can_record": bool(review.delta and not review.waiting_for_payroll
                           and (not review.pending or review.pending.revised_performance_item_id != review.revised.pk)),
    })


@preview_endpoint("GET", "POST")
def role_group_corrections(request):
    if request.method == "GET":
        query = _query(request, {"period_month"})
        rows = list_role_group_correction_lines(_month(query.get("period_month")))
        items = []
        for line in rows[:MAX_ROWS]:
            group = line.source_snapshot["role_group"]
            room = line.performance_item.member_plan.project_room
            label = f"{_original_label(line.payroll_record)} · {group['policy_code']} · {room.project.name} · {room.room.name} · 明细 #{line.pk}"
            items.append({"id": line.pk, "label": label})
        return JsonResponse({"items": items})
    _query(request, set())
    data = _body(request, {"original_line_id", "period_month", "reason", "preview_token"}, {"replace_pending_id"})

    def register():
        row = record_role_group_correction(
            original_line_id=_id(data["original_line_id"]), period_month=_month(data["period_month"]),
            reason=_text(data["reason"], 2000), preview_token=_text(data["preview_token"], 64),
            replace_pending_id=_id(data["replace_pending_id"]) if "replace_pending_id" in data else None,
        )
        return {"id": row.pk, "status_code": row.status_code}

    return _wage_response(register, status=201)


@preview_endpoint("GET")
def role_group_correction_review(request, original_line_id):
    _query(request, set())

    def preview():
        review = review_role_group_correction(_id(original_line_id))
        return {
            "original_line_id": review.line.pk, "original_payroll_id": review.line.payroll_record_id,
            "original": review.original, "current": review.current,
            "original_amount": fmt(review.original_amount), "baseline_amount": fmt(review.baseline_amount),
            "revised_amount": fmt(review.revised_amount), "delta_amount": fmt(review.delta),
            "minimum_period_month": review.minimum_period_month, "preview_token": review.preview_token,
            "pending_id": review.pending.pk if review.pending else None, "pending_is_current": review.pending_is_current,
            "waiting_for_payroll": review.waiting_for_payroll, "manual_corrections": review.manual_corrections,
            "can_submit": review.can_submit,
        }

    return _wage_response(preview)


@preview_endpoint("GET", "POST")
def attendance_corrections(request):
    """按原工资月定位出勤行，或明确登记经核对的剩余正差。"""
    if request.method == "GET":
        query = _query(request, {"period_month"})
        rows = list_attendance_correction_lines(_month(query.get("period_month")))
        items = [{"id": line.pk, "label": f"{_original_label(line.payroll_record)} · 出勤明细 #{line.pk}"} for line in rows[:MAX_ROWS]]
        return JsonResponse({"items": items}, headers={"Cache-Control": "private, no-store"})
    _query(request, set())
    data = _body(request, {"original_line_id", "period_month", "reason", "preview_token"}, {"replace_pending_id", "void_pending"})
    row = record_attendance_correction(
        original_line_id=_id(data["original_line_id"]), period_month=_month(data["period_month"]),
        reason=_text(data["reason"], 2000), preview_token=_text(data["preview_token"], 64),
        replace_pending_id=_id(data["replace_pending_id"]) if "replace_pending_id" in data else None,
        void_pending=data.get("void_pending", False),
    )
    return JsonResponse({"id": row.pk, "status_code": row.status_code}, status=201, headers={"Cache-Control": "private, no-store"})


@preview_endpoint("GET")
def attendance_correction_review(request, original_line_id):
    _query(request, set())
    review = review_attendance_correction(_id(original_line_id))
    return JsonResponse({
        "original_line_id": review.line.pk, "original_payroll_id": review.line.payroll_record_id,
        "original_attendance_id": review.original.pk, "original_attendance_revision": review.original.revision_no,
        "revised_attendance_id": review.revised.pk, "revised_attendance_revision": review.revised.revision_no,
        "original_amount": fmt(review.original_amount), "baseline_amount": fmt(review.baseline_amount),
        "revised_amount": fmt(review.revised_amount), "delta_amount": fmt(review.delta),
        "minimum_period_month": review.minimum_period_month, "preview_token": review.preview_token,
        "pending_id": review.pending.pk if review.pending else None,
        "pending_period_month": review.pending.period_month if review.pending else None,
        "pending_is_current": review.pending_is_current, "waiting_for_payroll": review.waiting_for_payroll,
        "manual_corrections": review.manual_corrections, "can_submit": review.can_submit, "can_void_pending": review.can_void_pending,
    }, headers={"Cache-Control": "private, no-store"})


@preview_endpoint("GET")
def details(request, payroll_id):
    _query(request, set())
    row = PayrollRecord.objects.select_related("batch").filter(pk=_id(payroll_id)).first()
    if not row:
        raise PreviewRequestError(404)
    lines, role_group_corrections, attendance_adjustments = [], [], []
    for item in row.lines.select_related("adjustment"):
        calculation = payroll_line_details(item)
        lines.append({"code": item.line_code, "amount": calculation.pop("amount"), "source": item.source_snapshot,
                      "wage_standard_id": item.wage_standard_id, "calculation": calculation if item.line_code == "ATTENDANCE" else None})
        if item.adjustment_id and item.adjustment.source_system_code == ROLE_GROUP_DELTA_SOURCE:
            role_group_corrections.append(role_group_correction_snapshot(item.adjustment))
        if item.adjustment_id and item.adjustment.source_system_code == ATTENDANCE_DELTA_SOURCE:
            attendance_adjustments.append(attendance_correction_snapshot(item.adjustment))
    return JsonResponse({"record": _row(row), "lines": lines,
                         "handoff": payroll_finance_handoff(row) if row.gross_confirmed_at else None,
                         "performance_role_groups": payroll_role_group_snapshot(row),
                         "role_group_corrections": role_group_corrections, "attendance_corrections": attendance_adjustments},
                        headers={"Cache-Control": "private, no-store"})


@preview_endpoint("GET")
def confirmed_slip(request, payroll_id):
    """读取单个已确认工资版本的最小核对内容。"""
    _query(request, set())
    return JsonResponse(get_payroll_slip(payroll_id=_id(payroll_id)), headers={"Cache-Control": "private, no-store"})


@preview_endpoint("GET")
def wage_segments(request):
    fields = {"batch_id", "employment_id", "attendance_id"}
    data = _query(request, fields)
    try:
        selections = {field: _id(int(data.get(field, ""))) for field in fields}
    except ValueError:
        raise PreviewRequestError(400) from None
    return _wage_response(lambda: get_payroll_wage_segments(**selections))


@preview_endpoint("GET")
def source_readiness(request):
    data = _query(request, {"batch_id", "employment_id"})
    try:
        selections = {field: _id(int(data.get(field, ""))) for field in ("batch_id", "employment_id")}
    except ValueError:
        raise PreviewRequestError(400) from None
    return _private_export_status(get_payroll_readiness(**selections))


@preview_endpoint("GET")
def source_readiness_options(request):
    data = _query(request, {"batch_id", "q"})
    try:
        batch_id = _id(int(data.get("batch_id", "")))
    except ValueError:
        raise PreviewRequestError(400) from None
    query = _text(data.get("q", ""), 128, blank=True).strip()
    return _private_export_status(list_payroll_readiness_options(batch_id=batch_id, query=query))


@preview_endpoint("GET")
def batch_readiness_coverage(request, batch_id):
    data = _query(request, {"q", "state", "page"})
    raw_page = data.get("page", "1")
    if not raw_page.isascii() or not raw_page.isdecimal() or len(raw_page) > 9:
        raise PreviewRequestError(400)
    return _private_export_status(get_payroll_batch_coverage(
        batch_id=_id(batch_id), query=_text(data.get("q", ""), 128, blank=True).strip(),
        state=_text(data.get("state", ""), 32, blank=True).strip(), page=int(raw_page),
    ))


@preview_endpoint("POST")
def create_batch(request):
    data = _body(request, {"batch_code", "period_month", "business_period_start", "business_period_end"},
                 {"batch_kind_code", "supersedes_id", "change_reason"})
    row = create_payroll_batch(batch_code=_text(data["batch_code"], 32), period_month=_month(data["period_month"]),
                               business_period_start=_date(data["business_period_start"]), business_period_end=_date(data["business_period_end"]),
                               batch_kind_code=_text(data.get("batch_kind_code", "REGULAR"), 32),
                               supersedes_id=_id(data["supersedes_id"]) if "supersedes_id" in data else None,
                               change_reason=_text(data.get("change_reason", ""), 2000, blank=True))
    return JsonResponse({"id": row.pk}, status=201)


@preview_endpoint("POST")
def performance_role_groups(request):
    data = _body(request, {"batch_id", "employment_id", "performance_role_groups"})
    return _wage_response(lambda: preview_payroll_role_groups(
        batch_id=_id(data["batch_id"]), employment_id=_id(data["employment_id"]),
        performance_role_groups=data["performance_role_groups"],
    ))


@preview_endpoint("GET")
def gross_handoff_status(request, batch_id):
    """只读取所选批次版本的交接资格。"""
    _query(request, set())
    return _private_export_status(get_payroll_gross_handoff_status(batch_id=_id(batch_id)))


@preview_endpoint("GET")
def net_archive_status(request, batch_id):
    _query(request, set())
    return _private_export_status(get_payroll_net_archive_status(batch_id=_id(batch_id)))


@preview_endpoint("GET")
def net_archive_csv(request, batch_id):
    _query(request, set())
    batch_id = _id(batch_id)
    return _private_csv(export_payroll_net_archive_csv(batch_id=batch_id), f"payroll-net-archive-{batch_id}.csv")


@preview_endpoint("GET")
def batch_reconciliation(request, batch_id):
    """按指定工资批次版本读取确认进度和已冻结金额。"""
    _query(request, set())
    return JsonResponse(get_payroll_batch_reconciliation(batch_id=_id(batch_id)), headers={"Cache-Control": "private, no-store"})


@preview_endpoint("GET")
def gross_handoff_csv(request, batch_id):
    """隔离预览按所选批次版本交付已冻结应发。"""
    _query(request, set())
    batch_id = _id(batch_id)
    content = export_payroll_gross_handoff_csv(batch_id=batch_id)
    return _private_csv(content, f"payroll-gross-{batch_id}.csv")


@preview_endpoint("POST")
def prepare(request):
    data = _body(request, {"batch_id", "employment_id", "performance_ids", "adjustment_ids"},
                 {"attendance_id", "performance_merge_basis", "segment_allocations", "performance_role_groups",
                  "performance_role_group_preview_token"})
    raw = data.get("segment_allocations", [])
    if type(raw) is not list or len(raw) > 31:
        raise PreviewRequestError(400)
    fields = {"wage_standard_id", "valid_from", "valid_to", "required_units", "credited_units",
              "prorated_base", "fixed_amount", "source_reference"}
    allocations = []
    for item in raw:
        if type(item) is not dict or set(item) != fields:
            raise PreviewRequestError(400)
        allocations.append(WageSegmentAllocation(
            _id(item["wage_standard_id"]), _date(item["valid_from"]), _date(item["valid_to"]),
            _text(item["required_units"], 24), _text(item["credited_units"], 24),
            _text(item["prorated_base"], 40) if item["prorated_base"] is not None else None,
            _text(item["fixed_amount"], 40) if item["fixed_amount"] is not None else None,
            _text(item["source_reference"], 255),
        ))
    groups = data.get("performance_role_groups", [])
    token = data.get("performance_role_group_preview_token")
    if groups and (not isinstance(token, str) or len(token) != 64):
        return _role_group_error_response(RoleGroupError("role_group_preview_required"))
    selections = {
        "batch_id": _id(data["batch_id"]), "employment_id": _id(data["employment_id"]),
        "attendance_id": _id(data["attendance_id"]) if "attendance_id" in data else None,
        "performance_ids": _ids(data["performance_ids"]), "adjustment_ids": _ids(data["adjustment_ids"]),
        "segment_allocations": allocations,
        "performance_merge_basis": _text(data.get("performance_merge_basis", ""), 2000, blank=True),
        "performance_role_groups": groups,
        "performance_role_group_preview_token": token,
    }
    return _wage_response(lambda: _row(prepare_payroll(**selections)), status=201)

@preview_endpoint("POST")
def adjustment(request):
    data = _body(request, {"employment_id", "period_month", "category_code", "amount", "reason"},
                 {"source_record_key", "source_version_key", "special_event_id", "violation_party_id", "original_payroll_id", "supersedes_id"})
    related = {key: _id(data[key]) for key in ("special_event_id", "violation_party_id", "original_payroll_id", "supersedes_id") if key in data}
    manual_fields = {"source_record_key", "source_version_key"}
    supplied = manual_fields.intersection(data)
    if supplied and supplied != manual_fields or not supplied and not {"special_event_id", "violation_party_id"}.intersection(related):
        raise PreviewRequestError(400)
    row = record_payroll_adjustment(employment_id=_id(data["employment_id"]), period_month=_month(data["period_month"]),
                                    category_code=_text(data["category_code"], 32), amount=_text(data["amount"], 40),
                                    reason=_text(data["reason"], 2000), source=_origin(data, "MANUAL") if supplied else None, **related)
    return JsonResponse({"id": row.pk}, status=201)


@preview_endpoint("GET")
def adjustment_sources(request):
    query = _query(request, {"employment_id", "period_month"})
    try:
        employment_id = _id(int(query.get("employment_id", "")))
    except ValueError:
        raise PreviewRequestError(400) from None
    return JsonResponse(list_payroll_adjustment_sources(employment_id=employment_id,
                                                        period_month=_month(query.get("period_month")), limit=MAX_ROWS))


@preview_endpoint("POST")
def confirm_adjustment(request, adjustment_id):
    _body(request, set())
    row = confirm_payroll_adjustment(_id(adjustment_id))
    return JsonResponse({"id": row.pk})


@preview_endpoint("POST")
def confirm_gross(request, payroll_id):
    _body(request, set())
    return _wage_response(lambda: payroll_finance_handoff(confirm_payroll_gross(_id(payroll_id))))


@preview_endpoint("POST")
def tax(request, payroll_id):
    data = _body(request, {"gross_fingerprint", "tax_amount", "source_record_key", "source_version_key"}, {"supersedes_id", "correction_reason"})
    row = record_tax_feedback(payroll_id=_id(payroll_id), gross_fingerprint=_text(data["gross_fingerprint"], 64),
                              tax_amount=_text(data["tax_amount"], 40), source=_origin(data, "FINANCE"),
                              supersedes_id=_id(data["supersedes_id"]) if "supersedes_id" in data else None,
                              correction_reason=_text(data.get("correction_reason", ""), 2000, blank=True))
    return JsonResponse({"id": row.pk}, status=201)


@preview_endpoint("GET")
def tax_import_template(request):
    _query(request, set())
    return _private_csv("\ufeff" + ",".join(TAX_IMPORT_COLUMNS) + "\r\n", "mboss-payroll-tax-v1.csv")


def _tax_import_request(request, *, commit=False):
    _query(request, set())
    required = {"batch_id", "source_record_key", "source_version_key", "csv_text"}
    if commit:
        required.add("preview_token")
    data = _body(request, required, {"source_reference"}, max_bytes=2 * MAX_TAX_CSV_BYTES + 4096)
    inputs = {"batch_id": _id(data["batch_id"]), "source_record_key": _text(data["source_record_key"], 128),
              "source_version_key": _text(data["source_version_key"], 64), "csv_text": data["csv_text"],
              "source_reference": _text(data["source_reference"], 255) if "source_reference" in data else None}
    report = commit_payroll_tax_import(**inputs, preview_token=_text(data["preview_token"], 64)) if commit else preflight_payroll_tax_import(**inputs)
    return JsonResponse(report, headers={"Cache-Control": "private, no-store"})


@preview_endpoint("POST")
def tax_import_preflight(request):
    return _tax_import_request(request)


@preview_endpoint("POST")
def tax_import_commit(request):
    return _tax_import_request(request, commit=True)


@preview_endpoint("POST")
def confirm_net(request, payroll_id):
    data = _body(request, {"social_input_id", "tax_input_id"}, {"personal_social_amount", "social_allocation_note"})
    row = confirm_payroll_net(_id(payroll_id), social_input_id=_id(data["social_input_id"]), tax_input_id=_id(data["tax_input_id"]),
                             personal_social_amount=_text(data["personal_social_amount"], 40) if "personal_social_amount" in data else None,
                             social_allocation_note=_text(data.get("social_allocation_note", ""), 2000, blank=True))
    return JsonResponse(_row(row))


@preview_endpoint("POST")
def close(request, batch_id):
    _body(request, set())
    row = close_payroll_batch(_id(batch_id))
    return JsonResponse({"id": row.pk})


@preview_endpoint("POST")
def payment(request, payroll_id):
    data = _body(request, {"payment_status_code", "occurred_at", "source_record_key", "source_version_key"},
                 {"payment_amount", "supersedes_id", "correction_reason"})
    row = record_payment_feedback(payroll_id=_id(payroll_id), payment_status_code=_text(data["payment_status_code"], 32),
                                  occurred_at=_local_datetime(data["occurred_at"]), source=_origin(data, "FINANCE"),
                                  payment_amount=_text(data["payment_amount"], 40) if "payment_amount" in data else None,
                                  supersedes_id=_id(data["supersedes_id"]) if "supersedes_id" in data else None,
                                  correction_reason=_text(data.get("correction_reason", ""), 2000, blank=True))
    return JsonResponse({"id": row.pk}, status=201)


urlpatterns = [
    path("api/preview/payroll/", context),
    path("api/preview/payroll/performance-role-groups/", performance_role_groups),
    path("api/preview/payroll/history/", history),
    path("api/preview/payroll/employee-month/", employee_month_summary),
    path("api/preview/payroll/employee-month/options/", employee_month_options),
    path("api/preview/payroll/month-payment/", month_payment),
    path("api/preview/payroll/performance-corrections/", performance_corrections),
    path("api/preview/payroll/performance-corrections/<int:original_line_id>/", performance_correction_review),
    path("api/preview/payroll/attendance-corrections/", attendance_corrections),
    path("api/preview/payroll/attendance-corrections/<int:original_line_id>/review/", attendance_correction_review),
    path("api/preview/payroll/role-group-corrections/", role_group_corrections),
    path("api/preview/payroll/role-group-corrections/<int:original_line_id>/review/", role_group_correction_review),
    path("api/preview/payroll/wage-segments/", wage_segments),
    path("api/preview/payroll/source-readiness/", source_readiness),
    path("api/preview/payroll/source-readiness/options/", source_readiness_options),
    path("api/preview/payroll/batches/", create_batch),
    path("api/preview/payroll/batches/<int:batch_id>/reconciliation/", batch_reconciliation),
    path("api/preview/payroll/batches/<int:batch_id>/readiness-coverage/", batch_readiness_coverage),
    path("api/preview/payroll/batches/<int:batch_id>/gross-handoff/", gross_handoff_status),
    path("api/preview/payroll/batches/<int:batch_id>/gross-handoff.csv", gross_handoff_csv),
    path("api/preview/payroll/batches/<int:batch_id>/net-archive/", net_archive_status),
    path("api/preview/payroll/batches/<int:batch_id>/net-archive.csv", net_archive_csv),
    path("api/preview/payroll/batches/<int:batch_id>/close/", close),
    path("api/preview/payroll/prepare/", prepare),
    path("api/preview/payroll/adjustments/", adjustment),
    path("api/preview/payroll/adjustments/sources/", adjustment_sources),
    path("api/preview/payroll/adjustments/<int:adjustment_id>/confirm/", confirm_adjustment),
    path("api/preview/payroll/<int:payroll_id>/", details),
    path("api/preview/payroll/<int:payroll_id>/slip/", confirmed_slip),
    path("api/preview/payroll/<int:payroll_id>/gross/", confirm_gross),
    path("api/preview/payroll/<int:payroll_id>/tax/", tax),
    path("api/preview/payroll/tax-import/template/", tax_import_template),
    path("api/preview/payroll/tax-import/preflight/", tax_import_preflight),
    path("api/preview/payroll/tax-import/commit/", tax_import_commit),
    path("api/preview/payroll/<int:payroll_id>/net/", confirm_net),
    path("api/preview/payroll/<int:payroll_id>/payment/", payment),
]
