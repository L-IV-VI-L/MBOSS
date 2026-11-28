"""在已确认的绩效版本上登记人工差额，同任用的应发确认和调整审批共用员工锁。"""
from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import Decimal
from functools import cache

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from apps.core.models import User
from apps.hr.manual_adjustment_declaration import INPUTS, RESOURCE, REVIEW_FIELDS
from apps.hr.models import Assignment, Employee, RecordStatus
from apps.hr.payroll_models import PayrollAdjustment, PayrollBatch, PayrollLine, PayrollRecord
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.services.attendance_ownership import covered_department, month_department
from apps.hr.services.payroll import _amount, _confirm, _digest, _open, _seal, _text
from apps.hr.services.payroll_versions import effective_payroll_records
from apps.hr.services.performance_results import get_performance_item_amounts
from apps.rbac.api.business import check_target
from apps.rbac.services.policy import PolicyDenied, for_user


SOURCE = "HR_MANUAL_PERFORMANCE"
CONFIRMED = RecordStatus.CONFIRMED


def current_results():
    newer = PerformanceItem.objects.filter(item_key=OuterRef("item_key"), revision_no__gt=OuterRef("revision_no"),
                                           status_code=CONFIRMED)
    return PerformanceItem.objects.filter(status_code=CONFIRMED).filter(~Exists(newer)).select_related(
        "employee", "employment", "member_plan", "special_event")


def require_review_fields(policy, row):
    states = policy.read_fields(RESOURCE, "view", row)
    if any(states.get(key) != "PLAIN" for key in REVIEW_FIELDS):
        raise PolicyDenied("field")


def adjustment_rows():
    return PayrollAdjustment.objects.filter(manual_result__isnull=False, source_system_code=SOURCE).select_related(
        "manual_result__employee", "manual_result__employment", "employment", "created_by", "confirmed_by")


def project_adjustment(policy, row, *, for_payroll=False):
    """调整台账和工资采用的原单按同一套原属部门、字段授权展示。"""
    result = row.manual_result
    values = {"id": row.pk, "result_id": result.pk, "business_month": result.period_month,
              "result_version": result.revision_no, "result_kind": result.get_category_code_display(),
              "employee_name": result.employee.full_name, "original_amount": True, "amount": True,
              "reason": row.reason, "period_month": row.period_month if row.confirmed_at else None,
              "submitted_by": row.created_by.get_username(),
              "approved_by": row.confirmed_by.get_username() if row.confirmed_by else None,
              "confirmed_at": row.confirmed_at, "status_code": row.status_code, "original_payroll_id": row.original_payroll_record_id}
    if for_payroll:
        # 工资单已有自己的员工姓名和状态授权，回查依据只补充已采用调整的字段。
        del values["employee_name"], values["status_code"]
    # 登记时冻结了原绩效与增减金额；只有明文获准的字段才需要解密。
    @cache
    def amounts():
        return _open(row)
    return policy.project(RESOURCE, "view", row, values, plain_loaders={
        "original_amount": lambda _: amounts()["original_amount"], "amount": lambda _: amounts()["amount"]})


def payroll_sources(policy, payroll, lines):
    """只回查这笔工资实际采用的手工调整，原工资中的行号用于逐项对账。"""
    adopted = {line.adjustment_id for line in lines if line.adjustment_id}
    if not adopted:
        return []
    try:
        scope = policy.scope(RESOURCE, "view")
    except PolicyDenied:
        return []
    rows = scope.filter(adjustment_rows()).filter(
        pk__in=adopted, employment_id=payroll.employment_id, period_month=payroll.batch.period_month,
        status_code=CONFIRMED, confirmed_at__isnull=False,
    )
    sources = {row.pk: project_adjustment(policy, row, for_payroll=True) for row in rows}
    return [{"line_no": line.line_no, **sources[line.adjustment_id]} for line in lines if line.adjustment_id in sources]


def result_department(result):
    return month_department(Assignment, result.employment, result.period_month)


def candidate_departments(results, month):
    """与单笔登记采用相同的历史期间规则，批量解析整月的任职归属。"""
    jobs = {item.employment_id: item.employment for item in results}
    last = month.replace(day=monthrange(month.year, month.month)[1])
    assignments = Assignment.objects.filter(employment_id__in=jobs.keys(), status_code=CONFIRMED,
        valid_from__lte=last).filter(Q(valid_to__gt=month) | Q(valid_to__isnull=True))
    spans = defaultdict(list)
    for job_id, start, end, dept in assignments.order_by("employment_id", "valid_from").values_list(
            "employment_id", "valid_from", "valid_to", "department_id"):
        spans[job_id].append((start, end, dept))
    return {key: covered_department(job, month, last, spans[key]) for key, job in jobs.items()}


def result_candidate(policy, result, department_id):
    check_target(policy, RESOURCE, department_id, dict.fromkeys(INPUTS))
    row = PayrollAdjustment(manual_result=result, employment_id=result.employment_id, manual_department_id=department_id)
    require_review_fields(policy, row)
    return row


@transaction.atomic
def register_adjustment(*, policy, result_id, amount, reason, request_key):
    actor = policy.current_user()
    source = PerformanceItem.objects.filter(pk=result_id, status_code=CONFIRMED).select_related("employment").first()
    if source is None:
        raise PolicyDenied()
    # 与任职、绩效换版和工资应发确认共用同一员工行锁。
    Employee.objects.select_for_update().get(pk=source.employee_id)
    department = result_department(source)
    row = result_candidate(policy, source, department)
    delta = _amount(amount, signed=True)
    if Decimal(delta) == 0:
        raise ValidationError("增减金额须为非零金额。")
    reason = _text(reason, "调整原因", 2000)
    key = _digest([SOURCE, actor.pk, request_key])
    previous = adjustment_rows().filter(adjustment_key=key).first()
    if previous is not None:
        require_review_fields(policy, previous)
        if previous.manual_result_id != source.pk or previous.reason != reason or _open(previous)["amount"] != delta:
            raise ValidationError("这次提交已用于另一笔调整，请核对原单。")
        return previous
    if not current_results().filter(pk=source.pk).exists():
        raise ValidationError("绩效结果已有确认新版，请重新选择。")
    original = get_performance_item_amounts(source).net_amount
    if original is None:
        raise ValidationError("原绩效没有已核定金额。")
    row.adjustment_key = key
    row.source_system_code, row.source_record_key = SOURCE, key
    row.source_version_key, row.source_line_key = "1", "ROOT"
    row.period_month = source.period_month
    row.adjustment_category_code = PayrollAdjustment.Category.BUSINESS
    row.reason = reason
    row.revision_no = 1
    row.created_by_id = row.updated_by_id = actor.pk
    _seal(row, {"amount": delta, "original_amount": _amount(original, signed=True)})
    try:
        with transaction.atomic():
            row.save(force_insert=True)
    except IntegrityError:
        # 同一账号同时把一个提交键用于不同员工，两个员工锁彼此独立。
        if adjustment_rows().filter(adjustment_key=key).exists():
            raise ValidationError("这次提交已用于另一笔调整，请核对原单。") from None
        raise
    return row


def payment_month(job_id, business_month):
    """已冻结应发的正常工资月跳过；补差批次自身不会把该月标成已结。"""
    payrolls = effective_payroll_records("gross", PayrollRecord.objects.filter(
        employment_id=job_id, batch__period_month__gte=business_month).exclude(batch__batch_kind_code=PayrollBatch.Kind.SUPPLEMENT))
    closed = set(payrolls.values_list("batch__period_month", flat=True))
    month = business_month
    while month in closed:
        if month == date.max.replace(day=1):
            raise ValidationError("已超出可安排的发放月份。")
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return month, payrolls.filter(batch__period_month=business_month)


def approve_locked(row, actor_id):
    """调用方已持员工锁。所有确认入口均按本人账号、独立动作和原部门复核。"""
    actor = User.objects.filter(pk=actor_id, is_active=True).first()
    if actor is None:
        raise PolicyDenied()
    policy = for_user(actor)
    policy.require_object(RESOURCE, "confirm", row)
    require_review_fields(policy, row)
    if actor_id == row.created_by_id:
        raise ValidationError("登记人不能确认本人的调整，请交另一名审批人。")
    if row.status_code == CONFIRMED:
        return row
    if row.status_code != RecordStatus.DRAFT or not current_results().filter(pk=row.manual_result_id).exists():
        raise ValidationError("请核对草稿及原绩效的最新确认版本。")
    month, originals = payment_month(row.employment_id, row.manual_result.period_month)
    row.period_month = month
    if month != row.manual_result.period_month:
        ids = list(originals.values_list("pk", flat=True))
        matches = set(PayrollLine.objects.filter(payroll_record_id__in=ids,
            performance_item__item_key=row.manual_result.item_key).values_list("payroll_record_id", flat=True))
        chosen = matches or set(ids)
        if len(chosen) == 1:
            row.original_payroll_record_id = chosen.pop()
            row.adjustment_category_code = PayrollAdjustment.Category.CORRECTION
    return _confirm(row, actor_id, "period_month", "original_payroll_record", "adjustment_category_code")


def require_originals_in_trial(batch, lines):
    """同月调额随原绩效一起采用。跨月补差只计差额，防止重发原绩效。"""
    adjustments = [links["adjustment_id"] for _, _, links, *_ in lines if links.get("adjustment_id")]
    if not adjustments:
        return
    expected_keys = set(PayrollAdjustment.objects.filter(pk__in=adjustments,
        manual_result__period_month=batch.period_month).values_list("manual_result__item_key", flat=True))
    if not expected_keys:
        return
    adopted = [links["performance_item_id"] for _, _, links, *_ in lines if links.get("performance_item_id")]
    actual_keys = set(PerformanceItem.objects.filter(pk__in=adopted).values_list("item_key", flat=True))
    if expected_keys - actual_keys:
        raise ValidationError("本月有已批准的绩效增减，请在工资试算中同时选用对应的原绩效或其有效新版本。")


def due_adjustments(job, batch):
    """同任用、发放月的确认调整仅进入一次有效工资；原批次更正继续沿用原调整。"""
    used = effective_payroll_records("gross", PayrollRecord.objects.filter(employment=job)
                                     .exclude(batch__batch_code=batch.batch_code))
    return set(PayrollAdjustment.objects.filter(employment=job, period_month=batch.period_month,
        manual_result__isnull=False, status_code=CONFIRMED).exclude(
        pk__in=PayrollLine.objects.filter(payroll_record_id__in=used, adjustment_id__isnull=False)
        .values("adjustment_id")).values_list("pk", flat=True))
