"""正式 HR 的横向 Excel 模板。每行完整登记一版工资标准或一张实际月社保账单。"""
from calendar import monthrange
from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
import json
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from apps.hr.models import Employee, RecordStatus, WageStandard
from kit import money
from kit.workbook_import import MAX_PHYSICAL_ROWS, _cell_text, _nonblank, _open_workbook, _selected_sheet
from .payroll_inputs import (
    _check_wage_standard_windows, _confirmed_standards, _prepare_wage_standard,
    _save_prepared_social_input, _save_prepared_wage_standard,
)
from .payroll_wage_import import MAX_ROWS, _AMOUNT_TEXT, _clean_text, _date, _optional_replacement, draft_preview_token
from .social_entry import INSURANCES, PAYERS, prepare_social_bill
from .wage_entry import ITEMS

BOOKS = {
    "wage": ("工资标准", ("任用工号", "生效日", "截止日（不含）", *(name for name, _ in ITEMS.values()), "前版版本号", "更正原因")),
    "social": ("社保账单", ("任用工号", "所属月", "缴费基数",
                        *(payer + name for payer in PAYERS.values() for name in INSURANCES.values()), "前版版本号", "更正原因")),
}


def template(kind):
    """固定表头和文本工号；打开空表即可逐人填写。"""
    title, columns = BOOKS[kind]
    book = Workbook()
    sheet = book.active
    sheet.title = title
    sheet.append(columns)
    sheet.freeze_panes = "B2"
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        column = sheet.column_dimensions[get_column_letter(cell.column)]
        column.width = 28 if cell.value == "更正原因" else 20
        column.number_format = "@" if cell.value in {"任用工号", "所属月"} else "General"
    output = BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


def bill_month(value):
    """月份按账单所属月，内部使用月初日期。"""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", value):
        raise ValidationError("所属月请填写 YYYY-MM。")
    return _date(value + "-01", "所属月")


def month_last(start):
    return start.replace(day=monthrange(start.year, start.month)[1])


def _amount(value, numeric, label):
    if not _AMOUNT_TEXT.fullmatch(value):
        raise ValidationError(f"{label}须填写非负金额，最多两位小数。")
    if numeric and len(value.replace(".", "").lstrip("0")) > 15:
        raise ValidationError(f"{label}超过 Excel 数值精度，请按文本填写。")
    return value


def _read(kind, encoded):
    title, columns = BOOKS[kind]
    with _open_workbook(encoded) as (book, raw):
        sheet = _selected_sheet(book, title, 1)
        if sheet.sheet_state != "visible":
            raise ValidationError("请使用可见的模板工作表。")
        source = enumerate(sheet.iter_rows(), 1)
        _, header = next(source, (1, ()))
        labels = tuple(_cell_text(c, 1, i).strip() for i, c in enumerate(header, 1))
        if labels[:len(columns)] != columns or any(labels[len(columns):]):
            raise ValidationError("第 1 行表头须与所选模板一致。")
        rows = []
        for line, cells in source:
            if line > MAX_PHYSICAL_ROWS + 1:
                raise ValidationError("工作表物理行数超过上限，请拆分。")
            if not any(_nonblank(c) for c in cells):
                continue
            if len(rows) >= MAX_ROWS:
                raise ValidationError(f"每批最多 {MAX_ROWS} 行。")
            row = {"line": line, "messages": [], "status": "ERROR"}
            rows.append(row)
            try:
                if any(_nonblank(c) for c in cells[len(columns):]):
                    raise ValidationError("存在模板以外的列。")
                pairs = [(c, _cell_text(c, line, i).strip()) for i, c in enumerate(cells[:len(columns)], 1)]
                fields = {col: value for col, (_, value) in zip(columns, pairs)}
                if not isinstance(cells[0].value, str):
                    raise ValidationError("任用工号须为文本，以保留前导零。")
                row["employee_no"] = _clean_text(fields["任用工号"], "任用工号", 128)
                start = (bill_month(fields.get("所属月")) if kind == "social" else _date(fields.get("生效日", ""), "生效日"))
                prior, reason = _optional_replacement(fields.get("前版版本号", ""), fields.get("更正原因", ""), label="前版版本号")
                amounts = {}
                first_amount = 2 if kind == "social" else 3
                for col, (cell, value) in zip(columns[first_amount:-2], pairs[first_amount:]):
                    if value:
                        amounts[col] = _amount(value, not isinstance(cell.value, str), col)
                if kind == "social" and any(p+n not in amounts for p in PAYERS.values() for n in INSURANCES.values()):
                    raise ValidationError("请逐项填写账单的六笔实际缴费。账单确认为零时填 0。")
                if kind == "wage" and not amounts:
                    raise ValidationError("至少填写一项工资或补贴。")
                row["facts"] = (start, _date(fields.get("截止日（不含）", ""), "截止日", optional=True), prior, reason, amounts)
            except ValidationError as exc:
                row["messages"] = exc.messages
        if not rows:
            raise ValidationError("工作表没有数据行。")
        return rows, sha256(raw).hexdigest()


def _wage_review(entry):
    """核对整份工资标准；未填项目不计入，明确零金额也保留。"""
    items = [{"name": item["item_name_snapshot"], "policy": item["attendance_policy_code"],
              "amount": money.fmt(item["amount"])} for item in entry.items.values()]
    end = entry.values["valid_to"]
    return {"kind": "wage", "valid_from": entry.values["valid_from"].isoformat(),
            "valid_to": end.isoformat() if end else None, "items": items,
            "total": money.fmt(money.sum_money(item["amount"] for item in entry.items.values()))}


def _social_review(entry):
    """以提交时采用的六笔账单事实按险种对照个人与单位金额。"""
    base = entry.totals.contribution_base
    return {"kind": "social", "period_month": entry.values["period_month"].strftime("%Y-%m"),
            "contribution_base": money.fmt(base) if base is not None else None,
            "items": [{"name": name, "personal": money.fmt(entry.items[code, "PERSONAL"].amount),
                       "employer": money.fmt(entry.items[code, "EMPLOYER"].amount)}
                      for code, name in INSURANCES.items()]}


def _check_wage_rows(groups):
    """复用原草稿时保留原版本。仅验证新行是否与已确认或本文件内其他草稿冲突。"""
    for employee_id, entries in groups.items():
        fresh = [(row, entry) for row, entry in entries if entry.existing is None]
        if not fresh:
            continue
        windows = _confirmed_standards(employee_id)
        reused = {entry.existing.pk for _, entry in entries if entry.existing and entry.existing.status_code == RecordStatus.DRAFT}
        replaced = {entry.values["corrects_draft_id"] for _, entry in fresh}
        replaced.update(WageStandard.objects.filter(corrects_draft_id__in=reused).values_list("corrects_draft_id", flat=True))
        eligible = reused - replaced
        windows.extend(entry.existing for _, entry in entries if entry.existing and entry.existing.pk in eligible)
        # 先应用替换。分段调整同一前版时先验证较晚的切点，避免提前截断前版。
        def order(pair):
            values = pair[1].values
            start = values["valid_from"].toordinal()
            return values["supersedes_id"] is None, -start if values["supersedes_id"] else start
        for row, entry in sorted(fresh, key=order):
            candidate = WageStandard(id=-row["line"], **entry.values)
            candidate.employment = entry.employment
            try:
                _check_wage_standard_windows(candidate, windows)
                windows.append(candidate)
            except ValidationError as exc:
                row.update(status="ERROR", messages=exc.messages)


def process(kind, *, source_record_key, workbook_data, access, preview_token=None, commit=False, actor_id=None):
    """预检只读。提交在外层权限事务内，锁定员工后重读归属；任何错误阻止整批写入。"""
    rows = []
    report = {"ok": False, "committed": False, "rows": rows, "preview_token": None, "file_error": None}
    try:
        source = _clean_text(source_record_key, "来源单号", 128)
        rows, digest = _read(kind, workbook_data)
        token = sha256(json.dumps([kind, source, digest], ensure_ascii=True).encode()).hexdigest()
    except ValidationError as exc:
        report["file_error"] = " ".join(exc.messages)
        return report
    numbers = {r["employee_no"] for r in rows if "facts" in r}
    jobs = access.roster(numbers)
    if commit:
        employee_ids = {row.employment.employee_id for row in jobs.values()}
        locked_ids = set(Employee.objects.select_for_update().filter(pk__in=employee_ids)
                         .order_by("pk").values_list("pk", flat=True))
        jobs = {number: assigned for number, assigned in access.roster(numbers).items()
                if assigned.employment.employee_id in locked_ids}
    # 同一工资任用/起始日，或同一稳定员工/月，在一张表里只能登记一次。
    def identity(row):
        assigned = jobs.get(row.get("employee_no"))
        if assigned and "facts" in row:
            owner = assigned.employment.employee_id if kind == "social" else assigned.employment_id
            return owner, row["facts"][0]
    repeats = Counter(identity(row) for row in rows)
    prepared = []
    wage_groups = defaultdict(list)
    for row in rows:
        if "facts" not in row:
            continue
        try:
            assigned = jobs.get(row["employee_no"])
            if assigned is None:
                raise ValidationError("工号不存在或超出办理范围。")
            start, end, version, reason, amounts = row["facts"]
            prior = access.require(assigned, start, version)
            owner, _ = identity(row)
            if repeats[(owner, start)] > 1:
                raise ValidationError("同一人员、同一期间在本表中重复。")
            job = assigned.employment
            scope = dict(employee_id=job.employee_id, source_system_code="HR_WORKBOOK",
                         source_record_key=source, source_version_key="1", source_line_key=f"{owner}-{start.isoformat()}",
                         supersedes_id=prior, change_reason=reason)
            if kind == "wage":
                items = [{"item_code": code, "item_name_snapshot": name, "attendance_policy_code": policy,
                          "amount": amounts[name], "display_order": index}
                         for index, (code, (name, policy)) in enumerate(ITEMS.items(), 1) if name in amounts]
                entry = _prepare_wage_standard(**scope, employment_id=job.pk, valid_from=start, valid_to=end, items=items)
                wage_groups[job.employee_id].append((row, entry))
            else:
                values = {payer: {ins: amounts[label+name] for ins, name in INSURANCES.items()}
                          for payer, label in PAYERS.items()}
                entry = prepare_social_bill(**scope, period_month=start, source_reference=source,
                    contribution_base=amounts.get("缴费基数"), amounts=values)
                row.update(personal_amount=money.fmt(entry.totals.personal_amount),
                           employer_amount=money.fmt(entry.totals.employer_amount))
            row["status"] = "REUSE" if entry.existing else "READY"
            prepared.append((row, entry))
        except ValidationError as exc:
            row["messages"] = exc.messages
    _check_wage_rows(wage_groups)
    for row, entry in prepared:
        if row["status"] != "ERROR":
            row["review"] = _wage_review(entry) if kind == "wage" else _social_review(entry)
            _, _, previous_version, _, _ = row["facts"]
            if previous_version is not None:
                row["review"].update(previous_version=previous_version, reason=entry.values["change_reason"])
    for row in rows:
        row.pop("facts", None)
    report["rows"] = rows
    if any(row["status"] == "ERROR" for row in rows):
        return report
    if kind == "wage":
        token = draft_preview_token(token, {entry.values["corrects_draft_id"] for _, entry in prepared
                                           if entry.values["corrects_draft_id"]})
    if commit and preview_token != token:
        report["file_error"] = "文件、来源或所选前版已变化，请重新预检。"
        return report
    if commit:
        save = _save_prepared_wage_standard if kind == "wage" else _save_prepared_social_input
        with transaction.atomic():
            for row, entry in prepared:
                saved = save(entry, actor_id=actor_id)
                # 记录实际落库或沿用的版本，原单入口还要重新检查当时的读取权限。
                row["origin"] = {"assignment_id": jobs[row["employee_no"]].pk, "id": saved.pk,
                                 "version": saved.version_no if kind == "wage" else saved.revision_no}
    report.update(ok=True, committed=commit, preview_token=token)
    return report
