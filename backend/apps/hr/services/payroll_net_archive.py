"""读取所选封账工资版本并生成内部实发归档。"""

from hmac import compare_digest

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Prefetch, Q

from apps.hr.models import PayrollBatch, PayrollLine, RecordStatus
from apps.hr.services.handoff_csv import render_handoff_csv
from apps.hr.services.payroll import _batch, payroll_close_manifest_digest
from apps.hr.services.payroll_exports import _batch_id
from apps.hr.services.payroll_slip import read_confirmed_payroll_amounts


NET_ARCHIVE_FIELDS = (
    "batch_id", "batch_code", "batch_revision", "batch_kind_code", "period_month", "payroll_record_id",
    "employment_id", "employee_no", "currency_code", "gross_amount", "tax_amount", "personal_social_amount",
    "net_amount", "closed_at",
)
_TEXT_FIELDS = ("batch_code", "batch_kind_code", "employee_no", "currency_code")
_FROZEN_NET = (
    Q(status_code=RecordStatus.CONFIRMED, confirmed_at__isnull=False, gross_confirmed_at__isnull=False,
      employment_id__isnull=False, employee_no_snapshot__isnull=False, amount_ciphertext__isnull=False,
      net_ciphertext__isnull=False, adopted_tax_id__isnull=False, social_input_id__isnull=False)
    & ~Q(employee_no_snapshot="") & ~Q(gross_fingerprint="") & ~Q(key_version="") & ~Q(net_key_version="")
)
_EXPORT_ERRORS = {
    "EMPTY": "该批次版本没有工资记录。",
    "PENDING": "请先补齐并确认该批次版本的全部实发结果。",
    "UNCLOSED": "请先封账，再下载实发归档。",
    "VOID": "作废的工资批次不能导出归档。",
}


def _archive_eligibility(batch):
    counts = batch.records.aggregate(record_count=Count("pk"), pending_count=Count("pk", filter=~_FROZEN_NET))
    if batch.status_code == RecordStatus.VOID:
        status = "VOID"
    elif not counts["record_count"]:
        status = "EMPTY"
    elif counts["pending_count"]:
        status = "PENDING"
    elif batch.status_code != RecordStatus.CONFIRMED or not batch.closed_at:
        status = "UNCLOSED"
    else:
        status = "READY"
    return {**counts, "status_code": status, "can_export": status == "READY"}


def get_payroll_net_archive_status(*, batch_id):
    """预检只统计状态，下载时再校验原封账清单和逐条密文。"""
    batch = PayrollBatch.objects.filter(pk=_batch_id(batch_id)).first()
    if batch is None:
        raise ValidationError({"batch_id": "请选择存在的工资批次版本。"})
    return {
        "batch_id": batch.pk, "batch_code": batch.batch_code, "batch_revision": batch.revision_no,
        "batch_kind_code": batch.batch_kind_code, "period_month": batch.period_month.isoformat(),
        "current": not hasattr(batch, "successor"), "closed_at": batch.closed_at.isoformat() if batch.closed_at else None,
        **_archive_eligibility(batch),
    }


def _archive_rows(batch):
    line_rows = PayrollLine.objects.only(
        "payroll_record", "line_no", "line_code", "amount_ciphertext", "key_version",
    ).order_by("line_no")
    records = batch.records.select_related("batch", "adopted_tax", "social_input").prefetch_related(
        Prefetch("lines", queryset=line_rows),
    ).order_by("pk")
    batch_fields = {
        "batch_id": batch.pk, "batch_code": batch.batch_code, "batch_revision": batch.revision_no,
        "batch_kind_code": batch.batch_kind_code, "period_month": batch.period_month.isoformat(),
        "closed_at": batch.closed_at.isoformat(),
    }
    for record in records.iterator(chunk_size=200):
        amounts = read_confirmed_payroll_amounts(record, record.lines.all())
        yield {
            **batch_fields, "payroll_record_id": record.pk, "employment_id": record.employment_id,
            "employee_no": record.employee_no_snapshot, "currency_code": record.currency_code,
            **{key: amounts[key] for key in ("gross_amount", "tax_amount", "personal_social_amount", "net_amount")},
        }


@transaction.atomic
def export_payroll_net_archive_csv(*, batch_id):
    """所有冻结结果核对成功后才返回文件，不登记付款或改变工资。"""
    batch = _batch(_batch_id(batch_id))
    eligibility = _archive_eligibility(batch)
    if not eligibility["can_export"]:
        raise ValidationError(_EXPORT_ERRORS[eligibility["status_code"]])
    manifest = batch.records.only("gross_fingerprint", "adopted_tax", "social_input").order_by("pk")
    digest = payroll_close_manifest_digest(manifest.iterator(chunk_size=200))
    if not compare_digest(batch.input_manifest_digest, digest):
        raise ValidationError("封账清单无法核对，请复核原批次版本。")
    return render_handoff_csv(NET_ARCHIVE_FIELDS, _archive_rows(batch), text_fields=_TEXT_FIELDS)
