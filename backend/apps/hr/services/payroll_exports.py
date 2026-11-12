"""按明确工资批次版本检查并生成冻结应发的财务交接 CSV。"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q

from apps.hr.models import PayrollBatch, RecordStatus
from apps.hr.services.handoff_csv import render_handoff_csv
from apps.hr.services.payroll import _amount, _batch, payroll_finance_handoff


GROSS_HANDOFF_FIELDS = (
    "batch_id", "batch_code", "batch_revision", "batch_kind_code", "period_month", "payroll_record_id",
    "employment_id", "employee_no", "currency_code", "gross_amount", "gross_fingerprint",
)
_TEXT_FIELDS = ("batch_code", "batch_kind_code", "employee_no", "currency_code", "gross_fingerprint")
_FROZEN_GROSS = (
    Q(gross_confirmed_at__isnull=False, status_code__in=(RecordStatus.DRAFT, RecordStatus.CONFIRMED),
      employment_id__isnull=False, employee_no_snapshot__isnull=False, amount_ciphertext__isnull=False)
    & ~Q(employee_no_snapshot="") & ~Q(gross_fingerprint="") & ~Q(key_version="")
)
_EXPORT_ERRORS = {
    "EMPTY": "当前批次版本没有工资记录。",
    "PENDING": "该批次版本须逐条确认应发后才能交接。",
    "VOID": "作废的批次版本无法交接。",
}


def _batch_id(value):
    if type(value) is not int or not 1 <= value < 2**63:
        raise ValidationError({"batch_id": "请选择有效的工资批次版本。"})
    return value


def _eligibility(batch):
    counts = batch.records.aggregate(record_count=Count("pk"), pending_count=Count("pk", filter=~_FROZEN_GROSS))
    if batch.status_code == RecordStatus.VOID:
        status = "VOID"
    elif counts["record_count"] == 0:
        status = "EMPTY"
    elif counts["pending_count"]:
        status = "PENDING"
    else:
        status = "READY"
    return {**counts, "status_code": status, "can_export": status == "READY"}


def get_payroll_gross_handoff_status(*, batch_id):
    """读取指定批次版本的交接资格。仅统计资料状态，不读取员工和薪资金额。"""
    batch = PayrollBatch.objects.filter(pk=_batch_id(batch_id)).first()
    if batch is None:
        raise ValidationError({"batch_id": "请选择存在的工资批次版本。"})
    return {
        "batch_id": batch.pk, "batch_code": batch.batch_code, "batch_revision": batch.revision_no,
        "period_month": batch.period_month.isoformat(),
        "current": not PayrollBatch.objects.filter(supersedes_id=batch.pk).exists(),
        **_eligibility(batch),
    }


def _gross_rows(batch):
    records = batch.records.only(
        "batch", "employee", "employment", "employee_no_snapshot", "currency_code", "gross_fingerprint",
        "gross_confirmed_at", "amount_ciphertext", "key_version",
    ).order_by("pk")
    for record in records.iterator(chunk_size=200):
        try:
            handoff = payroll_finance_handoff(record)
        except KeyError:
            raise ValidationError("冻结应发资料无法核对。") from None
        yield {**handoff, "batch_code": batch.batch_code, "batch_revision": batch.revision_no,
               "gross_amount": _amount(handoff["gross_amount"])}


@transaction.atomic
def export_payroll_gross_handoff_csv(*, batch_id):
    """生成指定版本的整批应发交接。批次无应发、记录未全部冻结或密文错误时拒绝整份。"""
    # 与试算、应发确认、封账使用同一批次锁，避免交接读取中途新增或更改工资记录。
    batch = _batch(_batch_id(batch_id))
    eligibility = _eligibility(batch)
    if not eligibility["can_export"]:
        raise ValidationError(_EXPORT_ERRORS[eligibility["status_code"]])

    return render_handoff_csv(GROSS_HANDOFF_FIELDS, _gross_rows(batch), text_fields=_TEXT_FIELDS)
