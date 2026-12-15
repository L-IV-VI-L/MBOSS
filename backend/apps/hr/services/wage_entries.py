"""登记工资级奖扣，用稳定的原单行识别重送，保留原计薪部门。"""

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef

from apps.core.models import User
from apps.hr.models import Employee, RecordStatus
from apps.hr.payroll_models import PayrollAdjustment, PayrollBatch, PayrollRecord
from apps.hr.services.payroll import FeedbackSource, _amount, record_payroll_adjustment
from apps.hr.services.payroll_processing import payroll_assignments
from apps.hr.services.payroll_versions import effective_payroll_records
from apps.hr.wage_entry_declaration import CREATE, RESOURCE, REVIEW, SOURCE
from apps.rbac.api.business import check_target, related
from apps.rbac.services.policy import PolicyDenied, for_user
from kit import money


def rows():
    return PayrollAdjustment.objects.filter(source_system_code=SOURCE, manual_department__isnull=False,
        adjustment_category_code__in=("REWARD", "PENALTY", "OTHER_PENALTY")).select_related("employment__employee")


def current_confirmed():
    newer = rows().filter(adjustment_key=OuterRef("adjustment_key"), status_code=RecordStatus.CONFIRMED,
                          revision_no__gt=OuterRef("revision_no"))
    return rows().filter(~Exists(newer), status_code=RecordStatus.CONFIRMED)


def reviewable(policy, row):
    states = policy.read_fields(RESOURCE, "view", row)
    return all(states.get(field) == "PLAIN" for field in REVIEW)


def confirmed_gross(job_id, month):
    paid = PayrollRecord.objects.filter(employment_id=job_id, batch__period_month=month).exclude(
        batch__batch_kind_code=PayrollBatch.Kind.SUPPLEMENT)
    return effective_payroll_records("gross", paid)


def require_open(job_id, month):
    """已确认应发通过原工资补差，不能将尚未采用的普通奖扣另塞入冻结月份。"""
    if confirmed_gross(job_id, month).exists():
        raise ValidationError("本月工资已确认应发，请从原工资办理补差。")


def register(policy, assignment_id, month, data):
    """在工作台控制事务内先锁员工，再按计薪日期复查任职和授权。"""
    history = payroll_assignments(month)
    assignment = related(policy, "hr.employee", history, pk=assignment_id)
    Employee.objects.select_for_update().get(pk=assignment.employment.employee_id)
    assignment = related(policy, "hr.employee", history, pk=assignment_id)
    check_target(policy, RESOURCE, assignment.department_id, dict.fromkeys(CREATE))
    amount = signed_amount(data)
    job_id = assignment.employment_id
    key = data["source_record_key"]
    if not isinstance(key, str) or not 0 < len(key.strip()) <= 128:
        raise ValidationError("请填写原单行号，最多 128 个字符。")
    source = FeedbackSource(SOURCE, key.strip(), "1", str(job_id))
    # 工资确认后仍接受对同一原单的安全重送，内容由原服务逐项核对。
    existing = rows().filter(employment_id=job_id, source_record_key=source.record, revision_no=1).first()
    if existing and existing.status_code == RecordStatus.VOID:
        raise ValidationError("原单已撤销，请从原单的最新版本更正后重新登记。")
    if not existing:
        require_open(job_id, month)
    return record_payroll_adjustment(employment_id=job_id, period_month=month, category_code=data["entry_kind"],
        amount=amount, reason=data["reason"], source=source,
        actor_id=policy.current_user().pk, wage_department_id=assignment.department_id)


def signed_amount(data):
    amount = money.d(_amount(data["entry_amount"]))
    if data["entry_kind"] not in ("REWARD", "PENALTY", "OTHER_PENALTY") or amount <= 0:
        raise ValidationError("请选择奖励或扣罚，金额填写大于零的数。")
    return amount if data["entry_kind"] == "REWARD" else -amount


def revise(policy, row, data):
    """版本链冻结员工、月份、部门和原单行号，同一前版的重送由登记服务防重。"""
    Employee.objects.select_for_update().get(pk=row.employment.employee_id)
    if not reviewable(policy, row):
        raise PolicyDenied("field")
    if not rows().filter(supersedes=row).exists():
        require_open(row.employment_id, row.period_month)
    source = FeedbackSource(SOURCE, row.source_record_key, str(row.revision_no+1), row.source_line_key)
    return record_payroll_adjustment(employment_id=row.employment_id, period_month=row.period_month,
        category_code=data["entry_kind"], amount=signed_amount(data), reason=data["reason"], source=source,
        supersedes_id=row.pk, actor_id=policy.current_user().pk, wage_department_id=row.manual_department_id)


def require_confirmation(row, actor_id):
    """各确认入口均复核原部门的确认权和已登记字段的明文权。调用方已持员工锁。"""
    actor = User.objects.filter(pk=actor_id, is_active=True).first()
    if actor is None:
        raise PolicyDenied()
    policy = for_user(actor)
    policy.require_object(RESOURCE, "confirm", row)
    policy.require_object(RESOURCE, "view", row)
    if not reviewable(policy, row):
        raise PolicyDenied("field")
    if row.status_code != RecordStatus.CONFIRMED:
        require_open(row.employment_id, row.period_month)


def require_adoption(policy, ids, employment_id, month):
    """已知编号与页面选择共用原单查看授权，既有其他类别由工资服务核对。"""
    if not ids:
        return
    selected = list(PayrollAdjustment.objects.filter(pk__in=ids, employment_id=employment_id, period_month=month))
    if len(selected) != len(ids):
        raise PolicyDenied()
    for row in selected:
        if row.source_system_code == SOURCE:
            policy.require_object(RESOURCE, "view", row)
            if not reviewable(policy, row):
                raise PolicyDenied()
