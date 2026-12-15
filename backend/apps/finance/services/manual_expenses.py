"""按凭据主体、凭据号与行号保留手录费用的原单和更正版本。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.org.models import Department
from apps.pm.models import ExpenseInput, Project
from apps.pm.services.finance_inputs import confirm_expense_input, record_expense_input
from apps.pm.services.expense_allocation import confirm_expense_allocation, record_expense_allocation
from apps.pm.services.close_review import month_versions
from apps.pm.services.operations import _decimal, _required_text
from apps.pm.workbench_params import day
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money
from ..manual_expense_models import ManualExpense
from . import rent_rooms


MANAGEMENT = {"EQUIPMENT", "TRAVEL", "ENTERTAINMENT", "RENT_UTILITIES_RENOVATION", "BENEFITS", "OFFICE",
              "LIVE_PROPS_PURCHASE", "MANAGEMENT_OTHER"}


def cost_component(subject):
    """财务、税金和营业外等科目在经营报表按原分类列示。"""
    if subject in MANAGEMENT:
        return "MANAGEMENT_COST"
    if subject in ("DOUYIN_ADS", "SALES_OTHER"):
        return "SALES_COST"
    return None


def rows():
    """更正草稿确认前，旧确认版仍然有效；替代草稿和已换版的确认单可追溯。"""
    newer = ManualExpense.objects.filter(entity_name=OuterRef("entity_name"), voucher_no=OuterRef("voucher_no"),
        voucher_line=OuterRef("voucher_line"), revision_no__gt=OuterRef("revision_no"))
    return ManualExpense.objects.annotate(newer=Exists(newer), newer_confirmed=Exists(newer.filter(confirmed_at__isnull=False)))


def state(row):
    if row.voided_at:
        return "VOID"
    if row.newer_confirmed or (row.newer and not row.confirmed_at):
        return "SUPERSEDED"
    return "CONFIRMED" if row.confirmed_at else "DRAFT"


def origin(data):
    return {"entity_name":_required_text(data["entity_name"], "entity_name", 128),
            "voucher_no":_required_text(data["voucher_no"], "voucher_no", 128),
            "voucher_line":positive_id(data["voucher_line"])}


def values(policy, data, prior=None):
    """费用始终按原单录入。项目归属采用该费用月最后有效的项目版本。"""
    month = day(data["period_month"])
    if month.day != 1 or month.year < 1000 or (month.year, month.month) == (9999, 12):
        raise ValidationError("请选择有效的费用所属月。")
    subject, bearer = data["expense_subject"], data["bearer_code"]
    if subject not in ManualExpense.Subject.values or bearer not in ManualExpense.Bearer.values:
        raise ValidationError("请选择有效费用科目及归属。")
    detail = data.get("project_detail", prior.project_detail if prior else "") or ""
    if detail and detail not in ExpenseInput.Category.values:
        raise ValidationError("请选择有效的项目费用明细。")
    reference = data["source_reference"]
    if not str(reference or "").strip() and (bearer == "COMPANY" or subject in {"OTHER","MANAGEMENT_OTHER","SALES_OTHER"} or detail == "OTHER"):
        raise ValidationError("公司直接支出及其他费用须填写支出原因或备注。")
    amount = _decimal(data["amount"], "amount", 18, 2)
    if amount is None or not amount.is_finite():
        raise ValidationError("请填写原单金额。")
    project, department = data.get("project_id"), data.get("department_id")
    if (project is not None) != (bearer == "PROJECT") or (department is not None) != (bearer == "DEPARTMENT"):
        raise ValidationError("项目承担须选择项目，部门承担须选择部门。")
    department_name = project_name = ""
    rooms = []
    if bearer == 'ROOMS':
        if subject!='RENT_UTILITIES_RENOVATION' or ('project_detail' in data and detail not in ('','RENT')):
            raise ValidationError('房号分摊须选择房租水电及装修科目，并登记本笔租金。')
        detail = 'RENT'
        entries = data.get('rent_rooms',rent_rooms.inputs(prior.rent_rooms) if prior else [])
        rooms = rent_rooms.prepare(policy,month,amount,entries)
    elif data.get('rent_rooms'):
        raise ValidationError('房号明细仅用于按房号分摊的租金。')
    if project is not None:
        project_row = related(policy, "pm.project", Project.objects.all(), pk=positive_id(project))
        project = project_row.pk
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
    return {"period_month":month, "expense_subject":subject, "project_detail":detail, "amount":money.round_money(amount), "rent_rooms":rooms,
            "bearer_code":bearer, "project_id":project, "department_id":department, "project_name":project_name,
            "department_name":department_name, "source_reference":_required_text(reference,"source_reference",255)}


def register(source, facts, actor, prior=None, reason=""):
    """调用方持有办理事务锁；同一凭据行只能有一个首版及每版唯一的后继。"""
    if source["voucher_line"] > 2147483647:
        raise ValidationError("凭据行号超出范围。")
    if prior is None and ManualExpense.objects.filter(**source).exists():
        raise ValidationError("请核对凭据主体、凭据号和行号，已登记的凭据行可从原单更正。")
    if prior and prior.reimbursement_payment_id and "reimbursement_payment_id" not in facts:
        from .manual_payment_matches import matches
        if not matches(ManualExpense(**source, **facts), prior.reimbursement_payment):
            raise ValidationError("更正内容与已关联的实付不符，请先核对或解除报销实付关联。")
        facts = {**facts, "reimbursement_payment_id":prior.reimbursement_payment_id,
                 "matched_allocation_id":prior.matched_allocation_id}
    return ManualExpense.objects.create(**source, **facts, revision_no=prior.revision_no + 1 if prior else 1,
        supersedes=prior, correction_reason=_required_text(reason,"correction_reason",255) if prior else "",
        created_by=actor)


def can_void(row):
    """实付只能先解除关联，已经转入项目费用或分摊的版本不可直接撤销。"""
    return not (row.newer or row.confirmed_at or row.voided_at or row.reimbursement_payment_id
                or row.matched_allocation_id or row.project_expense_id or row.rent_allocation_id)


def void_draft(row, reason):
    """调用方在同一事务锁定凭据，并用财务事件保留撤销原因和账号。"""
    _required_text(reason, "correction_reason", 255)
    if not can_void(row):
        raise ValidationError("请核对草稿版本、实付及项目归属。")
    row.voided_at = timezone.now()
    row.save(update_fields=["voided_at"])


@transaction.atomic
def confirm(row, actor):
    """已归项目的管理、销售类原单进入其月结；更正沿用同一项目费用链。"""
    if row.voided_at:
        raise ValidationError("已撤销的费用草稿不能确认。")
    root = ManualExpense.objects.get(entity_name=row.entity_name, voucher_no=row.voucher_no,
                                     voucher_line=row.voucher_line, revision_no=1)
    key = f"FIN-MANUAL-{root.pk}"
    previous = ExpenseInput.objects.filter(expense_key=key).order_by("-revision_no").first()
    # 项目「其他费用」保留到月结由经办人选择用途。税金、营业外等科目按财务原类别归集。
    project_cost = row.bearer_code == "PROJECT" and (cost_component(row.expense_subject) or row.expense_subject == "OTHER")
    if row.reimbursement_payment_id:
        from .manual_payment_matches import attached_elsewhere, matches
        if not matches(row, row.reimbursement_payment) or attached_elsewhere(row, row.reimbursement_payment):
            raise ValidationError("对应实付的归属或采用情况已变化，请先核对原单。")
        if row.reimbursement_payment.assignment == "SHARED":
            from .payments import project_share_amount
            if (row.matched_allocation is None or row.matched_allocation.expense_input_id != row.reimbursement_payment.expense_input_id
                    or project_share_amount(row.matched_allocation,row.project_id) != row.amount):
                raise ValidationError("请重新核对原单采用的项目分摊版本。")
        # 实付已经生成项目成本。此前单独入账的手录来源沿原链追加待归属版本。
        project_cost = False
    room_rent = row.bearer_code == 'ROOMS'
    # 先前计入项目的原单改归公司时追加待归属版本，项目不再引用旧额。
    if project_cost or room_rent or previous:
        detail = row.project_detail or (row.expense_subject if row.expense_subject in ExpenseInput.Category.values else "OTHER")
        fact = record_expense_input(expense_key=key, period_month=row.period_month, expense_category_code=detail,
            amount=row.amount, assignment_code="SHARED" if room_rent else "DIRECT" if project_cost else "UNASSIGNED",
            project_id=row.project_id if project_cost else None, department_id=row.department_id,
            allocation_basis=f'按当月 {len(row.rent_rooms)} 个房号均摊' if room_rent else None,
            allocation_rule_version='FIN-ROOMS-1' if room_rent else None,
            source_system_code="FIN_MANUAL_EXPENSE", source_record_key=key, source_line_key=str(row.voucher_line),
            source_version_key=str(row.revision_no), source_reference=f"{row.voucher_no} · {row.source_reference}"[:255],
            supersedes_id=previous.pk if previous else None, correction_reason=row.correction_reason if previous else None,
            actor_id=actor.pk)
        row.project_expense = confirm_expense_input(fact.pk, actor_id=actor.pk)
        if room_rent:
            # 与同一笔财务原单、费用及确认状态一起提交，换月或换房保留原分摊版本。
            row.save(update_fields=['project_expense'])
            previous_share = ManualExpense.objects.filter(entity_name=row.entity_name,voucher_no=row.voucher_no,
                voucher_line=row.voucher_line,revision_no__lt=row.revision_no,rent_allocation__isnull=False).order_by('-revision_no')
            prior_share = previous_share.values_list('rent_allocation_id',flat=True).first()
            allocation = record_expense_allocation(expense_input_id=fact.pk,request_key=f'FIN-RENT-{row.pk}',
                basis=fact.allocation_basis,shares=rent_rooms.project_shares(row.rent_rooms),supersedes_id=prior_share,
                correction_reason=row.correction_reason if prior_share else None,actor_id=actor.pk)
            row.rent_allocation = confirm_expense_allocation(allocation.pk,actor_id=actor.pk)
    row.confirmed_at, row.confirmed_by = timezone.now(), actor
    row.save(update_fields=["confirmed_at","confirmed_by","project_expense","rent_allocation"])
