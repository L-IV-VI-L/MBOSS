"""两项目月结验收的票款步骤，从同四张结算单追至票据、应收、到账与核销。"""

from datetime import datetime, time

from django.db import transaction

from apps.finance.services import invoices, receivables
from apps.finance.services.analytics import (
    Analysis, CASH_METRICS, INCOME_METRICS, ZONE, income_invoice,
)
from apps.finance.services.collection_analytics import collection_report
from apps.finance.services.reconciliation import last_day
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from kit import money


def _receive_and_invoice(project, source, on, amount, key, actor):
    """按实际到账开一张票。补票仍关联首月结算，发生日期在次月。"""
    issued = invoices.draft(project, {
        "project_id": project.pk, "invoice_no": key, "gross_amount": amount,
        "subject_code": "QA", "issuer_name": "两月验收模拟主体", "invoice_type": "电子普票",
        "source_record_key": key, "business_period_month": source.business_period_month,
        "settlement_period_month": source.settlement_period_month, "issued_on": on,
        "settlement_feedback_id": source.pk,
        "initial_adjustment_reason": "按本次实际到账分次开票" if money.d(amount) != source.settlement_amount else "",
    }, actor, key + "-D")
    invoices.apply_command(issued, "confirm", {}, actor, key + "-C", issued.action_version)
    receipt = record_settlement_feedback(
        project_id=project.pk, feedback_key=key + "-BANK", financial_record_key=key + "-BANK",
        business_period_month=source.business_period_month, settlement_period_month=on.replace(day=1),
        occurred_at=datetime.combine(on, time(12), ZONE), feedback_kind_code="COLLECTION",
        collection_amount=amount, source_record_key=key + "-BANK", source_version_key="1", actor_id=actor.pk,
    )
    return confirm_settlement_feedback(receipt.pk, actor_id=actor.pk)


@transaction.atomic
def replay_cash(actor, projects, months, settlements, code):
    """在专用两项目样本上办理两个月票款，核对两张实际看板使用的月度结果。"""
    first, second = months
    previous_debt = previous_receipt = None
    for month_index, month in enumerate(months):
        on = last_day(month)
        for project_index, project in enumerate(projects):
            source = settlements[month, project.pk]
            key = f"{code}-{month:%y%m}-{project_index + 1}"
            debt = receivables.record_receivable(
                project_id=project.pk, request_key=key + "-AR", receivable_no=key + "-AR",
                recognized_on=on, due_on=on, amount=money.fmt(source.settlement_amount),
                source_record_key=key + "-AR", business_period_month=source.business_period_month,
                settlement_feedback_id=source.pk, actor_id=actor.pk,
            )
            debt = receivables.confirm_receivable(debt.pk, actor_id=actor.pk)
            partial = month_index == 0 and project_index == 0
            amount = "1500.00" if partial else money.fmt(source.settlement_amount)
            receipt = _receive_and_invoice(project, source, on, amount, key, actor)
            receivables.allocate_receivable(
                debt.pk, request_key=key + "-ALLOC", receipt_id=receipt.pk, effective_on=on,
                amount="1200.00" if partial else amount, actor_id=actor.pk,
            )
            if partial:
                previous_debt, previous_receipt = debt, receipt

    # 首月 300 元已到账但尚未核销，次月另收 500 元。两笔分别核到原应收。
    on = last_day(second)
    key = code + "-SUPPLEMENT"
    extra = _receive_and_invoice(projects[0], settlements[first, projects[0].pk], on, "500.00", key, actor)
    for receipt, amount in ((previous_receipt, "300.00"), (extra, "500.00")):
        receivables.allocate_receivable(
            previous_debt.pk, request_key=key + "-" + amount, receipt_id=receipt.pk,
            effective_on=on, amount=amount, actor_id=actor.pk,
        )

    # 读取同一批项目的正式看板取数服务，所有敏感原单都应属于样本部门。
    departments = {project.department_id for project in projects}

    def check_scope(resource, department_id):
        assert department_id in departments, (resource, department_id)

    result = {}
    expected = (
        ("3000.00", "2500.00", "2500.00", "2200.00", "300.00", "800.00"),
        ("3000.00", "3500.00", "3500.00", "3800.00", "0.00", "0.00"),
    )
    for month, reference in zip(months, expected, strict=True):
        income = Analysis(projects, [month], last_day(month), INCOME_METRICS, False)
        cash = Analysis(projects, [month], last_day(month), CASH_METRICS, False)
        income_invoice(income, check_scope)
        collection_report(cash, check_scope)
        summary = {**income.result()[0], **cash.result()[0]}
        fields = ("income", "invoiced", "net_cash", "applied", "unapplied", "balance")
        assert tuple(summary[name] for name in fields) == reference, (month, summary)
        result[month.isoformat()] = summary
    return result
