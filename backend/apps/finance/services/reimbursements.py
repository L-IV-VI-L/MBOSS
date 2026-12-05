"""费用报销草稿登记和查询。"""

import re
from datetime import date
from unicodedata import normalize

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.finance.models import Reimbursement, ReimbursementCategory, ReimbursementLine, ReimbursementSubcategory
from apps.hr.models import Employee
from apps.hr.services.employment import active_assignments_on
from apps.org.models import Department
from apps.pm.models import Project
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _decimal, _get, _required_text
from kit import money

PAGE_SIZE = 25
MAX_LINES = 100
MAX_COUNT = 2**31 - 1
MAX_ID = 2**63 - 1
REQUIRED_LINE_FIELDS = {"category_code", "subcategory_code", "amount"}
REFERENCE_AMOUNTS = ("month_reimbursement_total", "month_budget", "used_budget")
OPTIONAL_LINE_FIELDS = {"project_id", "description", "invoice_count", "remark", *REFERENCE_AMOUNTS}
DECIMAL_TEXT = re.compile(r"[+-]?[0-9]+(?:\.[0-9]{1,2})?")


def applicant_belongs_on(employee_id, department_id, day):
    """写入事务先取得与调岗、离职相同的员工锁，再核对报销当天的任职。"""
    employee = Employee.objects.select_for_update().only("pk").filter(pk=employee_id).first()
    return employee is not None and active_assignments_on(day).filter(
        employment__employee_id=employee_id, department_id=department_id,
    ).exists()


def _optional_text(value, field):
    if isinstance(value, str) and not value.strip():
        return ""
    return _required_text(value, field, 4000)


def _id(value, field):
    if type(value) is not int or not 1 <= value <= MAX_ID:
        raise ValidationError({field: "请选择有效记录。"})
    return value


def _count(value, field):
    if type(value) is not int or not 0 <= value <= MAX_COUNT:
        raise ValidationError({field: f"请填写 0 至 {MAX_COUNT} 的整数。"})
    return value


def _amount(value, field, *, optional=False):
    if optional and (value is None or isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or not DECIMAL_TEXT.fullmatch(value.strip()):
        raise ValidationError({field: "金额请使用最多两位小数的十进制文本。"})
    amount = _decimal(value.strip(), field, 18, 2)
    if not optional and amount <= money.ZERO:
        raise ValidationError({field: "报销金额必须大于零。"})
    return amount.copy_abs() if amount.is_zero() else amount


def _line(values):
    if not isinstance(values, dict) or not REQUIRED_LINE_FIELDS <= values.keys() or (
        values.keys() - REQUIRED_LINE_FIELDS - OPTIONAL_LINE_FIELDS
    ):
        raise ValidationError({"row": "报销明细缺少必要字段或包含无效字段。"})
    category = values["category_code"]
    subcategory = values["subcategory_code"]
    if category not in ReimbursementCategory.values:
        raise ValidationError({"category_code": "请选择有效的一级科目。"})
    if subcategory not in ReimbursementSubcategory.values:
        raise ValidationError({"subcategory_code": "请选择有效的二级科目。"})

    project_id = values.get("project_id")
    return {
        "project_id": None if project_id is None else _id(project_id, "project_id"),
        "category_code": category,
        "subcategory_code": subcategory,
        "description": _optional_text(values.get("description", ""), "description"),
        "invoice_count": _count(values.get("invoice_count", 0), "invoice_count"),
        "amount": _amount(values["amount"], "amount"),
        **{field: _amount(values.get(field), field, optional=True) for field in REFERENCE_AMOUNTS},
        "remark": _optional_text(values.get("remark", ""), "remark"),
    }


def _lines(values):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_LINES:
        raise ValidationError({"lines": f"请填写 1 至 {MAX_LINES} 条报销明细。"})
    result = []
    for line_no, value in enumerate(values, start=1):
        try:
            result.append({"line_no": line_no, **_line(value)})
        except ValidationError as exc:
            raise ValidationError({f"lines.{line_no}.{field}": errors for field, errors in exc.error_dict.items()}) from exc
    return result


def require_other_remarks(lines):
    """每笔其他费用须自述用途。同一凭证上的其他行不能代填这行的依据。"""
    for line in lines:
        if line["subcategory_code"] == ReimbursementSubcategory.OTHER and not line["remark"].strip():
            raise ValidationError({f"lines.{line['line_no']}.remark": "选择其他费用时，请在该行备注填写实际用途。"})


def _voucher_value(value):
    # 统一全半角、大小写和连续空白后比较，页面继续显示录入值。
    return " ".join(normalize("NFKC", value).casefold().split())


def _money_text(value):
    return None if value is None else money.fmt(value)


def _replay(query, request_key, fingerprint):
    record = query.filter(request_key=request_key).first()
    if record is not None and record.request_fingerprint != fingerprint:
        raise ValidationError({"request_key": "相同请求标识已登记不同内容，请核对原记录。"})
    return record


@transaction.atomic
def record_reimbursement(*, company_name, department_id, applicant_id, reimbursement_date, voucher_no,
                         attachment_count, request_key, lines, over_budget_reason="", actor_id=None, draft=None):
    """同一请求可重送，主单和全部明细一起提交。"""
    if type(reimbursement_date) is not date:
        raise ValidationError({"reimbursement_date": "请填写有效的报销日期。"})
    request_key = _required_text(request_key, "request_key", 64)
    company = _required_text(company_name, "company_name", 128)
    voucher = _required_text(voucher_no, "voucher_no", 128)
    line_values = _lines(lines)
    head = {
        "company_name": company,
        "department_id": _id(department_id, "department_id"),
        "applicant_id": _id(applicant_id, "applicant_id"),
        "voucher_no": voucher,
        "attachment_count": _count(attachment_count, "attachment_count"),
        "over_budget_reason": _optional_text(over_budget_reason, "over_budget_reason"),
    }
    total = _decimal(money.sum_money(row["amount"] for row in line_values), "total_amount", 18, 2)
    fingerprint = _digest({
        **head, "reimbursement_date": reimbursement_date.isoformat(),
        "lines": [{**row, **{name: _money_text(row[name]) for name in ("amount", *REFERENCE_AMOUNTS)}}
                  for row in line_values],
    })
    if draft is None:
        existing = _replay(Reimbursement.objects, request_key, fingerprint)
        if existing is not None:
            return existing
    else:
        draft = Reimbursement.objects.select_for_update().get(pk=draft.pk)
        if draft.status_code not in ("DRAFT", "RETURNED") or dept_or_person_changed(draft, head):
            raise ValidationError("仅可编辑当前部门、申请人的草稿或退回报销单。")

    # 已成功登记的旧请求可原样重送，新增和编辑须符合当前填写规则。
    require_other_remarks(line_values)
    department = _get(Department.objects.only("name"), "department_id", pk=department_id)
    applicant = _get(Employee.objects.select_for_update().only("full_name"), "applicant_id", pk=applicant_id)
    project_ids = {row["project_id"] for row in line_values if row["project_id"] is not None}
    project_names = dict(Project.objects.filter(pk__in=project_ids).values_list("pk", "name"))
    if project_ids != project_names.keys():
        raise ValidationError({"project_id": "部分明细的项目不存在。"})

    voucher_identity = _digest([_voucher_value(company), _voucher_value(voucher)])
    try:
        with transaction.atomic():
            values = dict(**head, reimbursement_date=reimbursement_date, total_amount=total,
                voucher_identity=voucher_identity, updated_by_id=actor_id)
            if draft is None:
                # 部门及报销人不能在原单换人，编辑草稿也保留首次登记的名称。
                record = Reimbursement.objects.create(**values, department_name_snapshot=department.name,
                    applicant_name_snapshot=applicant.full_name, request_key=request_key,
                    request_fingerprint=fingerprint, created_by_id=actor_id)
            else:
                record = draft
                for key, value in values.items():
                    setattr(record, key, value)
                record.save()
                record.lines.all().delete()
    except IntegrityError as exc:
        # 并发重送等待唯一索引决出结果，再读取已提交的主单。
        existing = _replay(Reimbursement.objects, request_key, fingerprint) if draft is None else None
        if existing is not None:
            return existing
        if Reimbursement.objects.filter(voucher_identity=voucher_identity).exists():
            raise ValidationError({"voucher_no": "本公司已登记该凭证号。"}) from exc
        raise
    ReimbursementLine.objects.bulk_create([
        ReimbursementLine(reimbursement=record, project_name_snapshot=project_names.get(row["project_id"]), **row)
        for row in line_values
    ])
    return record


def dept_or_person_changed(row, head):
    return row.department_id != head["department_id"] or row.applicant_id != head["applicant_id"]


def _header(row):
    return {
        "id": row.pk, "voucher_no": row.voucher_no, "company_name": row.company_name,
        "department_id": row.department_id, "department_name": row.department_name_snapshot,
        "applicant_id": row.applicant_id, "applicant_name": row.applicant_name_snapshot,
        "reimbursement_date": row.reimbursement_date.isoformat(), "attachment_count": row.attachment_count,
        "over_budget_reason": row.over_budget_reason, "total_amount": _money_text(row.total_amount),
        "status_code": row.status_code,
    }


def _line_payload(row):
    remaining = None
    if row.month_budget is not None and row.used_budget is not None:
        remaining = money.sub(row.month_budget, row.used_budget)
    return {
        "line_no": row.line_no, "project_id": row.project_id,
        "project_name": row.project_name_snapshot if row.project_id is not None else "部门费用",
        "category_code": row.category_code, "subcategory_code": row.subcategory_code,
        "description": row.description, "invoice_count": row.invoice_count, "amount": _money_text(row.amount),
        **{field: _money_text(getattr(row, field)) for field in REFERENCE_AMOUNTS},
        "remaining_budget": _money_text(remaining), "remark": row.remark,
    }


def get_reimbursement(reimbursement_id):
    """查看主单及按原行号排列的报销明细。"""
    row = Reimbursement.objects.get(pk=_id(reimbursement_id, "reimbursement_id"))
    return {**_header(row), "lines": [_line_payload(line) for line in row.lines.all()]}


def list_reimbursements(page=1):
    """分页查询报销主单。"""
    if type(page) is not int or page < 1:
        raise ValidationError({"page": "页码必须大于零。"})
    rows = Reimbursement.objects.order_by("-reimbursement_date", "-pk")
    count = rows.count()
    start = (page - 1) * PAGE_SIZE
    result = [_header(row) for row in rows[start:start + PAGE_SIZE]] if start < count else []
    return {"results": result, "count": count, "page": page, "page_size": PAGE_SIZE}
