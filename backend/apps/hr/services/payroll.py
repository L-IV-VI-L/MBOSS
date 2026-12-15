"""冻结应发版本，并按明确的税额和社保反馈确认实发。"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import localcontext
from hashlib import sha256
import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.utils import timezone

from apps.hr.models import Assignment, AttendanceMonth, Employee, Employment, MemberPlan, RecordStatus
from apps.hr.payroll_models import PaymentFeedback, PayrollAdjustment, PayrollBatch, PayrollLine, PayrollRecord, TaxInput
from apps.hr.services.attendance import assert_attendance_live_evidence_current, attendance_live_project_ids
from apps.hr.special_event_models import SpecialEvent
from apps.hr.services.payroll_crypto import open_payroll_payload, seal_payroll_payload
from apps.hr.services.payroll_versions import effective_payroll_records
from apps.hr.services.payroll_role_groups import (
    RoleGroupError, assert_manual_role_adoption_allowed, normalize_role_groups, resolve_role_groups, role_group_project_ids,
    role_group_preview_token, verify_role_group_preview,
)
from kit import money


CALCULATION_VERSION = "attendance-gross-net-v1"
CONFIRMED = RecordStatus.CONFIRMED


@dataclass(frozen=True)
class FeedbackSource:
    """财务或人工来源的稳定记录、版本和行。"""

    system: str
    record: str
    version: str
    line: str = "ROOT"
    reference: str | None = None


@dataclass(frozen=True)
class WageSegmentAllocation:
    """经核定的工资版本适用段、出勤及金额分配。"""

    wage_standard_id: int
    valid_from: date
    valid_to: date
    required_units: str
    credited_units: str
    prorated_base: str | None
    fixed_amount: str | None
    source_reference: str


class WageCalculationError(ValidationError):
    """携带可公开的固定计薪错误码，不包含工资数据或异常原文。"""

    messages_by_code = {
        "wage_segments_changed": "出勤期间的工资标准已有变化，请在新批次版本重新试算。",
        "wage_segment_attendance_mismatch": "分段出勤合计与确认的月度出勤不一致。",
        "wage_segment_review_required": "工资标准月中变化时须逐段核定金额、出勤和依据，标准版本变更后请重新读取。",
        "wage_segment_zero_required": "应出勤为零的工资段须另行核定，不能自动计算。",
        "wage_attendance_policy_unresolved": "工资构成含未确认的出勤折算方式。",
    }

    def __init__(self, code):
        super().__init__(self.messages_by_code[code], code=code)


def _text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValidationError(f"请填写有效的{label}。")
    return value.strip()


def _source(source):
    return {
        "source_system_code": _text(source.system, "来源系统", 32).upper(),
        "source_record_key": _text(source.record, "来源编号", 128),
        "source_version_key": _text(source.version, "来源版本", 64),
        "source_line_key": _text(source.line, "来源行", 64),
    }


def _amount(value, *, signed=False):
    try:
        result = money.d(value)
        if not result.is_finite() or (not signed and result < 0):
            raise ValueError
        DecimalValidator(18, 2)(result)
        return money.fmt(result)
    except (ValueError, TypeError, ArithmeticError, ValidationError):
        raise ValidationError("工资金额须为有效的两位小数金额。") from None


def _date(value):
    if type(value) is not date:
        raise ValidationError("请选择有效的业务日期。")
    return value


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _record(queryset, **filters):
    try:
        return queryset.get(**filters)
    except queryset.model.DoesNotExist:
        raise ValidationError("请选择存在且适用的记录。") from None


def _confirm(record, actor_id, *fields):
    record.status_code = CONFIRMED
    record.confirmed_by_id = actor_id
    record.confirmed_at = timezone.now()
    record.updated_by_id = actor_id
    record.save(update_fields=["status_code", "confirmed_by", "confirmed_at", "updated_by", "updated_at", *fields])
    return record


def _batch(batch_id):
    return _record(PayrollBatch.objects.select_for_update(), pk=batch_id)


def _payroll(payroll_id):
    # 核算批次、结果的写入统一按同一锁顺序，封账不会与回填交叉提交。
    pointer = _record(PayrollRecord.objects.only("batch_id"), pk=payroll_id)
    batch = _batch(pointer.batch_id)
    return batch, _record(PayrollRecord.objects.select_for_update(), pk=payroll_id)


def _identity(row):
    if isinstance(row, PayrollRecord):
        return [row.batch_id, row.employee_id, row.employment_id]
    if isinstance(row, PayrollLine):
        return [row.payroll_record_id, row.line_no]
    if isinstance(row, PayrollAdjustment):
        return [row.adjustment_key, row.revision_no]
    return [row.payroll_record_id, row.revision_no]


def _seal(row, payload, *, net=False):
    purpose = f"hr.{row._meta.model_name}.{'net' if net else 'amount'}"
    ciphertext, version = seal_payroll_payload(payload, purpose=purpose, identity=_identity(row))
    if net:
        row.net_ciphertext, row.net_key_version = ciphertext, version
    else:
        row.amount_ciphertext, row.key_version = ciphertext, version


def _open(row, *, net=False):
    purpose = f"hr.{row._meta.model_name}.{'net' if net else 'amount'}"
    ciphertext = row.net_ciphertext if net else row.amount_ciphertext
    version = row.net_key_version if net else row.key_version
    return open_payroll_payload(ciphertext, version, purpose=purpose, identity=_identity(row)) if ciphertext else {}


def payroll_amounts(record):
    """读取获准展示的核算数据，调用方负责执行访问边界。"""
    return {**_open(record), **_open(record, net=True)}


def confirmed_payroll_amount(record, *, field):
    """仅打开指定金额所在的确认信封。个人社保采用本笔工资实际扣额，可与整月账单不同。"""
    if field not in ("gross_amount", "personal_social_amount", "tax_amount", "net_amount"):
        raise ValueError("未知的工资金额字段。")
    if record.status_code != CONFIRMED or not record.gross_confirmed_at or not record.confirmed_at:
        raise ValidationError("请选择已确认的工资结果。")
    payload = _open(record, net=field != "gross_amount")
    if payload.get(field) is None:
        raise ValidationError("冻结工资金额缺失。")
    return _amount(payload[field])


def tax_feedback_amount(tax):
    """只打开财务回填的税额；缺少反馈和财务明确填零是两种状态。"""
    return _amount(_open(tax)["tax_amount"]) if tax is not None else None


def confirmed_net_amount(record):
    """读取获准展示的实发金额，列表沿用原字段入口。"""
    return confirmed_payroll_amount(record, field="net_amount")


def payroll_line_amount(line):
    """从指定明细的原密文读取金额。"""
    return payroll_line_details(line)["amount"]


def payroll_line_details(line):
    """读取工资明细的冻结计算依据，调用方检查明细访问范围。"""
    return _open(line)


def payroll_adjustment_amount(adjustment):
    """读取获准复核的调整金额。"""
    return _open(adjustment)["amount"]


def payroll_role_group_snapshot(record):
    """读取工资试算时冻结的角色组事实。"""
    return _open(record).get("performance_role_groups", [])


@transaction.atomic
def create_payroll_batch(*, batch_code, period_month, business_period_start, business_period_end,
                         batch_kind_code=PayrollBatch.Kind.REGULAR, supersedes_id=None, change_reason="", actor_id=None):
    """建立工资批次或追加同批次更正版本。"""
    from apps.hr.services.payroll_attendance_corrections import batch_has_attendance_correction
    from apps.hr.services.payroll_role_group_corrections import ROLE_GROUP_DELTA_SOURCE

    code = _text(batch_code, "批次编号", 32).upper()
    if (_date(period_month).day != 1 or _date(business_period_end) <= _date(business_period_start)
        or batch_kind_code not in PayrollBatch.Kind.values):
        raise ValidationError("请核对工资月、业务期间和批次类型。")
    prior = _batch(supersedes_id) if supersedes_id else None
    revisions = PayrollBatch.objects.filter(batch_code=code)
    facts = dict(period_month=period_month, business_period_start=business_period_start,
                 business_period_end=business_period_end, batch_kind_code=batch_kind_code)
    if prior and (prior.batch_code != code or any(getattr(prior, name) != value for name, value in facts.items())):
        raise ValidationError("修订须保留批次编号、月份、期间及类型。")
    reason = _text(change_reason, "更正原因", 2000) if prior else ""
    version = prior.revision_no + 1 if prior else 1
    existing = revisions.filter(revision_no=version).first()
    if existing:
        if existing.supersedes_id == supersedes_id and existing.change_reason == reason and all(
            getattr(existing, name) == value for name, value in facts.items()
        ):
            return existing
        raise ValidationError("该批次版本已有其他内容。")
    if prior and PaymentFeedback.objects.filter(payroll_record__batch=prior, payment_status_code=PaymentFeedback.Result.PAID).exists():
        raise ValidationError("本批次已有实际付款，须通过独立补差批次处理。")
    if prior and batch_has_attendance_correction(prior):
        raise ValidationError("本批次已有出勤补差依据，请继续用独立补差保留原版本。")
    if prior and (
        PayrollAdjustment.objects.filter(original_payroll_record__batch=prior, original_performance_line__isnull=False)
        .exclude(status_code=RecordStatus.VOID).exists()
        or prior.closed_at and PayrollLine.objects.filter(
            payroll_record__batch=prior, adjustment__original_performance_line__isnull=False,
        ).exists()
        or PayrollAdjustment.objects.filter(original_payroll_record__batch=prior, source_system_code=ROLE_GROUP_DELTA_SOURCE).exists()
        or PayrollLine.objects.filter(payroll_record__batch=prior, payroll_record__gross_confirmed_at__isnull=False,
                                     adjustment__source_system_code=ROLE_GROUP_DELTA_SOURCE).exists()
    ):
        raise ValidationError("本批次已有历史绩效补差依据，请继续用独立补差保留原版本。")
    try:
        with transaction.atomic():
            return PayrollBatch.objects.create(
                batch_code=code, revision_no=version, supersedes=prior, change_reason=reason,
                calculation_version=CALCULATION_VERSION, created_by_id=actor_id, updated_by_id=actor_id, **facts,
            )
    except IntegrityError:
        raise ValidationError("该批次版本已创建，请重新读取。") from None


@transaction.atomic
def open_pending_payroll(*, batch_id, employee_id, actor_id=None):
    """保留已识别员工但尚未匹配计薪任用的记录。"""
    batch = _batch(batch_id)
    if batch.status_code != RecordStatus.DRAFT or hasattr(batch, "successor"):
        raise ValidationError("请选择当前可编辑工资批次。")
    employee = _record(Employee.objects.select_for_update(), pk=employee_id)
    row, _ = batch.records.get_or_create(employee=employee, employment=None, defaults={
        "employee_name_snapshot": employee.full_name, "status_code": RecordStatus.INCOMPLETE,
        "incomplete_reason": "待选择计薪任用", "created_by_id": actor_id, "updated_by_id": actor_id,
    })
    return row


_REVISION_SCOPE = {
    "attendancemonth": ("employee_id", "employment_id", "period_month"),
    "performanceitem": ("item_key",),
    "payrolladjustment": ("adjustment_key",),
    "socialinput": ("employee_id", "period_month"),
    "specialevent": ("event_key",),
    "taxinput": ("payroll_record_id",),
    "violationparty": ("violation_id", "employee_id"),
}


def _confirmed(queryset, pk, **scope):
    row = _record(queryset, pk=pk, status_code=CONFIRMED, **scope)
    model = row._meta.model_name
    keys = _REVISION_SCOPE.get(model, ())
    if keys and queryset.model.objects.filter(
        status_code=CONFIRMED, revision_no__gt=row.revision_no, **{key: getattr(row, key) for key in keys},
    ).exists():
        raise ValidationError("来源已有已确认更正，请选择当前版本。")
    if model == "violationparty":
        violation = row.violation
        if violation.status_code != CONFIRMED or violation._meta.model.objects.filter(
            violation_key=violation.violation_key, revision_no__gt=violation.revision_no, status_code=CONFIRMED,
        ).exists():
            raise ValidationError("违规事实已有已确认更正，请选择当前版本。")
    return row


@transaction.atomic
def record_payroll_adjustment(*, employment_id, period_month, category_code, amount, reason, source,
                              special_event_id=None, violation_party_id=None, original_payroll_id=None,
                              supersedes_id=None, actor_id=None, wage_department_id=None):
    """登记明确有符号的工资层调整，工资确认前单独核对。"""
    from apps.hr.services.payroll_attendance_corrections import ATTENDANCE_DELTA_SOURCE
    from apps.hr.services.payroll_corrections import PERFORMANCE_DELTA_SOURCE
    from apps.hr.services.payroll_role_group_corrections import ROLE_GROUP_DELTA_SOURCE
    from apps.pm.violations_models import ViolationParty

    if (_date(period_month).day != 1 or category_code not in PayrollAdjustment.Category.values
        or special_event_id and violation_party_id
        or category_code == PayrollAdjustment.Category.CORRECTION and (special_event_id or violation_party_id)):
        raise ValidationError("请核对调整月份、类别及来源。")
    job = _record(Employment.objects.all(), pk=employment_id, status_code=CONFIRMED)
    _lock_payroll_source_projects(violation_party_id=violation_party_id)
    Employee.objects.select_for_update().get(pk=job.employee_id)
    if source is None and not (special_event_id or violation_party_id):
        raise ValidationError("请填写手工来源，或选择已确认的专项或违规责任。")
    source_fields = _source(source) if source is not None else None
    from apps.hr.services.manual_adjustments import SOURCE as MANUAL_PERFORMANCE_SOURCE
    from apps.hr.wage_entry_declaration import SOURCE as WAGE_ENTRY_SOURCE
    if bool(source_fields and source_fields["source_system_code"] == WAGE_ENTRY_SOURCE) != (wage_department_id is not None):
        raise ValidationError("工资奖扣原单须从正式登记入口保存。")
    if source_fields and source_fields["source_system_code"] == MANUAL_PERFORMANCE_SOURCE:
        raise ValidationError("手工绩效调整须从已确认绩效原单登记。")
    if source_fields and source_fields["source_system_code"] == ATTENDANCE_DELTA_SOURCE:
        raise ValidationError("结构化出勤补差须从原工资出勤行生成。")
    if source_fields and source_fields["source_system_code"] in (PERFORMANCE_DELTA_SOURCE, ROLE_GROUP_DELTA_SOURCE):
        raise ValidationError("结构化绩效补差须从原工资明细生成。")
    reference = _text(source.reference, "来源说明", 255) if source is not None and source.reference else None
    reason = _text(reason, "调整依据", 2000)
    amount = _amount(amount, signed=True)
    if (category_code == "REWARD" and money.d(amount) <= 0) or (category_code in ("PENALTY", "OTHER_PENALTY") and money.d(amount) >= 0):
        raise ValidationError("奖励须为正数，扣罚须为负数。")
    if special_event_id:
        event = _lock_special_adjustment_source(special_event_id, beneficiary_employment=job, period_month=period_month)
        key = _digest(["SPECIAL", job.pk, event.event_key])
        if source is None:
            reference = f"专项事实 #{event.pk} V{event.revision_no}"
    elif violation_party_id:
        party = _confirmed(ViolationParty.objects.select_related("violation"), violation_party_id,
                           employee_id=job.employee_id, hr_effect_code=ViolationParty.HREffect.WAGE_REVIEW)
        occurred_on = timezone.localdate(party.violation.occurred_at)
        if category_code != "PENALTY" or occurred_on < job.hired_on or (job.left_on and occurred_on > job.left_on):
            raise ValidationError("违规扣罚须匹配发生时的任用。")
        if source is None and (occurred_on.replace(day=1) > period_month or party.responsibility_code not in (
            ViolationParty.Responsibility.PRIMARY, ViolationParty.Responsibility.SHARED,
        )):
            raise ValidationError("请选择入账月当月或之前已确认的违规责任。")
        key = _digest(["VIOLATION", job.pk, party.violation.violation_key])
        if source is None:
            reference = f"违规事实 #{party.violation_id} V{party.violation.revision_no}，责任 #{party.pk} V{party.revision_no}"
    else:
        key = _digest([job.pk, source_fields["source_system_code"], source_fields["source_record_key"], source_fields["source_line_key"]])
    if category_code == "CORRECTION":
        original = _record(PayrollRecord.objects.select_related("batch"), pk=original_payroll_id, employment=job,
                           status_code=CONFIRMED, gross_confirmed_at__isnull=False)
        if not money.d(amount) or period_month < original.batch.period_month:
            raise ValidationError("补差金额须非零，入账月不能早于原工资月。")
    elif original_payroll_id:
        raise ValidationError("历史工资引用仅用于补差调整。")
    facts = {"employment_id": job.pk, "period_month": period_month, "adjustment_category_code": category_code,
             "reason": reason, "source_reference": reference, "special_event_id": special_event_id,
             "violation_party_id": violation_party_id, "original_payroll_record_id": original_payroll_id}
    if wage_department_id is not None:
        facts["manual_department_id"] = wage_department_id
    prior = PayrollAdjustment.objects.filter(adjustment_key=key).order_by("-revision_no").first()
    if source_fields is None:
        # 生成来源编号及版本时使用经办人明确选中的前版，保证相同提交可安全重送。
        previous_revision = _record(PayrollAdjustment.objects.all(), pk=supersedes_id, adjustment_key=key).revision_no if supersedes_id else 0
        source_fields = _source(FeedbackSource("HR_SPECIAL" if special_event_id else "PM_VIOLATION", key, str(previous_revision + 1)))
    repeated = PayrollAdjustment.objects.filter(**source_fields).first()
    if repeated:
        if repeated.adjustment_key == key and repeated.supersedes_id == supersedes_id and _open(repeated)["amount"] == amount and all(
            getattr(repeated, name) == value for name, value in facts.items()
        ):
            return repeated
        raise ValidationError("同一调整来源版本已有不同内容。")
    if violation_party_id:
        _require_current_violation_live_evidence(party)
    if (prior.pk if prior else None) != supersedes_id:
        raise ValidationError("调整事项已存在，请从当前版本更正。")
    if prior and prior.payroll_lines.filter(payroll_record__gross_confirmed_at__isnull=False).exists():
        raise ValidationError("已计入应发的调整须另建关联历史工资的差额事项。")
    row = PayrollAdjustment(adjustment_key=key, revision_no=prior.revision_no + 1 if prior else 1,
                            supersedes=prior, created_by_id=actor_id, updated_by_id=actor_id, **source_fields, **facts)
    _seal(row, {"amount": amount})
    try:
        with transaction.atomic():
            row.save(force_insert=True)
    except IntegrityError:
        raise ValidationError("调整来源已登记，请核对后重送。") from None
    return row


@transaction.atomic
def void_manual_adjustment(row, *, policy, reason):
    """与确认、工资试算共用员工锁。只撤销财务核算前的手工原单，不触及自动奖扣。"""
    from apps.hr.services import manual_adjustments, wage_entries
    from apps.hr.wage_entry_declaration import SOURCE as WAGE_SOURCE
    from apps.rbac.services.policy import PolicyDenied

    Employee.objects.select_for_update().get(pk=row.employment.employee_id)
    row = PayrollAdjustment.objects.select_for_update().get(pk=row.pk)
    if row.source_system_code == WAGE_SOURCE and row.manual_result_id is None:
        resource = wage_entries.RESOURCE
        if not wage_entries.reviewable(policy, row):
            raise PolicyDenied("field")
        wage_entries.require_open(row.employment_id, row.period_month)
    elif row.source_system_code == manual_adjustments.SOURCE and row.manual_result_id:
        resource = manual_adjustments.RESOURCE
        manual_adjustments.require_review_fields(policy, row)
    else:
        raise ValidationError("只能撤销手工登记的调整。")
    if policy.read_fields(resource, "view", row)["status_code"] != "PLAIN":
        raise PolicyDenied("field")
    policy.require_write_fields(resource, "void_draft", row, ("reason",))
    if (row.status_code != RecordStatus.DRAFT or row.confirmed_at or hasattr(row, "successor")
            or row.payroll_lines.exists()):
        raise ValidationError("只有未被工资采用的最新草稿可以撤销。")
    row.status_code = RecordStatus.VOID
    row.void_reason = _text(reason, "撤销原因", 255)
    row.updated_by_id = policy.current_user().pk
    row.save(update_fields=["status_code", "void_reason", "updated_by", "updated_at"])


@transaction.atomic
def confirm_payroll_adjustment(adjustment_id, *, actor_id=None):
    """确认工资层调整，核对专项事实未被绩效结果消费。"""
    row = _record(PayrollAdjustment.objects.select_related("employment"), pk=adjustment_id)
    _lock_payroll_source_projects(adjustment_ids=[row.pk])
    Employee.objects.select_for_update().get(pk=row.employment.employee_id)
    row.refresh_from_db()
    from apps.hr.wage_entry_declaration import SOURCE as WAGE_ENTRY_SOURCE
    if row.source_system_code == WAGE_ENTRY_SOURCE:
        from apps.hr.services.wage_entries import require_confirmation
        require_confirmation(row, actor_id)
    if row.manual_result_id:
        from apps.hr.services.manual_adjustments import approve_locked
        return approve_locked(row, actor_id)
    if row.status_code == CONFIRMED:
        return row
    if row.status_code != RecordStatus.DRAFT or hasattr(row, "successor"):
        raise ValidationError("请选择当前待确认调整。")
    _validate_adjustment_sources(row)
    return _confirm(row, actor_id)


def _lock_special_adjustment_source(event_id, **scope):
    """与专项更正确认共用事件首版锁，锁住后检查当前采用版本。"""
    event_key = SpecialEvent.objects.filter(pk=event_id).values_list("event_key", flat=True).first()
    if event_key is None:
        raise ValidationError("请选择存在且适用的专项事实。")
    SpecialEvent.objects.select_for_update().filter(event_key=event_key, revision_no=1).first()
    return _confirmed(SpecialEvent.objects.all(), event_id, **scope)


def _require_current_violation_live_evidence(party):
    from apps.pm.services.violations import violation_live_evidence_is_current

    if not violation_live_evidence_is_current(party):
        raise ValidationError("违规责任采用的实播场次或参与段已更正，请先复核项目违规责任。")


def _validate_adjustment_sources(row, *, lock_special_source=True):
    from apps.hr.performance_result_models import PerformanceItem
    from apps.hr.services.payroll_attendance_corrections import ATTENDANCE_DELTA_SOURCE, validate_attendance_correction
    from apps.hr.services.payroll_corrections import validate_performance_correction
    from apps.hr.services.payroll_role_group_corrections import ROLE_GROUP_DELTA_SOURCE, validate_role_group_correction
    from apps.pm.violations_models import ViolationParty

    if row.original_performance_line_id:
        validate_performance_correction(row)
    if row.source_system_code == ROLE_GROUP_DELTA_SOURCE:
        validate_role_group_correction(row)
    if row.source_system_code == ATTENDANCE_DELTA_SOURCE:
        validate_attendance_correction(row)
    if row.violation_party_id:
        party = _confirmed(ViolationParty.objects.select_related("violation"), row.violation_party_id)
        _require_current_violation_live_evidence(party)
    if row.special_event_id:
        if lock_special_source:
            event = _lock_special_adjustment_source(row.special_event_id)
        else:
            event = _confirmed(SpecialEvent.objects.all(), row.special_event_id)
        if PerformanceItem.objects.filter(
            special_event__event_key=event.event_key, employment_id=row.employment_id, status_code=CONFIRMED,
        ).exists():
            raise ValidationError("该专项已进入绩效结果，不能再次计入工资调整。")


def _units(value):
    try:
        amount = money.d(value)
        if not amount.is_finite() or amount < 0:
            raise ValueError
        DecimalValidator(8, 3)(amount)
        return amount
    except (ValueError, TypeError, ArithmeticError, ValidationError):
        raise ValidationError("请核对工资分段对应的出勤单位与数量。") from None


def _payable_dates(batch, employment):
    start = max(batch.business_period_start, employment.hired_on)
    end = batch.business_period_end
    if employment.left_on:
        end = min(end, employment.left_on + timedelta(days=1))
    if end <= start or start.month != (end - timedelta(days=1)).month:
        raise ValidationError("常规出勤核算须与该任用相交并落在同一业务月。")
    return start, end


def _effective_wages(job, start, end):
    from apps.hr.services.payroll_inputs import get_wage_standard_segments

    return get_wage_standard_segments(
        employee_id=job.employee_id, employment_id=job.pk, valid_from=start, valid_to=end,
    )


def _segment_identity(segment):
    return segment.standard.pk, segment.valid_from.isoformat(), segment.valid_to.isoformat()


def _wage_amounts(segment):
    from apps.hr.services.payroll_inputs import get_wage_standard_item_amount

    grouped = {"PRORATE": [], "NOT_PRORATE": []}
    for item in segment.standard.items.all():
        if item.attendance_policy_code not in grouped:
            raise WageCalculationError("wage_attendance_policy_unresolved")
        grouped[item.attendance_policy_code].append(get_wage_standard_item_amount(item))
    return {key: money.sum_money(values) if values else None for key, values in grouped.items()}


def _attendance_for(batch, job, attendance_id):
    start, end = _payable_dates(batch, job)
    attendance = _confirmed(AttendanceMonth.objects.all(), attendance_id, employment=job, period_month=start.replace(day=1))
    # 模拟联调用的逐日证据仅供开发环境试算，手工更正沿用模拟明细时同样受此限制。
    if not getattr(settings,"MBOSS_FEISHU_SIMULATION",False) and (
        attendance.source_system_code == "FEISHU_SIM" or attendance.evidence.filter(source_system_code="FEISHU_SIM").exists()
    ):
        raise ValidationError("正式工资须采用正式考勤依据。")
    assert_attendance_live_evidence_current(attendance)
    return start, end, attendance


def _assert_full_payroll_period_available(batch, job, start, end):
    """出勤改版或另起批次均不能重复确认同一任用的整薪期间。"""
    candidates = PayrollRecord.objects.filter(
        employment=job, attendance_month_id__isnull=False,
        batch__batch_kind_code__in=(PayrollBatch.Kind.REGULAR, PayrollBatch.Kind.ADHOC),
        batch__business_period_start__lt=end, batch__business_period_end__gt=start,
    ).exclude(batch__batch_code=batch.batch_code)
    attendance_lines = PayrollLine.objects.filter(line_code="ATTENDANCE").only("payroll_record_id", "source_snapshot")
    for previous in effective_payroll_records("gross", candidates).select_related("batch").prefetch_related(
        Prefetch("lines", queryset=attendance_lines, to_attr="frozen_attendance_lines"),
    ):
        try:
            intervals = [(date.fromisoformat(line.source_snapshot["from"]), date.fromisoformat(line.source_snapshot["to"]))
                         for line in previous.frozen_attendance_lines]
            if not intervals or any(left >= right for left, right in intervals):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            # 早期冻结行若缺日期，以原批次区间保守校验，不改写历史数据。
            intervals = [(previous.batch.business_period_start, previous.batch.business_period_end)]
        if any(left < end and start < right for left, right in intervals):
            raise ValidationError("该任用的计薪期间已进入其他工资批次，请按原批次更正或登记独立补差。")


def _payroll_start_assignment(job, start):
    assignment = Assignment.objects.filter(employment=job, status_code=CONFIRMED, valid_from__lte=start).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=start),
    ).order_by("-valid_from").first()
    if assignment is None:
        raise ValidationError("业务起日缺少可采用的任职归属。")
    return assignment


def get_payroll_wage_segments(*, batch_id, employment_id, attendance_id):
    """只读展示所选批次和确认出勤实际对应的工资版本与月标准。"""
    batch = _record(PayrollBatch.objects.all(), pk=batch_id)
    if batch.batch_kind_code == PayrollBatch.Kind.SUPPLEMENT:
        raise ValidationError("独立补差不采用工资标准和出勤。")
    job = _record(Employment.objects.all(), pk=employment_id, status_code=CONFIRMED)
    start, end, attendance = _attendance_for(batch, job, attendance_id)
    rows = []
    for segment in _effective_wages(job, start, end):
        standard_id, valid_from, valid_to = _segment_identity(segment)
        amounts = _wage_amounts(segment)
        rows.append({
            "wage_standard_id": standard_id, "valid_from": valid_from, "valid_to": valid_to,
            "standard_version": segment.standard.version_no, "standard_source": segment.standard.source_record_key,
            "standard_prorated_base": money.fmt(amounts["PRORATE"]) if amounts["PRORATE"] is not None else None,
            "standard_fixed_amount": money.fmt(amounts["NOT_PRORATE"]) if amounts["NOT_PRORATE"] is not None else None,
        })
    return {"segments": rows, "unit": attendance.get_unit_code_display(),
            "required_units": str(attendance.required_units), "credited_units": str(attendance.credited_units)}


def _allocation_facts(allocations):
    if not isinstance(allocations, (list, tuple)) or len(allocations) > 31:
        raise ValidationError("请按核算月内实际适用的工资段登记分段依据。")
    rows = []
    for item in allocations:
        if not isinstance(item, WageSegmentAllocation) or type(item.wage_standard_id) is not int or item.wage_standard_id < 1:
            raise ValidationError("请选择实际适用的工资标准版本。")
        rows.append([
            item.wage_standard_id, _date(item.valid_from).isoformat(), _date(item.valid_to).isoformat(),
            format(_units(item.required_units).normalize(), "f"), format(_units(item.credited_units).normalize(), "f"),
            _amount(item.prorated_base) if item.prorated_base is not None else None,
            _amount(item.fixed_amount) if item.fixed_amount is not None else None,
            _text(item.source_reference, "本段核定依据", 255),
        ])
    return rows


def _adopt_segment_amount(value, standard_amount):
    if standard_amount is not None and value is None:
        raise ValidationError("请填写该段适用工资项目的核定金额，确认为零时填写 0。")
    amount = money.d(value) if value is not None else money.ZERO
    if standard_amount is None and amount:
        raise ValidationError("该工资标准没有对应项目，不能为本段登记该类金额。")
    return amount


def _prorated_wage_amount(base, fixed, required, credited):
    """用原出勤折算公式计算一个核定工资段，单段金额落分。"""
    return money.round_money(money.add(money.div(money.mul(base, credited), required, quantize=False), fixed))


def _wage_lines(job, start, end, attendance, attendance_splits, allocations):
    segments = _effective_wages(job, start, end)
    if len(segments) > 1:
        if [tuple(item[:3]) for item in allocations] != [_segment_identity(segment) for segment in segments]:
            raise WageCalculationError("wage_segment_review_required")
        splits = [(money.d(item[3]), money.d(item[4])) for item in allocations]
    else:
        if allocations:
            raise ValidationError("仅有一段适用工资标准，请使用确认的月度出勤。")
        splits = [(_units(required), _units(credited)) for required, credited in attendance_splits] or [
            (attendance.required_units, attendance.credited_units),
        ]
    if len(segments) != len(splits):
        raise ValidationError("出勤分段数量与适用工资标准不一致。")
    if (money.sum_money(item[0] for item in splits), money.sum_money(item[1] for item in splits)) != (
        attendance.required_units, attendance.credited_units,
    ):
        raise WageCalculationError("wage_segment_attendance_mismatch")
    if any(required == 0 for required, _ in splits):
        raise WageCalculationError("wage_segment_zero_required")
    lines = []
    for index, (segment, (required, credited)) in enumerate(zip(segments, splits, strict=True)):
        amounts = _wage_amounts(segment)
        base, fixed = amounts["PRORATE"], amounts["NOT_PRORATE"]
        reference = None
        if allocations:
            _, _, _, _, _, allocated_base, allocated_fixed, reference = allocations[index]
            base = _adopt_segment_amount(allocated_base, base)
            fixed = _adopt_segment_amount(allocated_fixed, fixed)
        base, fixed = base or money.ZERO, fixed or money.ZERO
        # 每个工资段以核定金额应用原出勤公式，落分后汇总。
        amount = _prorated_wage_amount(base, fixed, required, credited)
        lines.append(("ATTENDANCE", amount, {"wage_standard_id": segment.standard.pk}, {
            "attendance_id": attendance.pk, "from": segment.valid_from.isoformat(), "to": segment.valid_to.isoformat(),
        }, {"required_units": str(required), "credited_units": str(credited), "standard_amount": money.fmt(base),
            "fixed_amount": money.fmt(fixed), "unit": attendance.get_unit_code_display(), "allocation_reference": reference}))
    return lines


def _selected_payroll_lines(job, batch, performance_ids, adjustment_ids, merge_basis, *, lock_special_source=True):
    from apps.hr.performance_result_models import PerformanceItem
    from apps.hr.services.payroll_attendance_corrections import ATTENDANCE_DELTA_SOURCE
    from apps.hr.services.performance_inputs import assert_performance_input_sources_current
    from apps.hr.services.performance_results import get_performance_item_amounts
    from apps.hr.services.payroll_role_group_corrections import ROLE_GROUP_DELTA_SOURCE

    if len(set(performance_ids)) != len(performance_ids) or len(set(adjustment_ids)) != len(adjustment_ids):
        raise ValidationError("请去除重复的绩效或调整明细。")
    if len(performance_ids) > 1:
        merge_basis = _text(merge_basis, "绩效汇总依据", 2000)
    # 同一任用的同一结果或事项在已冻结的有效批次中只计一次。
    candidates = PayrollRecord.objects.filter(employment=job).exclude(batch__batch_code=batch.batch_code)
    used = PayrollLine.objects.filter(payroll_record_id__in=effective_payroll_records("gross", candidates))
    lines = []
    management = {}
    for pk in sorted(performance_ids):
        item = _confirmed(PerformanceItem.objects.all(), pk, employment=job, period_month=batch.period_month)
        assert_manual_role_adoption_allowed(job, batch, item)
        if used.filter(performance_item__item_key=item.item_key).exists():
            raise ValidationError("绩效结果已计入有效工资批次，更正请按差额录入。")
        if item.performance_input_id:
            assert_performance_input_sources_current(item.performance_input_id)
        if item.member_plan_id and item.member_plan.scope_code != MemberPlan.Scope.ROOM:
            binding, adopted = item.member_plan, item.performance_input
            if binding.scope_code == MemberPlan.Scope.PROJECT:
                coverage = [(binding.project_id, adopted.business_period_start, adopted.business_period_end)]
            else:
                coverage = adopted.sources.filter(source_kind_code="MANAGED_SCOPE").values_list(
                    "managed_project_member__project_id", "covered_from", "covered_to",
                )
            for project_id, start, end in coverage:
                prior = management.setdefault((project_id, binding.role_code), [])
                if any(start < finish and initial < end for initial, finish in prior):
                    raise ValidationError("同一管理岗位在重叠期间只能采用同一品牌的一份绩效，请复核取舍。")
                prior.append((start, end))
        lines.append(("PERFORMANCE", get_performance_item_amounts(item).net_amount,
                      {"performance_item_id": item.pk}, {"result_revision": item.revision_no}, {}))
    for pk in sorted(adjustment_ids):
        item = _confirmed(PayrollAdjustment.objects.select_related("original_payroll_record__batch"),
                          pk, employment=job, period_month=batch.period_month)
        if used.filter(adjustment__adjustment_key=item.adjustment_key).exists():
            raise ValidationError("调整事项已计入有效工资批次。")
        if item.source_system_code == ROLE_GROUP_DELTA_SOURCE and batch.batch_kind_code != PayrollBatch.Kind.SUPPLEMENT:
            raise ValidationError("互斥角色组差额须采用独立补差批次。")
        if item.source_system_code == ATTENDANCE_DELTA_SOURCE and batch.batch_kind_code != PayrollBatch.Kind.SUPPLEMENT:
            raise ValidationError("出勤差额须采用独立补差批次。")
        _validate_adjustment_sources(item, lock_special_source=lock_special_source)
        provenance = {"adjustment_revision": item.revision_no}
        if item.manual_result_id:
            provenance.update(manual_performance_item_id=item.manual_result_id,
                              performance_business_month=item.manual_result.period_month.isoformat(),
                              manual_adjustment_id=item.pk)
        if original := item.original_payroll_record:
            provenance.update(original_payroll_record_id=original.pk, original_gross_fingerprint=original.gross_fingerprint,
                              original_period_month=original.batch.period_month.isoformat())
        if item.original_performance_line_id:
            provenance.update(original_performance_line_id=item.original_performance_line_id,
                              revised_performance_item_id=item.revised_performance_item_id)
        if item.source_system_code == ROLE_GROUP_DELTA_SOURCE:
            evidence = _open(item)
            provenance.update(original_role_group_line_id=evidence["original_line_id"],
                              role_group_key=evidence["original_group"]["group_key"])
        if item.source_system_code == ATTENDANCE_DELTA_SOURCE:
            evidence = _open(item)
            provenance.update(original_attendance_line_id=evidence["original_line_id"], revised_attendance_id=evidence["revised_attendance_id"],
                              revised_attendance_revision=evidence["revised_attendance_revision"])
        if item.special_event_id:
            provenance.update(special_event_id=item.special_event_id, special_event_revision=item.special_event.revision_no)
        if item.violation_party_id:
            party = item.violation_party
            provenance.update(violation_party_id=party.pk, violation_party_revision=party.revision_no,
                              violation_id=party.violation_id, violation_revision=party.violation.revision_no)
        lines.append((item.adjustment_category_code, money.d(_open(item)["amount"]),
                      {"adjustment_id": item.pk}, provenance, {}))
    return lines, merge_basis


def _supplement_assignment(batch, job, lines, attendance_id, performance_ids, attendance_splits):
    """独立补差沿用原工资归属，且每个结果只汇集同一原任职的已确认差额。"""
    if attendance_id is not None or performance_ids or attendance_splits or not lines or any(
        code != PayrollAdjustment.Category.CORRECTION for code, *_ in lines
    ):
        raise ValidationError("独立补差只纳入已确认的历史差额。")
    original_ids = {facts["original_payroll_record_id"] for _, _, _, facts, _ in lines}
    originals = PayrollRecord.objects.filter(pk__in=original_ids, employment=job,
        status_code=CONFIRMED, batch__period_month__lte=batch.period_month)
    assignments = set(originals.values_list("assignment_id", "department_id", "department_name_snapshot"))
    if originals.count() != len(original_ids) or len(assignments) != 1:
        raise ValidationError("同一补差结果须采用同一原任职归属的工资差额。")
    assignment_id, department_id, department_name = assignments.pop()
    if assignment_id is None:
        raise ValidationError("原工资缺少任职归属，请先核对。")
    return assignment_id, department_id, department_name


def _lock_payroll_source_projects(performance_ids=(), adjustment_ids=(), *, violation_party_id=None, role_groups=(), attendance_id=None):
    """项目归因和违规使用同一项目锁顺序，之后才锁员工。"""
    if not (performance_ids or adjustment_ids or violation_party_id or role_groups or attendance_id):
        return
    from apps.hr.performance_result_models import PerformanceItem
    from apps.hr.services.payroll_attendance_corrections import attendance_adjustment_project_ids
    from apps.hr.services.payroll_role_group_corrections import role_group_adjustment_project_ids
    from apps.hr.services.performance_inputs import lock_performance_input_source_projects
    from apps.pm.violations_models import ViolationParty

    adjustments = PayrollAdjustment.objects.filter(pk__in=adjustment_ids)
    corrected_items = adjustments.exclude(revised_performance_item_id=None).values("revised_performance_item_id")
    inputs = PerformanceItem.objects.filter(Q(pk__in=performance_ids) | Q(pk__in=corrected_items), performance_input_id__isnull=False)
    party_ids = set(adjustments.exclude(violation_party_id=None).values_list("violation_party_id", flat=True))
    if violation_party_id is not None:
        party_ids.add(violation_party_id)
    projects = set(ViolationParty.objects.filter(pk__in=party_ids).values_list("violation__project_id", flat=True))
    projects.update(role_group_project_ids(role_groups))
    projects.update(role_group_adjustment_project_ids(adjustments))
    if attendance_id:
        projects.update(attendance_live_project_ids([attendance_id]))
    if adjustment_ids:
        projects.update(attendance_adjustment_project_ids(adjustments))
    lock_performance_input_source_projects(inputs.values_list("performance_input_id", flat=True), additional_project_ids=projects)


@transaction.atomic
def preview_payroll_role_groups(*, batch_id, employment_id, performance_role_groups):
    """预览所选方案的完整角色组及将入薪的已确认候选。"""
    batch = _batch(batch_id)
    if batch.status_code != RecordStatus.DRAFT or hasattr(batch, "successor"):
        raise ValidationError("请选择当前可编辑工资批次。")
    job = _record(Employment.objects.all(), pk=employment_id, status_code=CONFIRMED)
    groups = normalize_role_groups(performance_role_groups)
    _lock_payroll_source_projects(role_groups=groups)
    Employee.objects.select_for_update().get(pk=job.employee_id)
    _, snapshot = resolve_role_groups(job, batch, groups)
    return {"items": snapshot, "preview_token": role_group_preview_token(job, batch, snapshot)}


def _revalidate_role_groups(job, batch, groups, payload):
    if groups:
        _, latest = resolve_role_groups(job, batch, groups)
        if latest != payload.get("performance_role_groups"):
            raise RoleGroupError("role_group_changed")


@transaction.atomic
def prepare_payroll(*, batch_id, employment_id, attendance_id=None, performance_ids=(), adjustment_ids=(),
                    attendance_splits=(), segment_allocations=(), performance_merge_basis="", performance_role_groups=(),
                    performance_role_group_preview_token=None, actor_id=None):
    """按批次试算应发，保存已采用的工资来源或历史补差明细。"""
    batch = _batch(batch_id)
    job = _record(Employment.objects.select_related("employee"), pk=employment_id, status_code=CONFIRMED)
    groups = normalize_role_groups(performance_role_groups)
    _lock_payroll_source_projects(performance_ids, adjustment_ids, role_groups=groups, attendance_id=attendance_id)
    Employee.objects.select_for_update().get(pk=job.employee_id)
    if batch.batch_kind_code == PayrollBatch.Kind.REGULAR:
        from apps.hr.services.manual_adjustments import due_adjustments
        outstanding = due_adjustments(job, batch).difference(adjustment_ids)
        adjustment_ids = (*adjustment_ids, *sorted(outstanding))
    allocations = _allocation_facts(segment_allocations)
    if allocations and attendance_splits:
        raise ValidationError("请选择一套明确的分段出勤和金额依据。")
    scope = [attendance_id, sorted(performance_ids), sorted(adjustment_ids),
             [[str(_units(a)), str(_units(b))] for a, b in attendance_splits], performance_merge_basis.strip()]
    existing = batch.records.filter(employment=job).first()
    if existing:
        facts = _open(existing)
        if (facts.get("request") == scope and facts.get("segment_allocations", []) == allocations
            and facts.get("performance_role_group_requests", []) == groups):
            if not existing.gross_confirmed_at:
                _revalidate_role_groups(job, batch, groups, facts)
                from apps.hr.services.payroll_attendance_corrections import ATTENDANCE_DELTA_SOURCE
                from apps.hr.services.payroll_role_group_corrections import ROLE_GROUP_DELTA_SOURCE

                for adjustment in PayrollAdjustment.objects.filter(
                    pk__in=adjustment_ids, source_system_code__in=(ROLE_GROUP_DELTA_SOURCE, ATTENDANCE_DELTA_SOURCE),
                ):
                    _validate_adjustment_sources(adjustment)
            if groups:
                verify_role_group_preview(job, batch, facts["performance_role_groups"], performance_role_group_preview_token)
            return existing
        raise ValidationError("该任用已试算，请从新的批次版本更正。")
    if batch.status_code != RecordStatus.DRAFT or hasattr(batch, "successor"):
        raise ValidationError("请选择当前可编辑工资批次。")
    with localcontext() as precision:
        precision.prec = 42
        lines, basis = _selected_payroll_lines(job, batch, performance_ids, adjustment_ids, performance_merge_basis)
        grouped_lines, grouped_snapshot = resolve_role_groups(job, batch, groups)
        if groups:
            verify_role_group_preview(job, batch, grouped_snapshot, performance_role_group_preview_token)
        lines.extend(grouped_lines)
        from apps.hr.services.manual_adjustments import require_originals_in_trial
        require_originals_in_trial(batch, lines)
        attendance = None
        if batch.batch_kind_code == PayrollBatch.Kind.SUPPLEMENT:
            assignment_id, department_id, department_name = _supplement_assignment(
                batch, job, lines, attendance_id, performance_ids, attendance_splits or allocations,
            )
        else:
            start, end, attendance = _attendance_for(batch, job, attendance_id)
            _assert_full_payroll_period_available(batch, job, start, end)
            assignment = _payroll_start_assignment(job, start)
            assignment_id, department_id, department_name = assignment.pk, assignment.department_id, assignment.department_name_snapshot
            lines = _wage_lines(job, start, end, attendance, attendance_splits, allocations) + lines
        totals = {code: money.sum_money(value for key, value, *_ in lines if key == code)
                  for code in ("ATTENDANCE", "PERFORMANCE", *PayrollAdjustment.Category.values)}
        gross = money.sum_money(totals.values())
        if gross < 0:
            raise ValidationError("应发为负数，须按批准的补差规则处理。")
        payload = {"gross_amount": _amount(gross), "request": scope, "performance_merge_basis": basis,
                   "amounts": {key: _amount(value, signed=True) for key, value in totals.items()}}
        if allocations:
            payload["segment_allocations"] = allocations
        if groups:
            payload["performance_role_group_requests"] = groups
            payload["performance_role_groups"] = grouped_snapshot
    row = batch.records.filter(employee=job.employee, employment=None).first() or PayrollRecord(batch=batch, employee=job.employee)
    row.employment = job
    row.assignment_id = assignment_id
    row.department_id = department_id
    row.department_name_snapshot = department_name or ""
    row.attendance_month = attendance
    row.employee_name_snapshot = job.employee.full_name
    row.employee_no_snapshot = job.employee_no
    row.status_code = RecordStatus.DRAFT
    row.incomplete_reason = ""
    row.created_by_id = row.created_by_id or actor_id
    row.updated_by_id = actor_id
    _seal(row, payload)
    row.save()
    for number, (code, value, references, provenance, details) in enumerate(lines, 1):
        line = PayrollLine(payroll_record=row, line_no=number, line_code=code, source_snapshot=provenance,
                           created_by_id=actor_id, updated_by_id=actor_id, **references)
        _seal(line, {"amount": _amount(value, signed=True), **details})
        line.save(force_insert=True)
    return row


def _gross_fingerprint(row, batch, lines):
    """按原确认顺序绑定任用、批次版本和各项应发密文。"""
    frozen_lines = [[line.pk, sha256(bytes(line.amount_ciphertext)).hexdigest()] for line in lines]
    return _digest([row.pk, batch.pk, batch.revision_no, row.employment_id, row.employee_no_snapshot,
                    row.currency_code, row.key_version, sha256(bytes(row.amount_ciphertext)).hexdigest(), frozen_lines])


def _validate_payroll_gross_sources(batch, row, payload, groups, *, lock_special_source=True):
    """复验已试算工资的实际来源。正式确认调用方仍须持有原有锁。"""
    if row.attendance_month_id:
        start, end, _ = _attendance_for(batch, row.employment, row.attendance_month_id)
        _assert_full_payroll_period_available(batch, row.employment, start, end)
        current = [_segment_identity(segment) for segment in _effective_wages(row.employment, start, end)]
        adopted = [(line.wage_standard_id, line.source_snapshot.get("from"), line.source_snapshot.get("to"))
                   for line in row.lines.filter(line_code="ATTENDANCE")]
        if current != adopted:
            raise WageCalculationError("wage_segments_changed")
    if batch.batch_kind_code == PayrollBatch.Kind.REGULAR:
        from apps.hr.services.manual_adjustments import due_adjustments
        if due_adjustments(row.employment, batch).difference(payload["request"][2]):
            raise ValidationError("已有新确认的手工绩效调整，请更正本月试算后再确认应发。")
    _selected_payroll_lines(
        row.employment, batch, *payload["request"][1:3], payload["performance_merge_basis"],
        lock_special_source=lock_special_source,
    )
    _revalidate_role_groups(row.employment, batch, groups, payload)


@transaction.atomic
def confirm_payroll_gross(payroll_id, *, actor_id=None):
    """固定应发、任用及计算明细，生成后续交接所需的应发指纹。"""
    batch, row = _payroll(payroll_id)
    if row.gross_confirmed_at:
        return row
    if batch.status_code != RecordStatus.DRAFT or hasattr(batch, "successor") or row.status_code != RecordStatus.DRAFT:
        raise ValidationError("请先补齐资料并完成本版工资试算。")
    payload = _open(row)
    groups = normalize_role_groups(payload.get("performance_role_group_requests", []))
    _lock_payroll_source_projects(*payload["request"][1:3], role_groups=groups, attendance_id=row.attendance_month_id)
    Employee.objects.select_for_update().get(pk=row.employee_id)
    _validate_payroll_gross_sources(batch, row, payload, groups)
    # 指纹绑定身份和原应发密文，实发回填只写独立密文，不会变更本指纹。
    # 常规补录可以更正任职的岗级，确认工资时另存当时采用值供历史查询。
    row.position_grade_level_snapshot = Assignment.objects.select_for_update().filter(pk=row.assignment_id).values_list(
        "position_grade_level", flat=True).first()
    row.gross_fingerprint = _gross_fingerprint(row, batch, row.lines.all())
    row.gross_confirmed_at = timezone.now()
    row.gross_confirmed_by_id = actor_id
    row.updated_by_id = actor_id
    row.save(update_fields=["position_grade_level_snapshot", "gross_fingerprint", "gross_confirmed_at",
                            "gross_confirmed_by", "updated_by", "updated_at"])
    return row


def payroll_finance_handoff(record):
    """对已冻结应发版本提供核税所需的最小交接字段。"""
    if not record.gross_confirmed_at:
        raise ValidationError("应发尚未确认。")
    return {"payroll_record_id": record.pk, "batch_id": record.batch_id, "batch_kind_code": record.batch.batch_kind_code,
            "employment_id": record.employment_id,
            "employee_no": record.employee_no_snapshot, "period_month": record.batch.period_month.isoformat(),
            "currency_code": record.currency_code, "gross_amount": _open(record)["gross_amount"],
            "gross_fingerprint": record.gross_fingerprint}


def _prepare_feedback(model, record, source, payload, supersedes_id, correction_reason, actor_id, **facts):
    """核对来源重送和版本，并返回原记录或待保存记录。"""
    origin = _source(source)
    reason = _text(correction_reason, "更正原因", 2000) if supersedes_id else ""
    reference = _text(source.reference, "来源说明", 255) if source.reference else None
    existing = model.objects.filter(**origin).first()
    if existing:
        if (existing.payroll_record_id == record.pk and existing.supersedes_id == supersedes_id
            and existing.correction_reason == reason and existing.source_reference == reference
            and all(getattr(existing, key) == value for key, value in facts.items()) and _open(existing) == payload):
            return existing, True
        raise ValidationError("同一财务来源版本已有不同内容，请重新核对。")
    prior = model.objects.filter(payroll_record=record).order_by("-revision_no").first()
    if (prior.pk if prior else None) != supersedes_id:
        raise ValidationError("已有财务反馈，更正须引用当前版本。")
    row = model(payroll_record=record, revision_no=prior.revision_no + 1 if prior else 1,
                supersedes=prior, correction_reason=reason, source_reference=reference,
                status_code=CONFIRMED, confirmed_at=timezone.now(), confirmed_by_id=actor_id,
                created_by_id=actor_id, updated_by_id=actor_id, **origin, **facts)
    return row, False


def _save_feedback(row, payload, replayed):
    if replayed:
        return row
    _seal(row, payload)
    try:
        with transaction.atomic():
            row.save(force_insert=True)
    except IntegrityError:
        raise ValidationError("财务反馈来源已登记，请核对所属版本后重送。") from None
    return row


def _feedback(model, record, source, payload, supersedes_id, correction_reason, actor_id, **facts):
    row, replayed = _prepare_feedback(model, record, source, payload, supersedes_id, correction_reason, actor_id, **facts)
    return _save_feedback(row, payload, replayed)


def _prepare_tax_feedback(record, *, gross_fingerprint, tax_amount, source, supersedes_id, correction_reason, actor_id):
    if not record.gross_confirmed_at or record.gross_fingerprint != gross_fingerprint:
        raise ValidationError("财务税额须匹配本次已确认应发指纹。")
    payload = {"tax_amount": _amount(tax_amount)}
    row, replayed = _prepare_feedback(TaxInput, record, source, payload, supersedes_id, correction_reason, actor_id,
                                      gross_fingerprint=gross_fingerprint)
    return row, payload, replayed


@transaction.atomic
def record_tax_feedback(*, payroll_id, gross_fingerprint, tax_amount, source, supersedes_id=None,
                        correction_reason="", actor_id=None):
    """登记财务确认的税额，迟到反馈只属于它所引用的应发。"""
    _, record = _payroll(payroll_id)
    row, payload, replayed = _prepare_tax_feedback(record, gross_fingerprint=gross_fingerprint, tax_amount=tax_amount,
                                                   source=source, supersedes_id=supersedes_id, correction_reason=correction_reason,
                                                   actor_id=actor_id)
    return _save_feedback(row, payload, replayed)


def _social_allocation_context(row, social):
    """复用多任用和历史已使用额的核对，返回是否须明确分配。"""
    month = social.period_month
    next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    multiple = Employment.objects.filter(employee_id=row.employee_id, status_code=CONFIRMED, hired_on__lt=next_month).filter(
        Q(left_on__isnull=True) | Q(left_on__gte=month),
    ).count() > 1
    candidates = PayrollRecord.objects.filter(employee_id=row.employee_id, social_input__period_month=month).exclude(
        batch__batch_code=row.batch.batch_code, employment_id=row.employment_id,
    )
    used = money.sum_money(_open(item, net=True)["personal_social_amount"] for item in effective_payroll_records("net", candidates))
    supplement = row.batch.batch_kind_code == PayrollBatch.Kind.SUPPLEMENT
    return supplement, bool(supplement or multiple or used), used


def _personal_share(row, social, reported, proposed, note):
    """社保按员工月确认，多任用扣项使用明确分额并核对上限。"""
    supplement, requires_allocation, used = _social_allocation_context(row, social)
    if not requires_allocation:
        if proposed is not None and money.d(_amount(proposed)) != reported:
            raise ValidationError("本员工只有一个任用，个人社保应与确认输入一致。")
        return reported, ""
    allocation_note = _text(note, "本次社保分额依据" if supplement else "社保分配依据", 2000)
    share = money.d(_amount(proposed))
    if money.add(share, used) > reported:
        raise ValidationError("任用分配合计超过确认的个人社保金额。")
    return share, allocation_note


def _payroll_net_amount(row, personal, tax_amount):
    net = money.sub(money.sub(_open(row)["gross_amount"], personal), tax_amount)
    if net < 0:
        raise ValidationError("实发为负数，须复核后另行处理。")
    return net


@transaction.atomic
def confirm_payroll_net(payroll_id, *, social_input_id, tax_input_id, personal_social_amount=None,
                        social_allocation_note="", actor_id=None):
    """以明确确认的个人社保与税额确认实发，保留财务反馈版本。"""
    from apps.hr.payroll_input_models import SocialInput
    from apps.hr.services.payroll_inputs import get_social_input_amounts

    batch, row = _payroll(payroll_id)
    if row.status_code == CONFIRMED:
        if (row.social_input_id, row.adopted_tax_id) == (social_input_id, tax_input_id):
            old = _open(row, net=True)
            if (personal_social_amount is None or old["personal_social_amount"] == _amount(personal_social_amount)) and (
                not social_allocation_note or old["social_allocation_note"] == social_allocation_note.strip()
            ):
                return row
        raise ValidationError("实发已经确认，请以更正版本处理差额。")
    if not row.gross_confirmed_at or batch.status_code != RecordStatus.DRAFT or hasattr(batch, "successor"):
        raise ValidationError("请先确认当前版本的应发。")
    Employee.objects.select_for_update().get(pk=row.employee_id)
    social = _confirmed(SocialInput.objects.all(), social_input_id, employee_id=row.employee_id, period_month=batch.period_month)
    tax = _confirmed(TaxInput.objects.all(), tax_input_id, payroll_record=row, gross_fingerprint=row.gross_fingerprint)
    reported = get_social_input_amounts(social).personal_amount
    if reported is None:
        raise ValidationError("个人社保金额尚未确认。")
    personal, basis = _personal_share(row, social, reported, personal_social_amount, social_allocation_note)
    tax_amount = tax_feedback_amount(tax)
    net = _payroll_net_amount(row, personal, tax_amount)
    _seal(row, {"net_amount": _amount(net), "personal_social_amount": _amount(personal),
                "social_allocation_note": basis, "tax_amount": tax_amount}, net=True)
    row.social_input, row.adopted_tax = social, tax
    return _confirm(row, actor_id, "social_input", "adopted_tax", "net_ciphertext", "net_key_version")


def payroll_close_manifest_digest(records):
    """按工资结果主键顺序固定封账时实际采用的应发和扣款版本。"""
    return _digest([[item.pk, item.gross_fingerprint, item.adopted_tax_id, item.social_input_id] for item in records])


@transaction.atomic
def close_payroll_batch(batch_id, *, actor_id=None):
    """全部任用实发确认后封账，历史更正以新批次版本承载。"""
    batch = _batch(batch_id)
    if batch.closed_at:
        return batch
    records = list(batch.records.order_by("pk"))
    if not records or hasattr(batch, "successor") or any(item.status_code != CONFIRMED for item in records):
        raise ValidationError("批次须包含工资结果且全部实发已确认后才能封账。")
    batch.input_manifest_digest = payroll_close_manifest_digest(records)
    batch.closed_at, batch.closed_by_id = timezone.now(), actor_id
    return _confirm(batch, actor_id, "input_manifest_digest", "closed_at", "closed_by")


@transaction.atomic
def record_payment_feedback(*, payroll_id, payment_status_code, occurred_at, source, payment_amount=None,
                            supersedes_id=None, correction_reason="", actor_id=None):
    """登记外部真实付款结果，确认工资不会生成付款成功事实。"""
    _, row = _payroll(payroll_id)
    if row.status_code != CONFIRMED or payment_status_code not in PaymentFeedback.Result.values:
        raise ValidationError("请核对实发结果及实际付款状态。")
    if not isinstance(occurred_at, datetime) or not timezone.is_aware(occurred_at):
        raise ValidationError("付款反馈需要含时区的实际发生时刻。")
    paid = payment_status_code == PaymentFeedback.Result.PAID
    amount = _amount(payment_amount) if payment_amount is not None else None
    if paid and (amount is None or money.d(amount) != money.d(_open(row, net=True)["net_amount"])):
        raise ValidationError("整笔付款成功金额须与本版实发一致。")
    if not paid and amount is not None:
        raise ValidationError("请在实际付款成功时填写本次成功金额。")
    return _feedback(PaymentFeedback, row, source, {"payment_amount": amount}, supersedes_id,
                     correction_reason, actor_id, payment_status_code=payment_status_code, occurred_at=occurred_at)
