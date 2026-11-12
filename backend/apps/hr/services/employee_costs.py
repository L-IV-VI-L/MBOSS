"""复核并交付人员月成本，不向项目交付个人薪资构成。"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.hr.employee_cost_models import EmployeeMonthCost, EmployeeMonthCostLine
from apps.hr.models import Employee, Employment, RecordStatus
from apps.hr.payroll_input_models import SocialInput
from apps.hr.payroll_models import PayrollRecord
from apps.hr.services.payroll import _open as _payroll_gross_payload
from apps.hr.services.payroll_crypto import open_payroll_payload, seal_payroll_payload
from apps.hr.services.payroll_inputs import get_social_input_amounts
from apps.hr.services.performance_inputs import _id, _month, _text
from kit.money import ZERO, d, sum_money


COST_BASIS = "GROSS_PLUS_EMPLOYER_SOCIAL_V1"
CONFIRMED = RecordStatus.CONFIRMED
COMPONENT = EmployeeMonthCostLine.Component


@dataclass(frozen=True, slots=True)
class EmployerSocialAllocation:
    """本员工账单内经明确复核的一次任用单位缴费金额。"""

    employment_id: int
    amount: Decimal | str | int
    basis_reference: str


@dataclass(frozen=True, slots=True)
class EmployeeCostHandoff:
    """项目分摊需要的已确认成本版本和合计。"""

    cost_id: int
    employee_id: int
    period_month: date
    revision_no: int
    currency_code: str
    cost_basis_code: str
    cost_amount: Decimal


@dataclass(frozen=True, slots=True)
class CostLine:
    """待入库的来源和精确金额。"""

    kind: str
    employment_id: int
    source_id: int
    source_month: date
    amount: Decimal
    basis_reference: str | None = None

    @property
    def key(self):
        return f"{self.kind}:{self.source_id}:{self.employment_id}"


def _amount(value, field):
    try:
        amount = d(value)
        DecimalValidator(18, 2)(amount)
    except (TypeError, ValueError, ArithmeticError, ValidationError) as error:
        raise ValidationError({field: "金额须为最多两位小数的有效十进制数。"}) from error
    if amount < ZERO:
        raise ValidationError({field: "本口径下的应发工资和单位社保须为非负金额。"})
    return amount


def _cost_identity(cost):
    return [cost.employee_id, cost.period_month.isoformat(), cost.revision_no]


def _payload(cost):
    return open_payroll_payload(cost.amount_ciphertext, cost.key_version, purpose="employee-month-cost", identity=_cost_identity(cost))


def get_employee_month_cost_amount(cost):
    """在 HR 核对视图读取该版本合计，待补齐返回空值。"""
    value = _payload(cost)["cost_amount"]
    return d(value) if value is not None else None


def get_employee_month_cost_line_details(line):
    """在 HR 复核范围读取一条成本金额和拆分依据。"""
    return open_payroll_payload(line.amount_ciphertext, line.key_version, purpose="employee-month-cost-line",
                                identity=[*_cost_identity(line.employee_month_cost), line.consumption_key])


def get_employee_month_cost_handoff(cost_id):
    """读取已确认的指定版本，仅交付项目分摊所需合计。"""
    cost = EmployeeMonthCost.objects.filter(pk=_id(cost_id, "cost_id"), status_code=CONFIRMED).first()
    if cost is None:
        raise ValidationError({"cost_id": "请选择已确认的人员成本版本。"})
    value = get_employee_month_cost_amount(cost)
    if value is None:
        raise ValidationError({"cost_id": "已确认成本缺少可复核合计。"})
    return EmployeeCostHandoff(cost.pk, cost.employee_id, cost.period_month, cost.revision_no,
                               cost.currency_code, cost.cost_basis_code, value)


def _allocations(items):
    if not isinstance(items, (list, tuple)):
        raise ValidationError({"employer_allocations": "单位社保拆分须按任用逐条提供。"})
    values = {}
    for item in items:
        if not isinstance(item, EmployerSocialAllocation):
            raise ValidationError({"employer_allocations": "单位社保拆分明细不合法。"})
        employment_id = _id(item.employment_id, "employment_id")
        if employment_id in values:
            raise ValidationError({"employer_allocations": "同一任用不能重复分配单位社保。"})
        values[employment_id] = (_amount(item.amount, "employer_amount"), _text(item.basis_reference, "basis_reference", 2000))
    return values


def _payroll_ids(values):
    if not isinstance(values, (list, tuple)):
        raise ValidationError({"payroll_record_ids": "请明确选择纳入成本的工资来源版本。"})
    ids = sorted(_id(value, "payroll_record_ids") for value in values)
    if len(ids) != len(set(ids)):
        raise ValidationError({"payroll_record_ids": "同一工资来源不能重复计入。"})
    return ids


def _jobs(employee_id, month):
    last = month.replace(day=monthrange(month.year, month.month)[1])
    employments = Employment.objects.filter(employee_id=employee_id, status_code=CONFIRMED, hired_on__lte=last)
    return set(employments.filter(Q(left_on__isnull=True) | Q(left_on__gte=month)).values_list("id", flat=True))


def _gross_lines(employee_id, month, payroll_ids):
    chosen = PayrollRecord.objects.filter(pk__in=payroll_ids, employee_id=employee_id, batch__period_month=month)
    chosen = list(chosen.select_related("batch", "employment").order_by("id"))
    if len(chosen) != len(payroll_ids) or any(
        row.status_code == RecordStatus.VOID or row.batch.status_code == RecordStatus.VOID
        or row.employment_id is None or row.employment.employee_id != employee_id
        or row.employment.status_code != CONFIRMED or row.currency_code != "CNY" for row in chosen
    ):
        raise ValidationError({"payroll_record_ids": "工资来源须属于该员工、核算月和已确认任用，且使用人民币。"})
    keys = {(row.batch.batch_code, row.employment_id) for row in chosen}
    if len(keys) != len(chosen):
        raise ValidationError({"payroll_record_ids": "同一任用同一工资批次只可纳入一版应发。"})
    lines = []
    for row in chosen:
        newer = PayrollRecord.objects.filter(
            employee_id=employee_id, employment_id=row.employment_id, batch__batch_code=row.batch.batch_code,
            batch__revision_no__gt=row.batch.revision_no, gross_confirmed_at__isnull=False,
        ).exclude(status_code=RecordStatus.VOID).exclude(batch__status_code=RecordStatus.VOID)
        if newer.exists():
            raise ValidationError({"payroll_record_ids": "应发已有确认更正，请采用该工资批次的最新应发版本。"})
        if not row.gross_confirmed_at or not row.gross_fingerprint:
            continue
        # 只解密已冻结应发，成本不读取实发、税额或付款信息。
        amount = _amount(_payroll_gross_payload(row).get("gross_amount"), "gross_amount")
        lines.append(CostLine(COMPONENT.GROSS_WAGE, row.employment_id, row.pk, row.batch.period_month, amount))
    departments = {row.department_id for row in chosen}
    return lines, departments.pop() if len(departments) == 1 else None


def _social_lines(employee_id, month, social_id, jobs, allocations):
    if set(allocations) - jobs:
        raise ValidationError({"employer_allocations": "单位社保分配须对应本次员工成本纳入的有效任用。"})
    if social_id is None:
        return [], "缺少单位社保来源"
    source = SocialInput.objects.filter(pk=social_id, employee_id=employee_id, period_month=month, status_code=CONFIRMED).first()
    if source is None or SocialInput.objects.filter(
        employee_id=employee_id, period_month=month, status_code=CONFIRMED, revision_no__gt=source.revision_no,
    ).exists():
        raise ValidationError({"social_input_id": "请选择该员工和核算月最新已确认的社保账单。"})
    employer_total = get_social_input_amounts(source).employer_amount
    if employer_total is None:
        return [], "单位社保金额待确认"
    if not jobs:
        return [], "单位社保归属任用待确认"
    if len(jobs) == 1 and not allocations:
        return [CostLine(COMPONENT.EMPLOYER_SOCIAL, next(iter(jobs)), source.pk, source.period_month, employer_total)], None
    total = sum_money(value for value, _ in allocations.values())
    if total > employer_total:
        raise ValidationError({"employer_allocations": "单位社保拆分合计不能超过已确认账单金额。"})
    lines = [CostLine(COMPONENT.EMPLOYER_SOCIAL, job, source.pk, source.period_month, value, basis)
             for job, (value, basis) in sorted(allocations.items())]
    return lines, None if set(allocations) == jobs and total == employer_total else "单位社保任用拆分待确认或尚未分配完整"


def _evaluate(employee_id, month, payroll_ids, social_id, allocations):
    gross_lines, department_id = _gross_lines(employee_id, month, payroll_ids)
    gross_jobs = {line.employment_id for line in gross_lines}
    jobs = _jobs(employee_id, month) | gross_jobs
    social_lines, social_pending = _social_lines(employee_id, month, social_id, jobs, allocations)
    missing = []
    if not gross_lines or len(gross_lines) != len(payroll_ids) or jobs - gross_jobs:
        missing.append("缺少适用任用的已确认应发")
    if social_pending:
        missing.append(social_pending)
    lines = gross_lines + social_lines
    amount = _amount(sum_money(line.amount for line in lines), "cost_amount") if not missing else None
    return lines, department_id, amount, "；".join(missing) or None


def _manifest(lines):
    facts = [[line.key, line.source_month.isoformat()] for line in lines]
    return sha256(json.dumps(facts, separators=(",", ":")).encode("utf-8")).hexdigest()


def _write_lines(cost, lines, actor_id):
    records = []
    for number, line in enumerate(lines, start=1):
        ciphertext, version = seal_payroll_payload(
            {"amount": format(line.amount, ".2f"), "basis_reference": line.basis_reference}, purpose="employee-month-cost-line",
            identity=[*_cost_identity(cost), line.key],
        )
        source = {"payroll_record_id" if line.kind == COMPONENT.GROSS_WAGE else "social_input_id": line.source_id}
        records.append(EmployeeMonthCostLine(
            **source, employee_month_cost=cost, employment_id=line.employment_id, line_no=number,
            cost_component_code=line.kind, business_period_month=line.source_month, consumption_key=line.key,
            amount_ciphertext=ciphertext, key_version=version, created_by_id=actor_id, updated_by_id=actor_id,
        ))
    EmployeeMonthCostLine.objects.bulk_create(records)


@transaction.atomic
def prepare_employee_month_cost(*, employee_id, period_month, payroll_record_ids, social_input_id=None,
                                employer_allocations=(), supersedes_id=None, correction_reason=None, actor_id=None):
    """固定应发和单位社保来源；资料缺失保留待处理，变更另存一版。"""
    employee_id = _id(employee_id, "employee_id")
    month = _month(period_month)
    payroll_ids = _payroll_ids(payroll_record_ids)
    social_id = _id(social_input_id, "social_input_id", optional=True)
    allocations = _allocations(employer_allocations)
    previous_id = _id(supersedes_id, "supersedes_id", optional=True)
    reason = _text(correction_reason, "correction_reason", 2000, optional=True)
    if not Employee.objects.select_for_update().filter(pk=employee_id).exists():
        raise ValidationError({"employee_id": "员工不存在。"})
    request = {"payroll_ids": payroll_ids, "social_id": social_id, "reason": reason, "allocations": [
        [job, format(amount, ".2f"), basis] for job, (amount, basis) in sorted(allocations.items())
    ]}
    chain = EmployeeMonthCost.objects.filter(employee_id=employee_id, period_month=month)
    existing = chain.filter(supersedes_id=previous_id).first()
    if existing is not None and _payload(existing)["request"] == request:
        return existing
    previous = chain.order_by("-revision_no").first()
    if (previous.pk if previous else None) != previous_id or (previous is not None and reason is None):
        raise ValidationError({"supersedes_id": "更正人员成本须引用最新版本并填写原因。"})
    lines, department_id, amount, missing = _evaluate(employee_id, month, payroll_ids, social_id, allocations)
    cost = EmployeeMonthCost(
        employee_id=employee_id, department_id=department_id, period_month=month, supersedes=previous,
        revision_no=previous.revision_no + 1 if previous else 1, cost_basis_code=COST_BASIS,
        input_manifest_digest=_manifest(lines), incomplete_reason=missing, correction_reason=reason,
        status_code=RecordStatus.INCOMPLETE if missing else RecordStatus.DRAFT, created_by_id=actor_id, updated_by_id=actor_id,
    )
    cost.amount_ciphertext, cost.key_version = seal_payroll_payload(
        {"cost_amount": format(amount, ".2f") if amount is not None else None, "request": request},
        purpose="employee-month-cost", identity=_cost_identity(cost),
    )
    cost.save(force_insert=True)
    _write_lines(cost, lines, actor_id)
    return cost


@transaction.atomic
def confirm_employee_month_cost(cost_id, *, actor_id=None):
    """复核可消费的工资版本和单位社保，确认后保留历史成本。"""
    cost_id = _id(cost_id, "cost_id")
    employee_id = EmployeeMonthCost.objects.filter(pk=cost_id).values_list("employee_id", flat=True).first()
    if employee_id is None:
        raise ValidationError({"cost_id": "人员成本版本不存在。"})
    Employee.objects.select_for_update().get(pk=employee_id)
    cost = EmployeeMonthCost.objects.get(pk=cost_id)
    if cost.status_code == CONFIRMED:
        return cost
    if cost.status_code != RecordStatus.DRAFT or hasattr(cost, "successor"):
        raise ValidationError({"cost_id": "请选择尚未被替代且资料齐全的成本版本。"})
    payload = _payload(cost)
    request = payload["request"]
    allocations = {job: (d(value), basis) for job, value, basis in request["allocations"]}
    lines, department_id, amount, missing = _evaluate(employee_id, cost.period_month, request["payroll_ids"], request["social_id"], allocations)
    if (missing or department_id != cost.department_id or _manifest(lines) != cost.input_manifest_digest
        or format(amount, ".2f") != payload["cost_amount"]):
        raise ValidationError({"cost_id": "成本来源或分配已变更，请重新生成版本。"})
    cost.status_code = CONFIRMED
    cost.confirmed_at = timezone.now()
    cost.confirmed_by_id = actor_id
    cost.updated_by_id = actor_id
    cost.save(update_fields=["status_code", "confirmed_at", "confirmed_by", "updated_by", "updated_at"])
    return cost
