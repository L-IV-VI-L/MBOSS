"""列出选定工资批次版本的任用覆盖与下一步待办。"""

from django.core.exceptions import ValidationError
from django.db.models import Case, Count, Exists, F, FilteredRelation, OuterRef, Q, Subquery, Value, When

from apps.hr.models import Employment, RecordStatus
from apps.hr.payroll_models import PayrollBatch, PayrollRecord, TaxInput
from apps.hr.services.payroll import _record
from apps.hr.services.payroll_readiness import _corrections, _gross, _net, _trial


PAGE_SIZE = 20
COVERAGE_STATES = (
    "NOT_TRIED", "DRAFT_INCOMPLETE", "GROSS_PENDING", "TAX_PENDING", "NET_PENDING", "NET_CONFIRMED", "VOID", "UNMATCHED",
)


def _unmatched_records(batch, query):
    rows = batch.records.filter(employment__isnull=True)
    if query:
        rows = rows.filter(Q(employee_name_snapshot__icontains=query) | Q(employee__full_name__icontains=query))
    return rows


def _coverage_candidates(batch, query):
    # 每个任用至多匹配所选批次的一条工资，其他版本不参与覆盖或税额判断。
    rows = Employment.objects.filter(status_code=RecordStatus.CONFIRMED).alias(
        chosen=FilteredRelation("payroll_records", condition=Q(payroll_records__batch_id=batch.pk)),
    )
    relevant = Q(chosen__isnull=False)
    if batch.batch_kind_code == PayrollBatch.Kind.SUPPLEMENT:
        relevant |= Exists(_corrections(batch).filter(employment_id=OuterRef("pk")))
    else:
        relevant |= Q(hired_on__lt=batch.business_period_end) & (
            Q(left_on__isnull=True) | Q(left_on__gte=batch.business_period_start)
        )
    rows = rows.filter(relevant)
    if query:
        rows = rows.filter(Q(employee__full_name__icontains=query) | Q(employee_no__icontains=query))
    newest_tax = TaxInput.objects.filter(
        payroll_record_id=OuterRef("chosen__pk"), status_code=RecordStatus.CONFIRMED,
    ).order_by("-revision_no", "-pk").values("gross_fingerprint")[:1]
    return rows.alias(newest_tax_fingerprint=Subquery(newest_tax)).annotate(
        payroll_id=F("chosen__pk"),
        coverage_state=Case(
            When(chosen__isnull=True, then=Value("NOT_TRIED")),
            When(Q(chosen__status_code=RecordStatus.VOID) | Value(batch.status_code == RecordStatus.VOID), then=Value("VOID")),
            When(chosen__status_code=RecordStatus.CONFIRMED, then=Value("NET_CONFIRMED")),
            When(chosen__amount_ciphertext__isnull=True, then=Value("DRAFT_INCOMPLETE")),
            When(chosen__gross_confirmed_at__isnull=True, then=Value("GROSS_PENDING")),
            When(newest_tax_fingerprint=F("chosen__gross_fingerprint"), then=Value("NET_PENDING")),
            default=Value("TAX_PENDING"),
        ),
    )


def _next_stage(batch, job, row, editable):
    if row is not None and row.gross_confirmed_at:
        return _net(batch, job, row, editable)
    if row is not None and row.amount_ciphertext:
        return _gross(batch, row, editable)
    return _trial(batch, job, row, editable)


def _page_rows(batch, candidates, state, start, editable):
    rows = candidates if not state else candidates.filter(coverage_state=state)
    values = list(rows.select_related("employee").order_by("employee__full_name", "employee_no", "pk")[start:start + PAGE_SIZE])
    records = batch.records.in_bulk({job.payroll_id for job in values if job.payroll_id is not None})
    result = []
    for job in values:
        row = records.get(job.payroll_id)
        stage = None
        if editable and job.coverage_state not in {"NET_CONFIRMED", "VOID"}:
            stage = _next_stage(batch, job, row, editable)
        result.append({
            "employment_id": job.pk, "employee_name": job.employee.full_name, "employee_no": job.employee_no,
            "payroll_id": job.payroll_id, "state_code": job.coverage_state,
            "next_stage": {key: stage[key] for key in ("stage_code", "status_code", "issues")} if stage else None,
        })
    return result


def _page_unmatched(rows, start):
    return [{
        "employment_id": None, "employee_name": row.employee_name_snapshot, "employee_no": None,
        "payroll_id": row.pk, "state_code": "UNMATCHED", "next_stage": None,
    } for row in rows.only("employee_name_snapshot").order_by("employee_name_snapshot", "pk")[start:start + PAGE_SIZE]]


def get_payroll_batch_coverage(*, batch_id, query="", state="", page=1):
    """先按批次、筛选及页码缩小数据库范围，只复核当前页的来源。"""
    if state not in (*COVERAGE_STATES, "") or type(page) is not int or page < 1:
        raise ValidationError("请选择有效的处理进度和页码。")
    batch = _record(PayrollBatch.objects.all(), pk=batch_id)
    candidates = _coverage_candidates(batch, query)
    unmatched = _unmatched_records(batch, query)
    counts = dict.fromkeys(COVERAGE_STATES, 0)
    counts.update({
        item["coverage_state"]: item["count"]
        for item in candidates.order_by().values("coverage_state").annotate(count=Count("pk"))
    })
    counts["UNMATCHED"] = unmatched.count()
    candidate_count = sum(counts[code] for code in COVERAGE_STATES if code != "UNMATCHED")
    filtered_count = counts[state] if state else candidate_count
    page = min(page, max(1, (filtered_count + PAGE_SIZE - 1) // PAGE_SIZE))
    start = (page - 1) * PAGE_SIZE
    current = not hasattr(batch, "successor")
    editable = current and batch.status_code == RecordStatus.DRAFT
    items = _page_unmatched(unmatched, start) if state == "UNMATCHED" else _page_rows(batch, candidates, state, start, editable)
    return {
        "batch_id": batch.pk, "batch_code": batch.batch_code, "batch_revision": batch.revision_no,
        "batch_kind_code": batch.batch_kind_code, "status_code": batch.status_code, "current": current, "editable": editable,
        "period_month": batch.period_month, "business_period_start": batch.business_period_start,
        "business_period_end": batch.business_period_end,
        "candidate_count": candidate_count, "filtered_count": filtered_count, "counts": counts,
        "page": page, "page_size": PAGE_SIZE, "items": items,
    }
