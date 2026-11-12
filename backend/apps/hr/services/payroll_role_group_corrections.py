"""从冻结的互斥工资组复算整组差额，保留原工资与逐次入账基线。"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.utils.crypto import constant_time_compare, salted_hmac

from apps.hr.models import Employee, RecordStatus
from apps.hr.payroll_models import PayrollAdjustment, PayrollLine
from apps.hr.services.payroll import _amount, _batch, _date, _digest, _open, _seal, _text, payroll_line_amount
from apps.hr.services.payroll_corrections import _original_lines
from apps.hr.services.payroll_role_groups import RoleGroupError, current_frozen_role_group, frozen_role_scope
from apps.hr.services.performance_inputs import lock_performance_input_source_projects
from kit import money


ROLE_GROUP_DELTA_SOURCE = "PERFORMANCE_ROLE_GROUP_DELTA"
CONFIRMED = RecordStatus.CONFIRMED
SOURCE_PREFIX = "PAYROLL-ROLE-GROUP:"


@dataclass(frozen=True, slots=True)
class RoleGroupCorrectionReview:
    """已确认原组、当期候选及已入账基线的受控读取。"""

    line: PayrollLine
    original: dict
    current: dict
    original_amount: Decimal
    baseline_amount: Decimal
    revised_amount: Decimal
    baseline_digest: str
    current_digest: str
    minimum_period_month: date
    waiting_for_payroll: bool
    pending: PayrollAdjustment | None
    pending_is_current: bool
    manual_corrections: int

    @property
    def delta(self):
        return money.sub(self.revised_amount, self.baseline_amount)

    @property
    def can_submit(self):
        return not self.waiting_for_payroll and not self.pending_is_current and (self.delta != 0 or self.pending is not None)

    @property
    def preview_token(self):
        identity = _digest([self.line.pk, self.line.payroll_record.gross_fingerprint, self.baseline_digest, self.current_digest])
        return salted_hmac("mboss.hr.role-group-correction.v1", identity, algorithm="sha256").hexdigest()


def _group_lines():
    return _original_lines().filter(source_snapshot__role_group__mode="MUTEX").select_related(
        "payroll_record__employment", "performance_item__member_plan__project_room__project",
        "performance_item__member_plan__project_room__room",
    )


def list_role_group_correction_lines(original_month):
    """列出原工资月已冻结并确认的互斥组采用明细。"""
    if _date(original_month).day != 1:
        raise RoleGroupError("role_group_correction_invalid")
    return _group_lines().filter(payroll_record__batch__period_month=original_month).order_by(
        "payroll_record__employee_name_snapshot", "payroll_record_id", "line_no",
    )


def _source_key(line_id):
    return f"{SOURCE_PREFIX}{line_id}"


def _source_line_id(source_key):
    match = re.fullmatch(rf"{SOURCE_PREFIX}([1-9]\d{{0,18}})", source_key)
    if match is None or int(match[1]) > 2**63 - 1:
        raise RoleGroupError("role_group_correction_invalid")
    return int(match[1])


def role_group_adjustment_project_ids(adjustments):
    """按原工资行查找同组候选的项目，用于工资的统一锁顺序。"""
    sources = adjustments.filter(source_system_code=ROLE_GROUP_DELTA_SOURCE).values_list("source_record_key", flat=True)
    line_ids = [_source_line_id(key) for key in sources]
    return PayrollLine.objects.filter(pk__in=line_ids).values_list(
        "performance_item__member_plan__project_room__project_id", flat=True,
    )


def _original_group(line):
    scope = frozen_role_scope(line)
    groups = _open(line.payroll_record).get("performance_role_groups", [])
    matches = [group for group in groups if group.get("group_key") == scope["group_key"]]
    if len(matches) != 1:
        raise RoleGroupError("role_group_correction_invalid")
    original = matches[0]
    chosen = [item for item in original["candidates"] if item["selected"]]
    if (original["mode"] != "MUTEX" or len(chosen) != 1 or chosen[0]["id"] != line.performance_item_id
        or chosen[0]["amount"] != payroll_line_amount(line) or original["adopted_amount"] != chosen[0]["amount"]):
        raise RoleGroupError("role_group_correction_invalid")
    return original


def _manifest(group):
    return _digest([group["group_key"], group["role_merge_policy"], group["candidates"], group["adopted_amount"]])


def _adjustments(line):
    return PayrollAdjustment.objects.filter(
        original_payroll_record_id=line.payroll_record_id, employment_id=line.payroll_record.employment_id,
        source_system_code=ROLE_GROUP_DELTA_SOURCE, source_record_key=_source_key(line.pk), successor__isnull=True,
    ).exclude(status_code=RecordStatus.VOID).order_by("pk")


def _adoptions(adjustments):
    used = PayrollLine.objects.filter(
        adjustment__in=adjustments, payroll_record__gross_confirmed_at__isnull=False,
    ).exclude(payroll_record__status_code=RecordStatus.VOID).exclude(payroll_record__batch__status_code=RecordStatus.VOID)
    indexed = {}
    for line in used.select_related("payroll_record__batch"):
        if line.adjustment_id in indexed:
            raise RoleGroupError("role_group_correction_invalid")
        indexed[line.adjustment_id] = line
    return indexed


def _review(line):
    from apps.hr.services.payroll_attendance_corrections import ATTENDANCE_DELTA_SOURCE

    original = _original_group(line)
    original_amount = baseline_amount = money.d(original["adopted_amount"])
    baseline_digest = _manifest(original)
    minimum_revision = original["policy_revision"]
    minimum_period_month = line.payroll_record.batch.period_month
    pending, waiting = None, False
    adjustments = _adjustments(line)
    adopted = _adoptions(adjustments)
    for adjustment in adjustments:
        payroll_line = adopted.get(adjustment.pk)
        if payroll_line is None:
            if pending is not None:
                raise RoleGroupError("role_group_correction_invalid")
            pending = adjustment
            continue
        if not payroll_line.payroll_record.batch.closed_at:
            waiting = True
            continue
        evidence = _open(adjustment)
        settled = evidence["current_group"]
        amount = money.d(evidence["amount"])
        if (
            evidence["baseline_digest"] != baseline_digest or evidence["current_digest"] != _manifest(settled)
            or evidence["amount"] != payroll_line_amount(payroll_line)
            or money.add(baseline_amount, amount) != money.d(settled["adopted_amount"])
        ):
            raise RoleGroupError("role_group_correction_invalid")
        baseline_digest = evidence["current_digest"]
        baseline_amount = money.add(baseline_amount, amount)
        minimum_revision = settled["policy_revision"]
        minimum_period_month = max(minimum_period_month, payroll_line.payroll_record.batch.period_month)

    current = current_frozen_role_group(
        line.payroll_record.employment, line.payroll_record.batch, original, minimum_policy_revision=minimum_revision,
    )
    current_digest = _manifest(current)
    pending_evidence = _open(pending) if pending else {}
    pending_is_current = (pending_evidence.get("current_digest") == current_digest
                          and pending_evidence.get("baseline_digest") == baseline_digest)
    manual_corrections = line.payroll_record.corrections.filter(
        original_performance_line__isnull=True,
    ).exclude(source_system_code__in=(ROLE_GROUP_DELTA_SOURCE, ATTENDANCE_DELTA_SOURCE)).exclude(status_code=RecordStatus.VOID).count()
    return RoleGroupCorrectionReview(
        line, original, current, original_amount, baseline_amount, money.d(current["adopted_amount"]),
        baseline_digest, current_digest, minimum_period_month, waiting, pending, pending_is_current, manual_corrections,
    )


def _find_line(line_id):
    line = _group_lines().filter(pk=line_id).first()
    if line is None:
        raise RoleGroupError("role_group_correction_invalid")
    return line


def review_role_group_correction(original_line_id):
    """预览当前完整组与原组或已封账基线的差额。"""
    return _review(_find_line(original_line_id))


@transaction.atomic
def record_role_group_correction(*, original_line_id, period_month, reason, preview_token, replace_pending_id=None, actor_id=None):
    """登记整组差额草稿，同一令牌和请求的重送复用历史记录。"""
    line = _find_line(original_line_id)
    _batch(line.payroll_record.batch_id)
    project_id = line.performance_item.member_plan.project_room.project_id
    lock_performance_input_source_projects((), additional_project_ids=[project_id])
    Employee.objects.select_for_update().get(pk=line.payroll_record.employee_id)
    line = _find_line(original_line_id)
    if _date(period_month).day != 1 or not isinstance(preview_token, str) or not re.fullmatch(r"[a-f0-9]{64}", preview_token):
        raise RoleGroupError("role_group_correction_invalid")
    reason = _text(reason, "整组补差核对说明", 2000)
    origin = {"source_system_code": ROLE_GROUP_DELTA_SOURCE, "source_record_key": _source_key(line.pk),
              "source_version_key": preview_token, "source_line_key": "ROOT"}
    replay = PayrollAdjustment.objects.filter(**origin).first()
    if replay is not None:
        if (replay.period_month, replay.reason, _open(replay).get("replace_pending_id")) != (period_month, reason, replace_pending_id):
            raise RoleGroupError("role_group_correction_stale")
        return replay

    review = _review(line)
    pending = review.pending
    if (
        not review.can_submit or period_month < review.minimum_period_month
        or not constant_time_compare(preview_token, review.preview_token)
        or (pending.pk if pending else None) != replace_pending_id
    ):
        raise RoleGroupError("role_group_correction_stale")
    key = _digest([ROLE_GROUP_DELTA_SOURCE, line.pk, review.baseline_digest])
    if pending and pending.adjustment_key != key:
        raise RoleGroupError("role_group_correction_stale")
    previous = pending or PayrollAdjustment.objects.filter(adjustment_key=key).order_by("-revision_no").first()
    if previous and pending is None and previous.status_code != RecordStatus.VOID:
        raise RoleGroupError("role_group_correction_stale")
    # 差额归零时，用作废版本替代尚未入账的旧草稿，阻止它以后被采用。
    row = PayrollAdjustment(
        **origin, original_payroll_record=line.payroll_record, employment_id=line.payroll_record.employment_id,
        period_month=period_month, adjustment_category_code=PayrollAdjustment.Category.CORRECTION, adjustment_key=key,
        revision_no=previous.revision_no + 1 if previous else 1, supersedes=previous, reason=reason,
        status_code=RecordStatus.VOID if review.delta == 0 else RecordStatus.DRAFT, created_by_id=actor_id, updated_by_id=actor_id,
    )
    _seal(row, {
        "amount": _amount(review.delta, signed=True), "original_line_id": line.pk, "replace_pending_id": replace_pending_id,
        "original_gross_fingerprint": line.payroll_record.gross_fingerprint,
        "original_amount": _amount(review.original_amount, signed=True), "baseline_amount": _amount(review.baseline_amount, signed=True),
        "revised_amount": _amount(review.revised_amount, signed=True),
        "baseline_digest": review.baseline_digest, "current_digest": review.current_digest,
        "original_group": review.original, "current_group": review.current,
    })
    row.save(force_insert=True)
    return row


def validate_role_group_correction(adjustment):
    """确认调整或试算应发时重验完整候选和已入账基线。"""
    line_id = _source_line_id(adjustment.source_record_key)
    review = review_role_group_correction(line_id)
    evidence = _open(adjustment)
    if (
        review.waiting_for_payroll or review.pending is None or review.pending.pk != adjustment.pk or not review.pending_is_current
        or review.line.payroll_record_id != adjustment.original_payroll_record_id
        or evidence.get("original_line_id") != line_id
        or evidence.get("original_gross_fingerprint") != review.line.payroll_record.gross_fingerprint
        or adjustment.period_month < review.minimum_period_month or money.d(evidence["amount"]) != review.delta
    ):
        raise RoleGroupError("role_group_correction_stale")


def role_group_correction_needs_review(adjustment):
    """只读标识尚未入账的调整是否仍可采用。"""
    try:
        validate_role_group_correction(adjustment)
    except RoleGroupError:
        return True
    return False


def role_group_correction_snapshot(adjustment):
    """按原入薪数据读取整组历史详情，不重新查候选。"""
    evidence = _open(adjustment)
    return {
        "adjustment_id": adjustment.pk, "original_line_id": evidence["original_line_id"],
        "original_amount": evidence["original_amount"], "baseline_amount": evidence["baseline_amount"],
        "revised_amount": evidence["revised_amount"], "delta_amount": evidence["amount"],
        "original": evidence["original_group"], "current": evidence["current_group"],
    }
