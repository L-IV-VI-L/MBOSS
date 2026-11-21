"""按任用分别识别批次修订链中已达到应发和实发阶段的版本。"""

from django.db.models import Exists, OuterRef

from apps.hr.models import RecordStatus
from apps.hr.payroll_models import PayrollRecord


def effective_payroll_records(stage, queryset=None):
    """查询达到所选阶段的最新非作废记录。候选范围不限制替代版本的查询。"""
    if stage not in {"gross", "net"}:
        raise ValueError("工资版本阶段须为 gross 或 net。")
    eligible = {
        "employment_id__isnull": False,
        "gross_confirmed_at__isnull": False,
    }
    if stage == "net":
        eligible.update(status_code=RecordStatus.CONFIRMED, confirmed_at__isnull=False)
    latest_candidates = PayrollRecord.objects.filter(**eligible).exclude(
        status_code=RecordStatus.VOID,
    ).exclude(batch__status_code=RecordStatus.VOID)
    later = latest_candidates.filter(
        employment_id=OuterRef("employment_id"),
        batch__batch_code=OuterRef("batch__batch_code"),
        batch__revision_no__gt=OuterRef("batch__revision_no"),
    )
    rows = PayrollRecord.objects.all() if queryset is None else queryset
    return rows.filter(~Exists(later), **eligible).exclude(
        status_code=RecordStatus.VOID,
    ).exclude(batch__status_code=RecordStatus.VOID)
