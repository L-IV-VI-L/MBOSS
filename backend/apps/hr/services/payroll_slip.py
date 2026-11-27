"""核对并读取可打印的单份已确认工资结果。"""

from collections import defaultdict
from decimal import localcontext
from hmac import compare_digest

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef

from apps.hr.models import PayrollBatch, PayrollRecord, RecordStatus
from apps.hr.payroll_models import PaymentFeedback
from apps.hr.services.payroll import _amount, _gross_fingerprint, _open, payroll_line_amount
from kit import money


CONFIRMED = RecordStatus.CONFIRMED
REVIEW_ERROR = "冻结工资资料无法安全核对，请复核原工资版本。"


def _confirmed_amounts(row, lines):
    # 应发指纹和认证密文分别校验明细集合及每项原金额。
    if not compare_digest(row.gross_fingerprint, _gross_fingerprint(row, row.batch, lines)):
        raise ValidationError(REVIEW_ERROR)
    gross = _open(row)
    gross_amount = _amount(gross.get("gross_amount"))
    totals = defaultdict(lambda: money.ZERO)
    printed_lines = []
    for line in lines:
        amount = _amount(payroll_line_amount(line), signed=True)
        totals[line.line_code] += money.d(amount)
        printed_lines.append({"line_no": line.line_no, "category_code": line.line_code, "amount": amount})
    stored_breakdown = gross.get("amounts")
    if not isinstance(stored_breakdown, dict):
        raise ValidationError(REVIEW_ERROR)
    breakdown = {code: money.d(_amount(value, signed=True)) for code, value in stored_breakdown.items()}
    if totals.keys() - breakdown.keys() or any(amount != totals[code] for code, amount in breakdown.items()):
        raise ValidationError(REVIEW_ERROR)
    if money.sum_money(totals.values()) != money.d(gross_amount):
        raise ValidationError(REVIEW_ERROR)

    # 实发保留原采用值。后到税额更正及社保分摊规则变动不改变该版核对单。
    net = _open(row, net=True)
    net_amount = _amount(net.get("net_amount"))
    social_amount = _amount(net.get("personal_social_amount"))
    tax_amount = _amount(net.get("tax_amount"))
    if money.d(gross_amount) - money.d(social_amount) - money.d(tax_amount) != money.d(net_amount):
        raise ValidationError(REVIEW_ERROR)
    adopted_tax = row.adopted_tax
    if (adopted_tax.payroll_record_id != row.pk or adopted_tax.gross_fingerprint != row.gross_fingerprint
            or adopted_tax.status_code != CONFIRMED or _amount(_open(adopted_tax).get("tax_amount")) != tax_amount):
        raise ValidationError(REVIEW_ERROR)
    social = row.social_input
    if social is None or social.employee_id != row.employee_id or social.period_month != row.batch.period_month or social.status_code != CONFIRMED:
        raise ValidationError(REVIEW_ERROR)
    return {"gross_amount": gross_amount, "personal_social_amount": social_amount, "tax_amount": tax_amount,
            "net_amount": net_amount, "lines": printed_lines}


def gross_composition(lines):
    """按已核对工资明细的实际方向汇总。同类加减逐行分开，社保和个税在实发环节另列。"""
    groups = {}
    additions = deductions = money.ZERO
    for line in lines:
        group = groups.setdefault(line["category_code"], {"additions": money.ZERO, "deductions": money.ZERO})
        amount = money.d(line["amount"])
        if amount < 0:
            group["deductions"] -= amount
            deductions -= amount
        else:
            group["additions"] += amount
            additions += amount
    return {
        "items": [{"category_code": code, "additions": money.fmt(group["additions"]),
                   "deductions": money.fmt(group["deductions"])} for code, group in groups.items()],
        "additions": money.fmt(additions), "deductions": money.fmt(deductions),
    }


def read_confirmed_payroll_amounts(row, lines):
    """核对原应发与实发密文及固定来源，供核对单和批次归档共用。"""
    try:
        with localcontext() as precision:
            precision.prec = 42
            return _confirmed_amounts(row, lines)
    except (ArithmeticError, KeyError, TypeError, ValueError, ValidationError):
        raise ValidationError(REVIEW_ERROR) from None


def _payment_status(row, net_amount):
    payment = row.paymentfeedback_entries.filter(status_code=CONFIRMED).order_by("-revision_no").first()
    if payment is None:
        return None
    status = payment.payment_status_code
    if status not in PaymentFeedback.Result.values:
        raise ValidationError(REVIEW_ERROR)
    value = _open(payment)["payment_amount"]
    if status == PaymentFeedback.Result.PAID:
        if _amount(value) != net_amount:
            raise ValidationError(REVIEW_ERROR)
    elif value is not None:
        raise ValidationError(REVIEW_ERROR)
    return status


def get_payroll_slip(*, payroll_id):
    """按精确工资记录返回冻结金额、实际明细和最近确认的付款状态。"""
    if type(payroll_id) is not int or not 1 <= payroll_id < 2**63:
        raise ValidationError({"payroll_id": "请选择有效的工资记录。"})
    successor = PayrollBatch.objects.filter(supersedes_id=OuterRef("batch_id"))
    row = PayrollRecord.objects.select_related("batch", "adopted_tax", "social_input").annotate(
        replaced=Exists(successor),
    ).filter(pk=payroll_id).first()
    if (row is None or row.status_code != CONFIRMED or row.batch.status_code == RecordStatus.VOID or not row.gross_confirmed_at
            or not row.confirmed_at or not row.employment_id or not row.employee_no_snapshot or not row.adopted_tax_id):
        raise ValidationError("请选择应发和实发均已确认且有效的工资记录。")

    lines = list(row.lines.only("payroll_record", "line_no", "line_code", "amount_ciphertext", "key_version").order_by("line_no"))
    amounts = read_confirmed_payroll_amounts(row, lines)
    try:
        payment_status = _payment_status(row, amounts["net_amount"])
    except (ArithmeticError, KeyError, TypeError, ValueError, ValidationError):
        raise ValidationError(REVIEW_ERROR) from None

    batch = row.batch
    return {
        "payroll_id": row.pk, "employee_name": row.employee_name_snapshot, "employee_no": row.employee_no_snapshot,
        "department_name": row.department_name_snapshot or None, "batch_id": batch.pk, "batch_code": batch.batch_code,
        "batch_revision": batch.revision_no, "batch_kind_code": batch.batch_kind_code, "batch_status_code": batch.status_code,
        "current": not row.replaced, "closed_at": batch.closed_at.isoformat() if batch.closed_at else None,
        "period_month": batch.period_month.isoformat(), "business_period_start": batch.business_period_start.isoformat(),
        "business_period_end": batch.business_period_end.isoformat(), "confirmed_at": row.confirmed_at.isoformat(),
        "currency_code": row.currency_code, "payment_status_code": payment_status, **amounts,
    }
