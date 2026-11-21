"""实际付款以终审批次和原始行定位；每次分次付款分别进入自己的成本期间。"""
from django.db import models
from django.db.models import Q


class ReimbursementPaymentLine(models.Model):
    approval = models.ForeignKey("fin.FinancialAction", on_delete=models.PROTECT, related_name="+")
    payment_event = models.OneToOneField("fin.FinancialAction", on_delete=models.PROTECT, related_name="+")
    line_no = models.PositiveSmallIntegerField()
    paid_on = models.DateField()
    payment_reference = models.CharField(max_length=128)
    paid_amount = models.DecimalField(max_digits=18, decimal_places=2)
    category_code = models.CharField(max_length=32)
    subcategory_code = models.CharField(max_length=32)
    expense_category_code = models.CharField(max_length=32)
    assignment = models.CharField(max_length=12, default="UNASSIGNED")
    expense_input = models.ForeignKey("pm.ExpenseInput", null=True, on_delete=models.PROTECT, related_name="+")
    allocation = models.ForeignKey("pm.ExpenseAllocation", null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "fin_reimbursement_payment_line"
        constraints = [
            models.UniqueConstraint(fields=("approval", "line_no", "payment_reference"), name="fin_exp_pay_row_voucher"),
            models.CheckConstraint(condition=Q(paid_amount__gt=0), name="fin_exp_pay_positive"),
            models.CheckConstraint(condition=Q(assignment__in=("DIRECT","UNASSIGNED","COMPANY","SHARED")), name="fin_exp_pay_assignment"),
        ]
