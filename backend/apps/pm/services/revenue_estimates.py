"""以已确认收费版本和显式分段依据试算并复核项目收入预估。"""

from datetime import timedelta
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from apps.pm.finance_input_models import ProjectRevenueEstimate
from apps.pm.models import MonthlyMetric, Project, ProjectTerms
from apps.pm.services.finance_inputs import _month, _snapshot
from apps.pm.services.metrics import CONFIRMED, DRAFT, INCOMPLETE, _digest, _next_revision, _optional_text, _require_latest
from apps.pm.services.project_penalties import month_sources
from apps.pm.services.operations import _decimal, _get, _mark_confirmed, _project_lock, _required_text
from kit.money import add, mul, round_money, sub, sum_money


CALCULATION_VERSION = "PM_REVENUE_ESTIMATE_V1"
SETTLEMENT_RATE = "SETTLEMENT_RATE"
COMMISSION_RATE = "COMMISSION_RATE"
FIXED_COMMISSION = "FIXED_COMMISSION"
INPUT_FIELDS = (
    "method", "service_fee_amount", "service_fee_basis", "basis_amount", "basis_reference", "gsv_source_id",
)


def _month_end(month):
    try:
        return (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    except OverflowError as exc:
        raise ValidationError({"period_month": "该月份无法形成有效截止日期。"}) from exc


def _terms_snapshot(terms):
    methods = []
    if terms.settlement_rate is not None and terms.settlement_rate >= 0:
        methods.append(SETTLEMENT_RATE)
    if terms.commission_kind_code == ProjectTerms.CommissionKind.RATE and terms.commission_rate is not None and terms.commission_rate >= 0:
        methods.append(COMMISSION_RATE)
    if terms.commission_kind_code == ProjectTerms.CommissionKind.AMOUNT and terms.commission_amount is not None and terms.commission_amount >= 0:
        methods.append(FIXED_COMMISSION)
    return {
        "id": terms.pk, "revision_no": terms.revision_no, "reference": terms.terms_reference,
        "base_service_fee": _snapshot(terms.base_service_fee), "settlement_rate": _snapshot(terms.settlement_rate),
        "commission_kind": terms.commission_kind_code, "commission_rate": _snapshot(terms.commission_rate),
        "commission_amount": _snapshot(terms.commission_amount), "methods": methods,
    }


def contract_month_layout(project, month):
    """只划分项目有效窗口，条款缺口或重叠独立显示。"""
    end = _month_end(month)
    start = max(month, project.starts_on)
    if project.ends_on and project.ends_on < end:
        end = project.ends_on + timedelta(days=1)
    if start >= end:
        return {"window": None, "segments": []}
    terms = list(ProjectTerms.objects.filter(
        project=project, status_code=CONFIRMED, valid_from__lt=end,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=start)).order_by("valid_from", "revision_no", "id"))
    boundaries = {start, end}
    for item in terms:
        boundaries.update((max(start, item.valid_from), min(end, item.valid_to or end)))
    dates = sorted(boundaries)
    segments = []
    for left, right in zip(dates, dates[1:]):
        applicable = [item for item in terms if item.valid_from <= left and (item.valid_to is None or right <= item.valid_to)]
        segments.append({
            "key": f"{left}/{right}/{applicable[0].pk if len(applicable) == 1 else '-'}",
            "starts_on": left.isoformat(), "ends_before": right.isoformat(),
            "terms": [_terms_snapshot(item) for item in applicable],
            "coverage_issue": {0: "MISSING_TERMS", 1: None}.get(len(applicable), "OVERLAPPING_TERMS"),
        })
    return {"window": {"starts_on": start.isoformat(), "ends_before": end.isoformat()}, "segments": segments}


def _gsv_sources(project, month):
    """只有同项目、至多到预估月的当前已确认 GSV 可供选择。"""
    newer = MonthlyMetric.objects.filter(
        project=project, period_month=OuterRef("period_month"), status_code=CONFIRMED, revision_no__gt=OuterRef("revision_no"),
    )
    return MonthlyMetric.objects.filter(
        project=project, period_month__lte=month, status_code=CONFIRMED, final_gsv__gte=0, gsv_confirmation_note__isnull=False,
    ).exclude(gsv_confirmation_note="").filter(~Exists(newer)).order_by("-period_month", "-revision_no")


def _source_snapshot(source):
    return {
        "id": source.pk, "period_month": source.period_month.isoformat(), "revision_no": source.revision_no,
        "final_gsv": format(source.final_gsv, "f"), "confirmation_note": source.gsv_confirmation_note,
    }


def _amount(value, field, digits, scale):
    number = _decimal(None if value == "" else value, field, digits, scale)
    if number is not None and number < 0:
        raise ValidationError({field: "预估金额及基数须为非负数。"})
    return number


def _normalize_inputs(inputs):
    if not isinstance(inputs, list) or len(inputs) > 31:
        raise ValidationError({"inputs": "请提供不超过 31 个分段的预估依据。"})
    normalized = {}
    for row in inputs:
        if not isinstance(row, dict) or not {"segment_key"} <= row.keys() or set(row) - {"segment_key", *INPUT_FIELDS}:
            raise ValidationError({"inputs": "每段须使用当前分段标识及标准预估字段。"})
        key = _required_text(row["segment_key"], "segment_key", 64)
        if key in normalized:
            raise ValidationError({"inputs": "同一个收费分段只能填写一次。"})
        method = row.get("method")
        if method not in (None, SETTLEMENT_RATE, COMMISSION_RATE, FIXED_COMMISSION):
            raise ValidationError({"method": "请选择明确的预估计费方式。"})
        source_id = row.get("gsv_source_id")
        if source_id is not None and (type(source_id) is not int or not 1 <= source_id <= 2**63 - 1 or method == FIXED_COMMISSION):
            raise ValidationError({"gsv_source_id": "GSV 版本只可作为有效比例方式的依据。"})
        digits, scale = (18, 2) if method == FIXED_COMMISSION else (22, 6)
        normalized[key] = {
            "method": method, "gsv_source_id": source_id,
            "service_fee_amount": _snapshot(_amount(row.get("service_fee_amount"), "service_fee_amount", 18, 2)),
            "service_fee_basis": _optional_text(row.get("service_fee_basis"), "service_fee_basis", 255),
            "basis_amount": _snapshot(_amount(row.get("basis_amount"), "basis_amount", digits, scale)),
            "basis_reference": _optional_text(row.get("basis_reference"), "basis_reference", 255),
        }
    return normalized


def get_revenue_estimate_context(*, project_id, period_month):
    """取得项目及月份可填的收费分段和已确认依据。"""
    project = _get(Project.objects, "project_id", pk=project_id)
    month = _month(period_month, "period_month")
    layout = contract_month_layout(project, month)
    return {
        "layout": layout, "layout_token": _digest(layout),
        "gsv_sources": [_source_snapshot(source) for source in _gsv_sources(project, month)[:24]],
    }


def _segment_values(terms, inputs, source):
    issues = []
    method = inputs.get("method")
    if inputs.get("service_fee_amount") is None or not inputs.get("service_fee_basis"):
        issues.append("MISSING_SERVICE_FEE_BASIS")
    if not terms["methods"]:
        issues.append("UNRESOLVED_TERMS")
    elif method not in terms["methods"]:
        issues.append("MISSING_OR_UNAVAILABLE_METHOD")
    if inputs.get("basis_amount") is None or not inputs.get("basis_reference"):
        issues.append("MISSING_CHARGE_BASIS")
    if inputs.get("gsv_source_id") is not None and source is None:
        issues.append("GSV_SOURCE_CHANGED")
    if issues:
        return issues, None, None, None

    basis = Decimal(inputs["basis_amount"])
    rate = terms["settlement_rate"] if method == SETTLEMENT_RATE else terms["commission_rate"]
    charge = basis if method == FIXED_COMMISSION else mul(basis, rate)
    total = round_money(add(Decimal(inputs["service_fee_amount"]), charge))
    try:
        _decimal(total, "estimated_amount", 18, 2)
    except ValidationError:
        return ["ESTIMATE_LIMIT"], None, None, None
    return [], (None if method == FIXED_COMMISSION else rate), format(charge, "f"), format(total, ".2f")


def previous_gsv_source(project, month):
    """只采用紧邻上个自然月的最新已确认来源，不能回退到更早月份或旧确认版。"""
    if month.year == 1 and month.month == 1:
        return None
    prior = (month - timedelta(days=1)).replace(day=1)
    source = _gsv_sources(project, prior).filter(period_month=prior).select_related("project_version").first()
    return source if source and source.gsv_confirmation_note.strip() else None


def settlement_preview(project, month, source):
    """原图的整月结款公式。税率或佣金独立变化不影响结款条件。"""
    if month.year == 9999 and month.month == 12:
        return {"status": "PERIOD_REVIEW"}
    end = _month_end(month)
    if project.starts_on >= end or (project.ends_on and project.ends_on < month):
        return {"status": "OUTSIDE_PERIOD"}
    if project.starts_on > month or (project.ends_on and project.ends_on < end - timedelta(days=1)):
        return {"status": "PERIOD_REVIEW"}
    terms = []
    segments = contract_month_layout(project, month)["segments"]
    if all(segment["coverage_issue"] == "MISSING_TERMS" for segment in segments):
        return {"status": "MISSING_TERMS"}
    for segment in segments:
        if segment["coverage_issue"]:
            return {"status": "TERMS_REVIEW"}
        terms.append(segment["terms"][0])
    pairs = {(item["settlement_rate"], item["base_service_fee"]) for item in terms}
    if len(pairs) != 1:
        return {"status": "TERMS_REVIEW"}
    rate, fee = pairs.pop()
    if rate is None or fee is None:
        return {"status": "MISSING_TERMS"}
    if source is None:
        return {"status": "GSV_UNAVAILABLE"}
    # 与正式预估服务使用相同的计费和金额精度校验，完整采用上月确认值。
    inputs = {"method": SETTLEMENT_RATE, "service_fee_amount": fee, "service_fee_basis": "整月合同",
              "basis_amount": source.final_gsv, "basis_reference": "上月确认 GSV", "gsv_source_id": source.pk}
    with localcontext() as context:
        context.prec = 48
        issues, _, _, amount = _segment_values(terms[0], inputs, source)
    if issues:
        return {"status": "AMOUNT_REVIEW"}
    return {"status": "READY", "amount": amount, "gsv": format(source.final_gsv, "f"),
            "gsv_month": source.period_month.isoformat()[:7]}


def _calculate(project, month, layout_token, inputs):
    layout = contract_month_layout(project, month)
    if _digest(layout) != layout_token:
        raise ValidationError({"layout_token": "项目窗口或收费条款已变化，请重新查询分段。"})
    available = {segment["key"] for segment in layout["segments"] if not segment["coverage_issue"]}
    if inputs.keys() - available:
        raise ValidationError({"inputs": "有填报记录不属于当前可用收费分段。"})
    sources = {
        source.pk: source for source in _gsv_sources(project, month).filter(
            pk__in={row["gsv_source_id"] for row in inputs.values() if row["gsv_source_id"] is not None},
        )
    }
    consumed = {}
    for row in inputs.values():
        if row["gsv_source_id"] in sources and row["basis_amount"] is not None:
            source_id = row["gsv_source_id"]
            consumed.setdefault(source_id, []).append(Decimal(row["basis_amount"]))
    exceeded = {identifier for identifier, amounts in consumed.items() if sum_money(amounts) > sources[identifier].final_gsv}
    results = []
    with localcontext() as context:
        context.prec = 48
        for segment in layout["segments"]:
            values = inputs.get(segment["key"], {})
            source = sources.get(values.get("gsv_source_id"))
            if segment["coverage_issue"]:
                issues, rate, charge, amount = [segment["coverage_issue"]], None, None, None
            elif source and source.pk in exceeded:
                issues, rate, charge, amount = ["GSV_BASE_EXCEEDED"], None, None, None
            else:
                issues, rate, charge, amount = _segment_values(segment["terms"][0], values, source)
            results.append({
                **segment, "input": values, "gsv_source": _source_snapshot(source) if source else None,
                "applied_rate": rate, "raw_variable_charge": charge, "estimated_amount": amount, "issues": issues,
            })
        total = None
        issues = [] if results else ["NO_PROJECT_WINDOW"]
        if results and all(not item["issues"] for item in results):
            try:
                total = format(_decimal(sum_money(item["estimated_amount"] for item in results), "estimated_amount", 18, 2), ".2f")
            except ValidationError:
                issues.append("ESTIMATE_LIMIT")
    return {
        "calculation_version": CALCULATION_VERSION, "layout_token": layout_token, "window": layout["window"],
        "segments": results, "estimated_amount": total, "issues": issues,
    }


def calculate_project_revenue_estimate(*, project_id, period_month, layout_token, inputs):
    """按选定分段口径试算，缺项留待补齐，查询过程不写库。"""
    project = _get(Project.objects, "project_id", pk=project_id)
    month = _month(period_month, "period_month")
    return _calculate(project, month, layout_token, _normalize_inputs(inputs))


@transaction.atomic
def record_project_revenue_estimate(*, project_id, period_month, layout_token, inputs, request_key,
                                    supersedes_id=None, correction_reason=None, actor_id=None):
    """以项目锁重核并保存预估版本，原样重试复用同一快照。"""
    project = _project_lock(project_id)
    month = _month(period_month, "period_month")
    normalized = _normalize_inputs(inputs)
    key = _required_text(request_key, "request_key", 64)
    reason = _optional_text(correction_reason, "correction_reason", 255)
    if (supersedes_id is None) != (reason is None):
        raise ValidationError({"correction_reason": "更正须同时提供原版本及更正原因。"})
    fingerprint = _digest([project_id, month.isoformat(), layout_token, normalized, supersedes_id, reason])
    existing = ProjectRevenueEstimate.objects.filter(request_key=key).first()
    if existing is not None:
        if existing.request_fingerprint != fingerprint:
            raise ValidationError({"request_key": "同一次提交标识已使用，内容发生变化。"})
        return existing
    previous, revision = _next_revision(project.revenue_estimates.filter(period_month=month), supersedes_id, reason)
    snapshot = _calculate(project, month, layout_token, normalized)
    if snapshot["window"] is None:
        raise ValidationError({"period_month": "项目在该月无有效经营期间。"})
    amount = Decimal(snapshot["estimated_amount"]) if snapshot["estimated_amount"] is not None else None
    record, created = ProjectRevenueEstimate.objects.get_or_create(request_key=key, defaults={
        "project": project, "period_month": month, "revision_no": revision, "supersedes": previous,
        "request_fingerprint": fingerprint, "correction_reason": reason, "calculation_version": CALCULATION_VERSION,
        "calculation_snapshot": snapshot, "estimated_amount": amount, "status_code": INCOMPLETE if amount is None else DRAFT,
        "created_by_id": actor_id, "updated_by_id": actor_id,
    })
    if not created and record.request_fingerprint != fingerprint:
        raise ValidationError({"request_key": "同一次提交标识已使用，内容发生变化。"})
    return record


def _recalculate_saved_estimate(project, record):
    snapshot = record.calculation_snapshot
    inputs = {segment["key"]: segment["input"] for segment in snapshot["segments"] if segment["input"]}
    return _calculate(project, record.period_month, snapshot["layout_token"], inputs)


@transaction.atomic
def confirm_project_revenue_estimate(*, project_id, estimate_id, actor_id=None):
    """复核当前预估的条款和依据，旧已复核快照保留原值。"""
    project = _project_lock(project_id)
    records = ProjectRevenueEstimate.objects.select_for_update().filter(project=project)
    record = _get(records, "estimate_id", pk=estimate_id)
    if record.status_code == CONFIRMED:
        return record
    if record.status_code != DRAFT:
        raise ValidationError({"estimate_id": "收费分段或预估依据仍待补齐。"})
    _require_latest(records.filter(period_month=record.period_month), record)
    if _recalculate_saved_estimate(project, record) != record.calculation_snapshot:
        raise ValidationError({"estimate_id": "条款或已确认 GSV 依据发生变化，请登记预估更正版本。"})
    return _mark_confirmed(record, actor_id)


def _review_versions(query):
    newest_first = query.order_by("-revision_no")
    confirmed = newest_first.filter(status_code=CONFIRMED).first()
    latest = newest_first.first()
    pending = latest if latest is not None and latest.status_code in (DRAFT, INCOMPLETE) else None
    return confirmed, pending


def _version_ref(record):
    if record is None:
        return None
    return {"id": record.pk, "revision_no": record.revision_no, "status_code": record.status_code}


def _penalty_review_status(project, estimate, current_estimate, penalty):
    if estimate.status_code != CONFIRMED:
        return "ESTIMATE_UNCONFIRMED"
    if estimate.pk != current_estimate.pk:
        return "ESTIMATE_SUPERSEDED"
    try:
        if _recalculate_saved_estimate(project, estimate) != estimate.calculation_snapshot:
            return "ESTIMATE_NEEDS_REVIEW"
    except ValidationError:
        return "ESTIMATE_NEEDS_REVIEW"
    if penalty is None:
        return "PENALTY_SOURCE_MISSING"
    if penalty.project_penalty is None:
        return "PENALTY_UNRECORDED"
    if penalty.project_penalty < 0:
        return "PENALTY_NEGATIVE"
    return "READY"


@transaction.atomic
def get_project_penalty_estimate_review(*, project_id, estimate_id):
    """核对收入预估与同品牌业务月扣罚，保留两套独立确认事实。"""
    # 沿用同品牌写入使用的锁，在同一组来源版本下完成复核。
    project = Project.objects.select_for_update().get(pk=project_id)
    estimate = project.revenue_estimates.get(pk=estimate_id)
    month = estimate.period_month
    current_estimate, pending_estimate = _review_versions(project.revenue_estimates.filter(period_month=month))
    report, finance = month_sources(project, month)
    penalty = report or finance
    pending_penalty = None
    if report:
        # 经理独立登记后，不再将其他财务输入的版本当作项目扣罚。
        evidence = {"id": report.pk, "revision_no": report.revision_no, "status_code": CONFIRMED,
                    "source_system_code": "PM", "source_record_key": f"项目扣罚单-{report.pk}",
                    "source_version_key": str(report.revision_no), "source_line_key": "ROOT"}
    else:
        _, pending_penalty = _review_versions(project.monthly_finance_inputs.filter(period_month=month))
        evidence = {**_version_ref(finance), "source_system_code": finance.source_system_code,
                    "source_record_key": finance.source_record_key, "source_version_key": finance.source_version_key,
                    "source_line_key": finance.source_line_key} if finance else {}
    status = _penalty_review_status(project, estimate, current_estimate, penalty)
    return {
        "project_id": project.pk,
        "period_month": month.isoformat(),
        "review_status": status,
        "estimate": {
            **_version_ref(estimate),
            "estimated_amount": format(estimate.estimated_amount, ".2f") if estimate.estimated_amount is not None else None,
        },
        "current_confirmed_estimate": _version_ref(current_estimate),
        "pending_estimate": _version_ref(pending_estimate),
        "penalty_source": None if penalty is None else {
            **evidence,
            "project_penalty": format(penalty.project_penalty, ".2f") if penalty.project_penalty is not None else None,
            "source_reference": penalty.source_reference,
        },
        "pending_penalty_source": _version_ref(pending_penalty),
        "adjusted_estimated_amount": format(sub(estimate.estimated_amount, penalty.project_penalty), ".2f") if status == "READY" else None,
    }
