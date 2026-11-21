"""按稳定员工标识核对月度工资，并保留各任用与批次版本。"""

from calendar import monthrange
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import localcontext

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.hr.models import Employee, Employment, PayrollBatch, PayrollRecord, RecordStatus
from apps.hr.payroll_models import PaymentFeedback
from apps.hr.services.payroll_reconciliation import (
    PAYMENT_COUNTS, TOTAL_STAGES, WORKFLOW_COUNTS, _CurrencyTotals, _accumulate_payroll_facts,
    _read_payroll_facts, _with_latest_feedback,
)
from apps.hr.services.payroll_versions import effective_payroll_records
from kit.money import fmt


OPTION_LIMIT = 30
PAYMENT_PAGE_SIZE = 50
VOID = RecordStatus.VOID


def _month(value):
    if type(value) is not date or value.day != 1:
        raise ValidationError({"period_month": "核算月须为当月第一天。"})
    return value


def _jobs_in_month(month):
    last_day = month.replace(day=monthrange(month.year, month.month)[1])
    return Employment.objects.filter(status_code=RecordStatus.CONFIRMED, hired_on__lte=last_day).filter(
        Q(left_on__isnull=True) | Q(left_on__gte=month),
    )


def list_employee_month_payroll_options(*, period_month, q=""):
    """按本月有效任用或本月工资历史筛选，返回稳定员工标识及可核对工号。"""
    month = _month(period_month)
    if not isinstance(q, str) or len(q) > 128:
        raise ValidationError({"q": "请输入有效的员工姓名或任用工号。"})
    q = q.strip()
    jobs = _jobs_in_month(month)
    records = PayrollRecord.objects.filter(batch__period_month=month)
    eligible_jobs = jobs.filter(employee_id=OuterRef("pk"))
    eligible_records = records.filter(employee_id=OuterRef("pk"))
    candidates = Employee.objects.filter(Exists(eligible_jobs) | Exists(eligible_records))
    if q:
        matches = Q(full_name__icontains=q) | Exists(eligible_jobs.filter(employee_no__icontains=q)) | Exists(
            eligible_records.filter(employee_no_snapshot__icontains=q),
        )
        if q.isascii() and q.isdecimal() and len(q) <= 19 and 1 <= int(q) < 2**63:
            matches |= Q(pk=int(q))
        candidates = candidates.filter(matches)
    selected = list(candidates.order_by("full_name", "pk").values_list("pk", "full_name")[:OPTION_LIMIT + 1])
    page = selected[:OPTION_LIMIT]
    ids = [pk for pk, _ in page]
    numbers = defaultdict(set)
    for pk, number in jobs.filter(employee_id__in=ids).values_list("employee_id", "employee_no"):
        numbers[pk].add(number)
    for pk, number in records.filter(employee_id__in=ids, employee_no_snapshot__isnull=False).values_list("employee_id", "employee_no_snapshot"):
        if number:
            numbers[pk].add(number)
    return {"items": [{"id": pk, "name": name, "employee_nos": sorted(numbers[pk])} for pk, name in page],
            "has_more": len(selected) > OPTION_LIMIT}


def get_month_payment_overview(*, period_month, page=1):
    """按工资所属月统计应发员工、待核算和真实付款情况。"""
    month = _month(period_month)
    if type(page) is not int or not 1 <= page <= 2**31 - 1:
        raise ValidationError({"page": "页码须为正整数。"})
    jobs = defaultdict(set)
    for employee_id, job_id in _jobs_in_month(month).values_list("employee_id", "pk"):
        jobs[employee_id].add(job_id)

    scoped = PayrollRecord.objects.filter(batch__period_month=month, employment_id__isnull=False).exclude(
        status_code=VOID,
    ).exclude(batch__status_code=VOID)
    expected = defaultdict(set)
    for person, job, code in scoped.filter(batch__successor__isnull=True).values_list(
        "employee_id", "employment_id", "batch__batch_code",
    ):
        expected[person].add((job, code))
    effective_gross = defaultdict(set)
    calculated_jobs = defaultdict(set)
    for person, job, code, kind in effective_payroll_records("gross", scoped).values_list(
        "employee_id", "employment_id", "batch__batch_code", "batch__batch_kind_code",
    ):
        expected[person].add((job, code))
        effective_gross[person].add((job, code))
        if kind != PayrollBatch.Kind.SUPPLEMENT:
            calculated_jobs[person].add(job)

    feedback = defaultdict(dict)
    net = effective_payroll_records("net", scoped).select_related("batch")
    for row in _with_latest_feedback(net).iterator(chunk_size=200):
        receipt = next(iter(row.latest_confirmed_payment), None)
        if receipt:
            feedback[row.employee_id][(row.employment_id, row.batch.batch_code)] = receipt

    items = []
    paid_count = 0
    people = Employee.objects.filter(pk__in=jobs.keys() | expected.keys()).order_by("full_name", "pk")
    for employee_id, name in people.values_list("pk", "full_name"):
        obligations = expected[employee_id]
        pending = bool(jobs[employee_id] - calculated_jobs[employee_id] or obligations - effective_gross[employee_id])
        receipts = feedback[employee_id].values()
        payments = [receipt.occurred_at for receipt in receipts if receipt.payment_status_code == PaymentFeedback.Result.PAID]
        is_paid = bool(obligations and len(payments) == len(obligations) and not pending)
        paid_count += is_paid
        recorded_states = {receipt.payment_status_code for receipt in receipts}
        if is_paid:
            state = "PAID"
        elif payments:
            state = "PARTIALLY_PAID"
        else:
            state = next((code for code in ("FAILED", "SUBMITTED", "RECEIVED") if code in recorded_states),
                         "PENDING_CALCULATION" if pending else "PENDING_PAYMENT")
        items.append({
            "employee_id": employee_id, "name": name,
            "employment_ids": sorted(jobs[employee_id] | {job for job, _ in obligations}),
            "is_paid": is_paid, "paid_on": timezone.localtime(max(payments)).date().isoformat() if payments else None,
            "pending_calculation": pending, "payment_status_code": state,
        })
    count = len(items)
    offset = (page - 1) * PAYMENT_PAGE_SIZE
    return {
        "period_month": month.isoformat(), "owed_count": count, "paid_count": paid_count,
        "page": page, "page_size": PAYMENT_PAGE_SIZE,
        "total_pages": (count + PAYMENT_PAGE_SIZE - 1) // PAYMENT_PAGE_SIZE,
        "items": items[offset:offset + PAYMENT_PAGE_SIZE],
    }


@dataclass(slots=True)
class _Group:
    totals: _CurrencyTotals = field(default_factory=_CurrencyTotals)
    workflow: Counter = field(default_factory=Counter)
    payments: Counter = field(default_factory=Counter)


def _batch_identity(batch):
    return {"batch_id": batch.pk, "batch_code": batch.batch_code, "batch_revision": batch.revision_no,
            "batch_kind_code": batch.batch_kind_code, "batch_status_code": batch.status_code}


def _record_payload(row, batch, state, facts):
    amounts = {f"{stage}_amount": None for stage in TOTAL_STAGES}
    if facts is not None:
        amounts.update({f"{stage}_amount": fmt(getattr(facts, stage)) for stage in TOTAL_STAGES if getattr(facts, stage) is not None})
    return {
        "payroll_id": row.pk, **_batch_identity(batch), "period_month": batch.period_month.isoformat(),
        "business_period_start": batch.business_period_start.isoformat(), "business_period_end": batch.business_period_end.isoformat(),
        "employment_id": row.employment_id, "employee_no": row.employee_no_snapshot, "employee_name_snapshot": row.employee_name_snapshot,
        "assignment_id": row.assignment_id, "department_id": row.department_id, "department_name": row.department_name_snapshot or None,
        "status_code": row.status_code, "version_state_code": state, "currency_code": row.currency_code, **amounts,
        "workflow_stage_code": facts.stage if facts else VOID, "payment_status_code": facts.payment_status if facts else None,
    }


def _missing_payroll_rows(latest, historical, active_keys, void_keys):
    missing = []
    for (code, job), (previous, prior_batch) in historical.items():
        if (code, job) in active_keys:
            continue
        batch = latest[code]
        missing.append({
            **_batch_identity(batch), "employment_id": job, "employee_no": previous.employee_no_snapshot,
            "previous_payroll_id": previous.pk, "previous_batch_id": prior_batch.pk, "previous_batch_revision": prior_batch.revision_no,
            "currency_code": previous.currency_code, "reason_code": "VOID" if batch.status_code == VOID or (code, job) in void_keys else "MISSING",
        })
    return missing


def _group_payloads(groups, missing):
    gaps = Counter((row["batch_kind_code"], row["currency_code"]) for row in missing)
    kinds_with_gaps = {kind for kind, _ in gaps}
    payloads = []
    for kind, currency in sorted(groups.keys() | gaps.keys()):
        group = groups[(kind, currency)]
        amounts = {stage: group.totals.subtotal(stage) for stage in TOTAL_STAGES}
        if kind in kinds_with_gaps:
            # 缺失任用只知前版币种，不能推定新版币种，整类批次仍有覆盖缺口。
            for amount in amounts.values():
                amount["complete"] = False
        payloads.append({
            "batch_kind_code": kind, "currency_code": currency, "record_count": group.totals.record_count,
            "missing_current_count": gaps[(kind, currency)], **{key: group.workflow[key] for key in WORKFLOW_COUNTS if key != "void_record_count"},
            "payment_counts": {key: group.payments[key] for key in PAYMENT_COUNTS}, **amounts,
        })
    return payloads


@transaction.atomic
def get_employee_month_payroll_summary(*, employee_id, period_month):
    """核对一位员工的月度工资，按币种及批次类别汇总当前版冻结金额。"""
    month = _month(period_month)
    if type(employee_id) is not int or not 1 <= employee_id < 2**63:
        raise ValidationError({"employee_id": "请选择有效的员工标识。"})
    employee = Employee.objects.filter(pk=employee_id).values("full_name").first()
    if employee is None:
        raise ValidationError({"employee_id": "所选员工不存在。"})
    scoped = PayrollRecord.objects.filter(employee_id=employee_id, batch__period_month=month)
    batch_codes = list(scoped.order_by().values_list("batch__batch_code", flat=True).distinct())
    # 锁定已发现的月度逻辑批次，按与批次核对一致的顺序读取工资及反馈。
    batches = PayrollBatch.objects.select_for_update().filter(period_month=month, batch_code__in=batch_codes).order_by("pk")
    by_id = {batch.pk: batch for batch in batches}
    latest = {batch.batch_code: batch for batch in sorted(by_id.values(), key=lambda batch: batch.revision_no)}
    rows = scoped.filter(batch_id__in=by_id).order_by("batch__batch_code", "-batch__revision_no", "pk")
    effective_gross = set(effective_payroll_records("gross", rows).values_list("pk", flat=True))
    effective_net = set(effective_payroll_records("net", rows).values_list("pk", flat=True))
    rows = _with_latest_feedback(rows)
    records, groups, counts = [], defaultdict(_Group), Counter()
    historical, active_keys, void_keys = {}, set(), set()
    with localcontext() as precision:
        precision.prec = 42
        for row in rows.iterator(chunk_size=200):
            batch = by_id[row.batch_id]
            key = (batch.batch_code, row.employment_id)
            current = latest[batch.batch_code].pk == batch.pk
            if batch.status_code == VOID or row.status_code == VOID:
                state, facts = VOID, None
                if current:
                    void_keys.add(key)
            else:
                facts = _read_payroll_facts(row)
                if current:
                    state = "CURRENT"
                    active_keys.add(key)
                    group = groups[(batch.batch_kind_code, row.currency_code)]
                    _accumulate_payroll_facts(facts, group.totals, group.workflow, group.payments)
                else:
                    state = "HISTORICAL"
                    if row.employment_id is not None:
                        historical.setdefault(key, (row, batch))
            counts[state] += 1
            records.append({
                **_record_payload(row, batch, state, facts),
                "effective_gross": row.pk in effective_gross, "effective_net": row.pk in effective_net,
            })
        missing = _missing_payroll_rows(latest, historical, active_keys, void_keys)
        groups_payload = _group_payloads(groups, missing)
    return {
        "employee_id": employee_id, "employee_name": employee["full_name"], "period_month": month.isoformat(),
        "record_count": len(records), "current_record_count": counts["CURRENT"], "historical_record_count": counts["HISTORICAL"],
        "void_record_count": counts[VOID], "missing_current_count": len(missing),
        "groups": groups_payload, "records": records, "missing_current": missing,
    }
