"""按当时的任用与部门区间回填已有出勤的历史归属，保留无法唯一归属的空值。"""
from calendar import monthrange

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q


def backfill(apps, schema_editor):
    """只使用迁移时的模型；缺任用、部门变动或覆盖有空档时保持未归属。"""
    db = schema_editor.connection.alias
    months = apps.get_model("hr", "AttendanceMonth").objects.using(db)
    jobs = apps.get_model("hr", "Assignment").objects.using(db)
    groups = months.filter(employment__isnull=False).order_by("employment_id", "period_month").values_list(
        "employment_id", "period_month", "employment__hired_on", "employment__left_on").distinct()
    for job_id, month, hired, left in groups.iterator(chunk_size=500):
        start = max(hired, month)
        month_end = month.replace(day=monthrange(month.year, month.month)[1])
        last = min(left or month_end, month_end)
        if last < start:
            continue
        spans = jobs.filter(employment_id=job_id, status_code="CONFIRMED", valid_from__lte=last).filter(
            Q(valid_to__gt=start) | Q(valid_to__isnull=True)).order_by("valid_from")
        department = None
        covered = start.toordinal() - 1
        for begin, end, dept in spans.values_list("valid_from", "valid_to", "department_id"):
            if not dept or department not in (None, dept) or begin.toordinal() > covered + 1:
                break
            department = dept
            covered = max(covered, end.toordinal() - 1 if end else last.toordinal())
        else:
            if department is not None and covered >= last.toordinal():
                months.filter(employment_id=job_id, period_month=month).update(department_id=department)


class Migration(migrations.Migration):
    dependencies = [("hr", "0012_employee_account")]
    operations = [
        migrations.AddField(model_name="attendancemonth", name="department",
                            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                    related_name="+", to="org.department")),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
