"""按凭据主体、凭据号与行号保留手录费用的原单和更正版本。"""
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.org.models import Department
from apps.pm.models import Project
from apps.pm.services.close_review import month_versions
from apps.pm.services.operations import _decimal, _required_text
from apps.pm.workbench_params import day
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money
from ..manual_expense_models import ManualExpense


def rows():
    """更正草稿确认前，旧确认版仍然有效；替代草稿和已换版的确认单可追溯。"""
    newer = ManualExpense.objects.filter(entity_name=OuterRef("entity_name"), voucher_no=OuterRef("voucher_no"),
        voucher_line=OuterRef("voucher_line"), revision_no__gt=OuterRef("revision_no"))
    return ManualExpense.objects.annotate(newer=Exists(newer), newer_confirmed=Exists(newer.filter(confirmed_at__isnull=False)))


def state(row):
    if row.newer_confirmed or (row.newer and not row.confirmed_at):
        return "SUPERSEDED"
    return "CONFIRMED" if row.confirmed_at else "DRAFT"


def origin(data):
    return {"entity_name":_required_text(data["entity_name"], "entity_name", 128),
            "voucher_no":_required_text(data["voucher_no"], "voucher_no", 128),
            "voucher_line":positive_id(data["voucher_line"])}


def values(policy, data):
    """费用始终按原单录入。项目归属采用该费用月最后有效的项目版本。"""
    month = day(data["period_month"])
    if month.day != 1 or month.year < 1000 or (month.year, month.month) == (9999, 12):
        raise ValidationError("请选择有效的费用所属月。")
    subject, bearer = data["expense_subject"], data["bearer_code"]
    if subject not in ManualExpense.Subject.values or bearer not in ManualExpense.Bearer.values:
        raise ValidationError("请选择有效费用科目及归属。")
    amount = _decimal(data["amount"], "amount", 18, 2)
    if amount is None or not amount.is_finite():
        raise ValidationError("请填写原单金额。")
    project, department = data.get("project_id"), data.get("department_id")
    if (project is not None) != (bearer == "PROJECT") or (department is not None) != (bearer == "DEPARTMENT"):
        raise ValidationError("项目承担须选择项目，部门承担须选择部门。")
    department_name = project_name = ""
    if project is not None:
        project_row = related(policy, "pm.project", Project.objects.all(), pk=positive_id(project))
        version = month_versions(month).filter(project=project_row).first()
        if not version:
            raise ValidationError("该月没有有效的项目档案。")
        department = version.department_id
        policy.require_object("pm.project","view",Ownership(department_id=department))
        # 使用原单的授权字段取历史名称，避免借费用登记读取受限项目名称。
        for owner in (project_row, Ownership(department_id=department)):
            if policy.read_fields("pm.project","view",owner)["name"] != "PLAIN":
                raise PolicyDenied("field")
        project_name = version.project_name_snapshot
    if bearer == "DEPARTMENT":
        dept = related(policy, "hr.department", Department.objects.all(), pk=positive_id(department))
        if policy.read_fields("hr.department","view",dept)["name"] != "PLAIN":
            raise PolicyDenied("field")
        department_name = dept.name
    return {"period_month":month, "expense_subject":subject, "amount":money.round_money(amount),
            "bearer_code":bearer, "project_id":project, "department_id":department, "project_name":project_name,
            "department_name":department_name, "source_reference":_required_text(data["source_reference"],"source_reference",255)}


def register(source, facts, actor, prior=None, reason=""):
    """调用方持有办理事务锁；同一凭据行只能有一个首版及每版唯一的后继。"""
    if source["voucher_line"] > 2147483647:
        raise ValidationError("凭据行号超出范围。")
    if prior is None and ManualExpense.objects.filter(**source).exists():
        raise ValidationError("请核对凭据主体、凭据号和行号，已登记的凭据行可从原单更正。")
    return ManualExpense.objects.create(**source, **facts, revision_no=prior.revision_no + 1 if prior else 1,
        supersedes=prior, correction_reason=_required_text(reason,"correction_reason",255) if prior else "",
        created_by=actor)


def confirm(row, actor):
    row.confirmed_at, row.confirmed_by = timezone.now(), actor
    row.save(update_fields=["confirmed_at","confirmed_by"])
