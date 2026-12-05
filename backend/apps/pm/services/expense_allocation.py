"""按原始费用版本确认整笔共享分摊，并校验项目月结对费用的采用。"""

from calendar import monthrange
from datetime import datetime, time
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone

from apps.pm.finance_input_models import ExpenseAllocation, ExpenseInput, MonthlyFinanceInput
from apps.pm.models import ConfirmationStatus, Project, ProjectVersion
from apps.pm.month_result_models import MonthResult, MonthResultSource
from apps.pm.services.finance_inputs import _month
from apps.pm.services.metrics import _digest, _next_revision, _optional_text, _require_latest
from apps.pm.services.operations import _decimal, _get, _mark_confirmed, _required_text
from kit.money import sum_money


CONFIRMED = ConfirmationStatus.CONFIRMED
EXPENSE_ORIGIN_FIELDS = ("source_system_code", "source_record_key", "source_line_key")
MAX_SHARES = 200


class ExpenseBalanceConflict(ValidationError):
    """其他品牌当前月结仍占用本次拟采用的费用份额。"""


def _id(value, field):
    if type(value) is not int or not 1 <= value < 2**63:
        raise ValidationError({field: "请选择有效记录。"})
    return value


def expense_origin(record):
    """可跨录入入口比对的稳定原单行身份。"""
    return tuple(getattr(record, field).casefold() for field in EXPENSE_ORIGIN_FIELDS)


def expense_origin_filter(record, relation=""):
    """按原单行查询，且保留金额用途及版本为独立属性。"""
    return Q(**{f"{relation}{field}__iexact": getattr(record, field) for field in EXPENSE_ORIGIN_FIELDS})


def _check_origin_alias(record):
    # 业务费用编号之外，还核对原单据稳定行，避免改名形成第二条费用链。
    if ExpenseInput.objects.filter(expense_origin_filter(record), status_code=CONFIRMED).exclude(expense_key=record.expense_key).exists():
        raise ValidationError({"expense_input_id": "同一原始财务来源已使用其他费用编号，请先核对来源归属。"})


def _current_confirmed(rows, key):
    newer = rows.model.objects.filter(status_code=CONFIRMED, revision_no__gt=OuterRef("revision_no"), **{key: OuterRef(key)})
    return rows.filter(status_code=CONFIRMED).filter(~Exists(newer))


def current_shared_expenses(period_month):
    """月内可用的共享费用只取逻辑费用全局最新的已确认事实。"""
    return _current_confirmed(ExpenseInput.objects.filter(
        period_month=_month(period_month, "period_month"), assignment_code=ExpenseInput.Assignment.SHARED,
    ), "expense_key")


def _current_allocations(month):
    current_expenses = current_shared_expenses(month).values("pk")
    return _current_confirmed(ExpenseAllocation.objects.filter(
        period_month=month, expense_input_id__in=Subquery(current_expenses),
    ), "expense_root_id")


def lock_expense_roots(expense_keys):
    """费用确认、分摊及月结共用首版锁，多笔费用始终按主键锁定。"""
    return list(ExpenseInput.objects.select_for_update().filter(
        expense_key__in=expense_keys, revision_no=1,
    ).order_by("pk"))


def _source(input_id, root):
    record = _get(_current_confirmed(ExpenseInput.objects.filter(expense_key=root.expense_key), "expense_key"),
                  "expense_input_id", pk=input_id, assignment_code=ExpenseInput.Assignment.SHARED)
    _check_origin_alias(root)
    if expense_origin(root) != expense_origin(record):
        _check_origin_alias(record)
    return record


def expense_allocation_projects(month):
    """核对项目在所选业务月存在，份额去向由经办人明确选择。"""
    last = month.replace(day=monthrange(month.year, month.month)[1])
    return Project.objects.filter(starts_on__lte=last).filter(Q(ends_on__isnull=True) | Q(ends_on__gte=month))


def _normalize_shares(shares):
    if not isinstance(shares, list) or len(shares) > MAX_SHARES:
        raise ValidationError({"shares": "份额须为项目与金额列表，每笔最多 200 项。"})
    rows = {}
    for item in shares:
        if not isinstance(item, dict) or set(item) != {"project_id", "amount"}:
            raise ValidationError({"shares": "每个份额须明确项目和金额。"})
        project_id = _id(item["project_id"], "project_id")
        amount = _decimal(item["amount"], "amount", 18, 2)
        if project_id in rows or amount is None or amount == 0:
            raise ValidationError({"shares": "同一项目只能有一笔非零份额。"})
        rows[project_id] = amount
    return rows


def _snapshot(source, shares):
    amount = source.amount
    if any(amount == 0 or (value < 0) != (amount < 0) for value in shares.values()):
        raise ValidationError({"shares": "项目份额须与来源费用同号，零费用不得分摊。"})
    allocated = sum_money(shares.values())
    if abs(allocated) > abs(amount):
        raise ValidationError({"shares": "各品牌份额合计超过已确认来源金额。"})
    month = source.period_month
    projects = expense_allocation_projects(month).in_bulk(shares.keys())
    if projects.keys() != shares.keys():
        raise ValidationError({"shares": "份额项目须存在于该费用业务月。"})
    zone = timezone.get_default_timezone()
    start = datetime.combine(month, time.min, tzinfo=zone)
    end = datetime.combine(month.replace(day=monthrange(month.year, month.month)[1]), time.max, tzinfo=zone)
    # 财务房号原单采用月末最后有效档案，回填更早生效的版本不覆盖该档案。
    by_room = source.source_system_code == "FIN_MANUAL_EXPENSE" and source.allocation_rule_version == "FIN-ROOMS-1"
    ordering = ("project_id","-effective_from_at","-revision_no") if by_room else ("project_id","-revision_no")
    history = ProjectVersion.timeline.filter(project_id__in=shares, effective_from_at__lte=end).filter(
        Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=start),
    ).order_by(*ordering)
    versions = {}
    for version in history:
        versions.setdefault(version.project_id, version)
    if versions.keys() != shares.keys():
        raise ValidationError({"shares": "份额项目须具有该月可核对的归属版本。"})
    if by_room:
        frozen = {r["project_id"]:r["project_version_id"] for r in source.manual_voucher.rent_rooms if r["use"]=="PROJECT"}
        if any(frozen.get(pk)!=v.pk for pk,v in versions.items()):
            raise ValidationError("房号原单与分摊采用的项目档案发生变化，请更正原单后再确认。")
    return [{
        "project_id": project_id, "project_version_id": versions[project_id].pk,
        "project_name": versions[project_id].project_name_snapshot, "amount": format(value, ".2f"),
    } for project_id, value in sorted(shares.items())], allocated, amount - allocated


@transaction.atomic
def record_expense_allocation(*, expense_input_id, request_key, basis, shares,
                              supersedes_id=None, correction_reason=None, actor_id=None):
    """保存整笔分摊草稿及明确未分配余额，保留独立更正版本。"""
    expense_input_id = _id(expense_input_id, "expense_input_id")
    reference = _get(ExpenseInput.objects.only("expense_key"), "expense_input_id", pk=expense_input_id)
    root = _get(ExpenseInput.objects.select_for_update(), "expense_input_id", expense_key=reference.expense_key, revision_no=1)
    key = _required_text(request_key, "request_key", 64)
    evidence = _required_text(basis, "basis", 4000)
    reason = _optional_text(correction_reason, "correction_reason", 4000)
    if (supersedes_id is None) != (reason is None):
        raise ValidationError({"correction_reason": "更正须指定原版本并填写原因。"})
    if supersedes_id is not None:
        _id(supersedes_id, "supersedes_id")
    normalized = _normalize_shares(shares)
    fingerprint = _digest([expense_input_id, evidence, supersedes_id, reason,
                           [[identifier, format(amount, ".2f")] for identifier, amount in sorted(normalized.items())]])
    existing = ExpenseAllocation.objects.filter(request_key=key).first()
    if existing is not None:
        if existing.request_fingerprint != fingerprint:
            raise ValidationError({"request_key": "同一次分摊请求已经登记，内容不同。"})
        return existing
    source = _source(expense_input_id, root)
    if source.source_system_code=='FIN_MANUAL_EXPENSE' and source.allocation_rule_version=='FIN-ROOMS-1':
        # 房号原单已经固定分母和项目份额，通用手工分摊入口不能再覆盖同一凭据。
        from apps.finance.services.rent_rooms import project_shares
        voucher = getattr(source,'manual_voucher',None)
        if voucher is None or key!=f'FIN-RENT-{voucher.pk}' or normalized!=_normalize_shares(project_shares(voucher.rent_rooms)):
            raise ValidationError('请从经营费用补录更正房租的房号原单。')
    origin = _digest(expense_origin(root))
    if ExpenseAllocation.objects.filter(origin_digest=origin).exclude(expense_root=root).exists():
        raise ValidationError({"expense_input_id": "同一原始财务来源已有其他费用分摊。"})
    chain = ExpenseAllocation.objects.filter(expense_root=root)
    previous, revision = _next_revision(chain, supersedes_id, reason)
    parts, allocated, unallocated = _snapshot(source, normalized)
    try:
        with transaction.atomic():
            record, created = ExpenseAllocation.objects.get_or_create(request_key=key, defaults={
                "expense_root": root, "expense_input": source, "origin_digest": origin, "period_month": source.period_month,
                "revision_no": revision, "supersedes": previous, "request_fingerprint": fingerprint, "basis": evidence,
                "shares_snapshot": parts, "source_amount": source.amount, "allocated_amount": allocated,
                "unallocated_amount": unallocated, "correction_reason": reason, "created_by_id": actor_id, "updated_by_id": actor_id,
            })
    except IntegrityError as exc:
        if ExpenseAllocation.objects.filter(origin_digest=origin).exclude(expense_root=root).exists():
            raise ValidationError({"expense_input_id": "同一原始财务来源已有其他费用分摊。"}) from exc
        raise
    if not created and record.request_fingerprint != fingerprint:
        raise ValidationError({"request_key": "同一次分摊请求已经登记，内容不同。"})
    return record


@transaction.atomic
def confirm_expense_allocation(allocation_id, *, actor_id=None):
    """重核来源版本和全部项目份额，确认同一费用最新的可用草稿。"""
    reference = _get(ExpenseAllocation.objects.only("expense_root_id"), "allocation_id", pk=_id(allocation_id, "allocation_id"))
    root = _get(ExpenseInput.objects.select_for_update(), "expense_input_id", pk=reference.expense_root_id)
    chain = ExpenseAllocation.objects.filter(expense_root=root)
    record = _get(chain.select_for_update(), "allocation_id", pk=allocation_id)
    if record.status_code == CONFIRMED:
        return record
    if record.status_code != ConfirmationStatus.DRAFT:
        raise ValidationError({"allocation_id": "请选择待确认的分摊草稿。"})
    _require_latest(chain, record)
    source = _source(record.expense_input_id, root)
    normalized = _normalize_shares([{"project_id": row["project_id"], "amount": row["amount"]} for row in record.shares_snapshot])
    parts, allocated, unallocated = _snapshot(source, normalized)
    if (parts, allocated, unallocated, source.amount) != (
        record.shares_snapshot, record.allocated_amount, record.unallocated_amount, record.source_amount,
    ):
        raise ValidationError({"allocation_id": "费用、项目依据或金额已变化，请重新登记分摊。"})
    return _mark_confirmed(record, actor_id)


def get_current_expense_allocations(month):
    """用于展示当前共享分摊及原费用。"""
    return _current_allocations(_month(month, "period_month")).select_related("expense_input").order_by("pk")


def get_confirmed_project_expense_shares(*, project_id, period_month, allocation_ids=None):
    """读取当前已确认分摊中本品牌实际采用的份额。"""
    choices = get_current_expense_allocations(period_month)
    if allocation_ids is not None:
        choices = choices.filter(pk__in=allocation_ids)
    result = {}
    for allocation in choices:
        for share in allocation.shares_snapshot:
            if share["project_id"] == project_id:
                result[allocation.pk] = (allocation, share)
                break
    if allocation_ids is not None and result.keys() != set(allocation_ids):
        raise ValidationError({"shared_expense_sources": "只能采用本项目该月的当前确认共享费用份额。"})
    return result


def expense_source_review_details(result_ids):
    """返回实际采用的费用及分摊中需要复核的来源行。"""
    newer_expense = ExpenseInput.objects.filter(
        expense_key=OuterRef("expense_input__expense_key"), status_code=CONFIRMED,
        revision_no__gt=OuterRef("expense_input__revision_no"),
    )
    newer_allocation = ExpenseAllocation.objects.filter(
        expense_root_id=OuterRef("expense_allocation__expense_root_id"), status_code=CONFIRMED,
        revision_no__gt=OuterRef("expense_allocation__revision_no"),
    )
    affected = MonthResultSource.objects.filter(result_id__in=result_ids, expense_input__isnull=False).annotate(
        expense_changed=Exists(newer_expense), allocation_changed=Exists(newer_allocation),
    ).filter(
        Q(expense_changed=True) | ~Q(expense_input__status_code=CONFIRMED)
        | Q(allocation_changed=True) | (Q(expense_allocation__isnull=False) & ~Q(expense_allocation__status_code=CONFIRMED)),
    ).order_by("result_id", "line_no")
    for result_id, component, expense_key, expense_status, expense_changed, allocation_changed in affected.values_list(
        "result_id", "component_code", "expense_input__expense_key", "expense_input__status_code",
        "expense_changed", "allocation_changed",
    ):
        is_expense = expense_changed or expense_status != CONFIRMED
        code = "EXPENSE_REVISED" if is_expense else "SHARED_ALLOCATION_REVISED"
        changed = expense_changed if is_expense else allocation_changed
        reason = f"费用 {expense_key} 的" + ("原始来源" if is_expense else "共享分摊") + ("已有更新确认版本。" if changed else "已失效。")
        yield result_id, component, code, reason


def expense_review_reasons(result_ids):
    """返回已有费用待复核提示，供按月度结果兼容展示。"""
    reasons = {}
    for result_id, _, _, reason in expense_source_review_details(result_ids):
        if reason not in reasons.setdefault(result_id, []):
            reasons[result_id].append(reason)
    return reasons


def verify_current_expense_consumption(project_id, month, lines):
    """在费用首版锁内核对跨品牌当前月结采用额，替换本项目月的旧结果。"""
    used = {row["expense_input_id"]: row["used_amount"] for row in lines if row.get("expense_input_id") is not None}
    sources = ExpenseInput.objects.in_bulk(used)
    finance_lines = [row for row in lines if row.get("monthly_finance_input_id") is not None]
    finance_ids = {row["basis_snapshot"].get("original_input_id", row["monthly_finance_input_id"]) for row in finance_lines}
    monthly = MonthlyFinanceInput.objects.in_bulk(finance_ids)
    if used and any(row["used_amount"] and row["basis_snapshot"].get("source_line_key", "").casefold() == "root"
                    for row in finance_lines):
        raise ExpenseBalanceConflict({"finance_input_id": "月度费用合计未逐行匹配原单时，不能与当前项目月的费用明细同时确认。"})
    newer = MonthResult.objects.filter(
        project_id=OuterRef("result__project_id"), period_month=OuterRef("result__period_month"),
        status_code=CONFIRMED, revision_no__gt=OuterRef("result__revision_no"),
    )
    other_results = MonthResultSource.objects.filter(result__status_code=CONFIRMED).exclude(
        result__project_id=project_id, result__period_month=month,
    ).filter(~Exists(newer))
    def used_month_input(source):
        # 已冻结的来源四元组能追到从旧版月度输入继承的销售费用；旧月结沿用原外键。
        return (Q(monthly_finance_input__isnull=False) & expense_origin_filter(source, "basis_snapshot__")
                | expense_origin_filter(source, "monthly_finance_input__"))
    for source in monthly.values():
        if other_results.filter(used_month_input(source) | expense_origin_filter(source, "expense_input__")).exists():
            raise ExpenseBalanceConflict({"finance_input_id": "同一原始费用行已有其他当前月结采用，请先核对费用归属。"})
    for identifier, current_amount in used.items():
        source = sources[identifier]
        _check_origin_alias(source)
        if other_results.filter(used_month_input(source)).exists():
            raise ExpenseBalanceConflict({"expense_sources": "同一原始费用行已有其他当前月结采用月度财务来源。"})
        historical = list(other_results.filter(expense_input__expense_key=source.expense_key).values_list("used_amount", flat=True))
        amounts = [current_amount, *historical]
        if (
            any(value is None or (value != 0 and (source.amount == 0 or (value < 0) != (source.amount < 0))) for value in amounts)
            or abs(sum_money(amounts)) > abs(source.amount)
        ):
            raise ExpenseBalanceConflict({"shared_expense_sources": "费用已被其他品牌当前月结采用，请先复核并更新受影响月结，再确认此版。"})
