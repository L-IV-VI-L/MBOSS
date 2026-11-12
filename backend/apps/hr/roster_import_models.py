"""首次入职导入的原台账人员行与任用记录。"""

from django.db import models
from django.db.models import Q

from apps.hr.models import HrRecord


class RosterImportSource(HrRecord):
    """一个长期台账及原人员行只能建档一次，事实摘要只用于重放核对。"""

    source_record_key = models.CharField(max_length=128)
    source_line_key = models.CharField(max_length=64)
    payload_sha256 = models.CharField(max_length=64, editable=False)
    first_row_number = models.PositiveIntegerField()
    employment = models.OneToOneField(
        "hr.Employment", on_delete=models.PROTECT, related_name="roster_import_source",
    )

    class Meta:
        db_table = "hr_roster_import_source"
        constraints = [
            models.UniqueConstraint(fields=["source_record_key", "source_line_key"], name="hr_roster_import_origin_uniq"),
            models.CheckConstraint(
                condition=Q(first_row_number__gte=2) & ~Q(source_record_key="") & ~Q(source_line_key="") & ~Q(payload_sha256=""),
                name="hr_roster_import_source_valid",
            ),
        ]
