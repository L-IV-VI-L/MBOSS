"""项目角色月度提成的逻辑范围、修订和个人分额来源。"""

from django.db import models


class CommissionRun(models.Model):
    """项目、角色、月份、领取范围构成经济身份，批次或配置版本只产生修订。"""

    rule = models.ForeignKey("hr.ProjectCommissionRule", on_delete=models.PROTECT)
    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT)
    role_code = models.CharField(max_length=32)
    period_month = models.DateField()
    # 同角色共享池取 0，独立计提取任用编号。
    subject = models.PositiveBigIntegerField()
    revision = models.PositiveIntegerField()
    digest = models.CharField(max_length=64)
    member_count = models.PositiveIntegerField()
    distribution_mode = models.CharField(max_length=16, blank=True, default="")
    bases = models.ManyToManyField("pm.RoleMonthBasis", related_name="commission_runs")

    class Meta:
        db_table = "hr_commission_run"
        constraints = [
            models.UniqueConstraint(fields=("project", "role_code", "period_month", "subject", "revision"),
                                    name="hr_commission_run_revision"),
            models.CheckConstraint(condition=models.Q(member_count__gt=0, revision__gt=0),
                                   name="hr_commission_run_positive"),
        ]


class CommissionShare(models.Model):
    """以任用分配同一份业务金额，尾差顺序和原始绩效输入可回查。"""

    run = models.ForeignKey(CommissionRun, related_name="shares", on_delete=models.PROTECT)
    employment = models.ForeignKey("hr.Employment", on_delete=models.PROTECT)
    source = models.OneToOneField("hr.PerformanceInput", related_name="commission_share", on_delete=models.PROTECT)
    ordinal = models.PositiveIntegerField()

    class Meta:
        db_table = "hr_commission_share"
        constraints = [
            models.UniqueConstraint(fields=("run", "employment"), name="hr_commission_one_share"),
            models.UniqueConstraint(fields=("run", "ordinal"), name="hr_commission_share_order"),
        ]
