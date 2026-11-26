"""保留工号，撤销未发生后续业务的首次入职。"""
from django.db import transaction

from apps.core.services.guards import current_superuser
from apps.infra.models import AuditLog
from apps.infra.services.authorization_audit import record_change
from ..models import Assignment, Employee, EmployeePrivate, Employment, RecordStatus, RosterImportSource


class UsedHire(Exception):
    """目标的后续业务或任用历史阻止撤销。"""


def has_references(record, initial):
    """反向外键包含隐藏关系。仅跳过指定的原始建档行，草稿和历史同样计入。"""
    for relation in record._meta.get_fields(include_hidden=True):
        if not (relation.auto_created and not relation.concrete and (relation.one_to_many or relation.one_to_one)):
            continue
        rows = relation.related_model._base_manager.filter(**{relation.field.attname: record.pk})
        key = (relation.related_model, relation.field.name)
        if key in initial:
            original = initial[key]
            if original is None:  # 原始受限资料或 Excel 来源，均为一对一关系
                continue
            rows = rows.exclude(pk=original)
        if rows.exists():
            return True
    return False


@transaction.atomic
def withdraw_unused(row, actor, reason):
    """员工锁与所有办理入口串行。当前任用、首次任职及历史审计必须共同符合条件。"""
    actor = current_superuser(actor)
    employee = Employee.objects.select_for_update().get(pk=row.employment.employee_id)
    job = Employment.objects.select_for_update().get(pk=row.employment_id)
    row = Assignment.objects.select_for_update().get(pk=row.pk)
    if (employee.record_state_code != Employee.State.ACTIVE or employee.account_id or employee.latest_employment_id != job.pk
            or job.episode_no != 1 or job.status_code != RecordStatus.CONFIRMED or job.left_on or job.regularized_on
            or row.status_code != RecordStatus.CONFIRMED or row.change_type_code != Assignment.ChangeType.HIRE
            or row.valid_from != job.hired_on or row.valid_to):
        raise UsedHire()
    if (has_references(employee, {(Employment, "employee"): job.pk, (EmployeePrivate, "employee"): None})
            or has_references(job, {(Assignment, "employment"): row.pk, (Employee, "latest_employment"): employee.pk,
                                    (RosterImportSource, "employment"): None})
            or has_references(row, {})):
        raise UsedHire()
    # 解除过的账号绑定等仍属后续办理。建档审计指向任用，不与任职行号混用。
    if AuditLog.objects.filter(action="policy.write", target_id=str(row.pk), resource_code__in=[
        "hr.employee.action." + action for action in ("bind_account", "unbind_account", "transfer", "regularize", "leave", "rehire")
    ]).exists():
        raise UsedHire()
    for record in (job, row):
        record.status_code = RecordStatus.VOID
        record.void_reason = reason
        record.updated_by = actor
        record.save(update_fields=["status_code", "void_reason", "updated_by", "updated_at"])
    # 保留原证件密文。撤销身份退出证件查重，修正后可按新工号办理首次入职。
    private = EmployeePrivate.objects.select_for_update().filter(employee=employee, identity_lookup_digest__isnull=False).first()
    if private:
        private.identity_lookup_digest = f"withdrawn-{employee.pk}"
        private.updated_by = actor
        private.save(update_fields=["identity_lookup_digest", "updated_by", "updated_at"])
    employee.record_state_code = Employee.State.WITHDRAWN
    employee.archive_reason = reason
    employee.updated_by = actor
    employee.save(update_fields=["record_state_code", "archive_reason", "updated_by", "updated_at"])
    record_change(actor=actor, resource="hr.employee.action.withdraw_hire", action="policy.write", target=row)
