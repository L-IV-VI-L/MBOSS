"""按中文花名册表头读取首次入职资料，按可见的组织和人员目录解析关联。"""

import re
from collections import defaultdict
from datetime import datetime, time
from hashlib import sha256
from io import BytesIO

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from apps.hr.models import Assignment, Position
from apps.hr.services.employment import AssignmentDetails, active_assignments_on
from apps.hr.services.roster_numbers import plan_numbers
from apps.org.models import Department
from kit.workbook_import import MAX_COLUMNS, MAX_PHYSICAL_ROWS, _cell_text, _nonblank


MAX_ROWS = 200
# 保留来源命名空间，普通台账标识不能以 @ 开头，避免与旧模板的来源行混用。
UPLOAD_SOURCE = "@ROSTER-EMPLOYEE-NO-V1"
UPLOAD_HEADERS = ("姓名", "手机号码", "工号", "人员类型", "部门", "职务", "直属上级", "入职日期")
EMPLOYMENT_LABELS = {
    "正式员工": Assignment.EmploymentType.REGULAR, "试用期": Assignment.EmploymentType.PROBATION,
    "实习生": Assignment.EmploymentType.INTERN, "兼职": Assignment.EmploymentType.PART_TIME,
}
_TYPES = {
    **EMPLOYMENT_LABELS, **{label: key for key, label in Assignment.EmploymentType.choices},
    "全职": "REGULAR", "试用期员工": "PROBATION", "兼职员工": "PART_TIME",
}


def build_upload_template():
    """空表不放示例人员，避免经办人把样例带入花名册。"""
    book = Workbook()
    sheet = book.active
    sheet.title = "员工花名册"
    sheet.append(UPLOAD_HEADERS)
    sheet.freeze_panes = "A2"
    sheet.row_dimensions[1].height = 25
    notes = ("员工姓名", "选填，11 位中国大陆手机号", "有工号请按文本填写，保留前导零。留空时按 jg + 姓名拼音首字母 + 入职日期生成，如 jgzs20261215。",
             "请选择人员类型", "已启用的部门名称", "所在部门已启用的岗位名称",
             "选填，同表或在职上级的姓名，重名请填工号", "Excel 日期或 YYYY-MM-DD")
    for header, note in zip(sheet[1], notes, strict=True):
        header.font = Font(bold=True, color="FFFFFF")
        header.fill = PatternFill("solid", fgColor="1759B2")
        header.comment = Comment(note, "MBOSS")
        column = sheet.column_dimensions[header.column_letter]
        column.width = 22
        column.number_format = "yyyy-mm-dd" if header.value == "入职日期" else "@"
    types = DataValidation(type="list", formula1='"' + ",".join(EMPLOYMENT_LABELS) + '"', showErrorMessage=True)
    types.error = "请选择正式员工、试用期、实习生或兼职。"
    types.add(f"D2:D{MAX_ROWS + 1}")
    sheet.add_data_validation(types)
    output = BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


def find_upload_sheet(book):
    """只按整组列名识别。容许标题、空行、调序和旧导出中的「序列」列。"""
    matches = []
    for sheet in book.worksheets:
        if sheet.sheet_state != "visible":
            continue
        sheet.reset_dimensions()
        for line, row in enumerate(sheet.iter_rows(max_row=10), 1):
            titles = [re.sub(r"\s+", "", cell.value) if isinstance(cell.value, str) else "" for cell in row]
            if len(set(titles).intersection(UPLOAD_HEADERS)) < 5:
                continue
            missing = [key for key in UPLOAD_HEADERS if key not in titles]
            if missing:
                raise ValidationError("花名册缺少表头，请补充" + "、".join(missing) + "。")
            indexes = {title: index for index, title in enumerate(titles) if title}
            if (any(index >= MAX_COLUMNS or not titles[index] for index, cell in enumerate(row) if _nonblank(cell))
                    or len(indexes) != sum(bool(title) for title in titles)
                    or indexes.keys() - set(UPLOAD_HEADERS) - {"序列"}):
                raise ValidationError("花名册有重复或多余的表头，请使用八列模板。")
            matches.append((sheet, line, indexes))
            break
    if len(matches) > 1:
        raise ValidationError("有多张工作表符合花名册格式，请每次只上传一张人员表。")
    return matches[0] if matches else None


def _identifier(cell, value, label):
    # Excel 的 0000 是显示格式，表内数值 12 应还原为 0012。已损失精度的长数字不能猜。
    if not value or isinstance(cell.value, str):
        return value
    if type(cell.value) not in (int, float) or not re.fullmatch(r"[0-9]{1,15}(?:\.0+)?", value):
        raise ValidationError(f"{label}请改为文本格式，并核对原始号码。")
    digits = value.partition(".")[0]
    if re.fullmatch(r"0{1,128}", cell.number_format or ""):
        return digits.zfill(len(cell.number_format))
    return digits


def _hired_on(value):
    for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%Y年%m月%d日", "%Y年%m月%d"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            pass
    raise ValidationError("入职日期请使用有效的 Excel 日期或 YYYY-MM-DD。")


def _parse_person(cells, indexes, result):
    known = set(indexes.values())

    def read(title):
        index = indexes[title]
        if index >= len(cells):
            return ""
        cell = cells[index]
        value = _cell_text(cell, result["line"], index + 1).strip()
        if title in ("工号", "直属上级", "手机号码"):
            value = _identifier(cell, value, title)
        # 有些通讯录把纯日期存成零点的 Excel 日期时间，非零时刻仍要求人工核对。
        if title == "入职日期" and isinstance(cell.value, datetime) and cell.value.time() == time.min:
            value = cell.value.date().isoformat()
        return value

    # 其他列有错也要保留可读的身份线索，避免部分导入抢占手填号或错认同名上级。
    values = {}
    identity_errors = []
    for title, field in (("姓名", "full_name"), ("工号", "input_employee_no"), ("入职日期", "hired_on")):
        try:
            values[title] = read(title)
            result[field] = _hired_on(values[title]) if title == "入职日期" else values[title]
        except ValidationError as error:
            identity_errors.extend(error.messages)
    if number := result["input_employee_no"]:
        result["source_line_key"] = sha256(number.casefold().encode()).hexdigest()
    if identity_errors:
        raise ValidationError(identity_errors)
    if any(index not in known and _nonblank(cell) for index, cell in enumerate(cells)):
        raise ValidationError("该行在表头之外还有内容，请核对列位置。")
    values.update({title: read(title) for title in indexes if title not in values})
    name, phone, number, kind, dept, position, manager, _ = [values[k] for k in UPLOAD_HEADERS]
    result.update(auto_number=not number, department_name=dept, position_name=position,
                  manager_label=manager)
    for key in ("姓名", "工号", "部门", "职务", "直属上级"):
        value = values[key]
        limit = 128 if key in ("工号", "直属上级") else 64
        if not value and key not in ("直属上级", "工号"):
            raise ValidationError(f"请填写{key}。")
        if len(value) > limit or any(ord(c) < 32 for c in value):
            raise ValidationError(f"{key}须为不超过 {limit} 字的单行文本。")
    code = _TYPES.get(kind, kind.upper())
    if code not in Assignment.EmploymentType.values:
        raise ValidationError("人员类型请选择正式员工、试用期、实习生或兼职。")
    result.update(employment_type_code=code)
    facts = {"full_name": name, "employee_no": number, "employment_type_code": code,
             "hired_on": result["hired_on"], "position_name": position}
    if phone:
        mobile = re.sub(r"[\s-]", "", phone).removeprefix("+86")
        if not mobile:
            raise ValidationError("请核对手机号码。")
        facts["profile"] = {"mobile": mobile}
    return facts


def read_upload_rows(sheet, header_line, indexes):
    parsed = []
    manager_column = get_column_letter(indexes["直属上级"] + 1)
    for line, cells in enumerate(sheet.iter_rows(min_row=header_line + 1), header_line + 1):
        if line > header_line + MAX_PHYSICAL_ROWS:
            raise ValidationError(f"表头后最多检查 {MAX_PHYSICAL_ROWS} 个物理行，请拆分工作表。")
        if not any(_nonblank(cell) for cell in cells):
            continue
        if len(parsed) >= MAX_ROWS:
            raise ValidationError(f"每批最多导入 {MAX_ROWS} 条，请拆分工作表。")
        result = {"line": line, "source_line_key": None, "messages": [], "input_employee_no": "",
                  "manager_cell": f"{manager_column}{line}"}
        try:
            facts = _parse_person(cells, indexes, result)
        except ValidationError as error:
            result.update(status="ERROR", messages=error.messages)
            facts = None
        parsed.append((result, facts))
    if not parsed:
        raise ValidationError("花名册工作表没有可导入的记录。")
    return parsed


def _manager_index(parsed, access):
    """工号和姓名都可引用后面的行，以工号去重同一名已入职的同表上级。"""
    labels = {row["manager_label"] for row, facts in parsed if facts and row["manager_label"]}
    candidates = defaultdict(dict)
    lines = defaultdict(list)
    if not labels:
        return candidates, lines
    current = access.visible_managers() if access else active_assignments_on(timezone.localdate())
    current = current.filter(Q(employment__employee_no__in=labels) | Q(employment__employee__full_name__in=labels))
    for number, name, pk in current.values_list("employment__employee_no", "employment__employee__full_name",
                                                "employment__employee_id"):
        candidates[number][number.casefold()] = (number, pk)
        candidates[name][number.casefold()] = (number, pk)
    for row, facts in parsed:
        # 仅索引本表「姓名」「工号」两列，不限制多少名下属填写同一个直属上级。
        for label in {row["input_employee_no"], row.get("full_name")} & labels:
            lines[label].append(row["line"])
            if facts and facts["employee_no"] and row.get("status") != "ERROR":
                number = facts["employee_no"]
                # 同一工号大小写不同仍优先沿用在职档案，预排工号不作为本次输入的查找条件。
                if not candidates[label].get(number.casefold()):
                    candidates[label][number.casefold()] = (number, None)
            else:
                # 错误行不参与绑定，但仍可能是下属实际要选的上级。只按确切工号合并，
                # 没有工号时按行保留歧义，不能因为另一位同名人员通过了就自动改绑。
                key = row["input_employee_no"].casefold() or row["line"]
                candidates[label].setdefault(key, None)
    return candidates, lines


def _manager_hint(lines):
    """只给出经办人本次上传的行号，不披露其他花名册人员的姓名或工号。"""
    if not lines:
        return ""
    return "请核对同表第 " + "、".join(map(str, lines[:5])) + (" 等行。" if len(lines) > 5 else " 行。")


def resolve_upload(parsed, access, *, lock, skip_manager_lines):
    """按部门和部门内岗位的精确名称批量匹配，返回预检时确定的任职及目标快照。"""
    if access:
        access.require_upload_catalog()
    departments = access.departments if access else Department.objects.all()
    positions = access.positions if access else Position.objects.all()
    if lock:
        departments = departments.select_for_update()
        positions = positions.select_for_update()
    dept_names = {row["department_name"] for row, facts in parsed if facts}
    job_names = {row["position_name"] for row, facts in parsed if facts}
    by_name = defaultdict(list)
    by_dept = defaultdict(list)
    depts = list(departments.filter(is_active=True, name__in=dept_names).order_by("pk"))
    for dept in depts:
        by_name[dept.name].append(dept)
    for job in positions.filter(is_active=True, department_id__in=[d.pk for d in depts], name__in=job_names).order_by("pk"):
        by_dept[job.department_id, job.name].append(job)
    identified = []
    for row, facts in parsed:
        if not facts:
            continue
        try:
            matches = by_name[row["department_name"]]
            if len(matches) != 1:
                raise ValidationError("部门重名，请核对组织部门，确保名称唯一。" if matches else "未匹配到已启用的部门，请核对部门名称和权限。")
            dept = matches[0]
            jobs = by_dept[dept.pk, row["position_name"]]
            if len(jobs) != 1:
                raise ValidationError("该部门有同名岗位，请先核对岗位目录。" if jobs else "该部门下未找到对应的启用岗位，请核对职务。")
            identified.append((row, facts, dept, jobs[0]))
        except ValidationError as error:
            row.update(status="ERROR", messages=error.messages)

    plan_numbers(identified, UPLOAD_SOURCE, parsed=parsed)
    managers, manager_lines = _manager_index(parsed, access)
    targets, snapshot = {}, []
    skippable = set()
    for row, facts, dept, job in identified:
        if row.get("status") == "ERROR":
            continue
        try:
            manager_id = None
            if label := row["manager_label"]:
                choices = managers[label]
                cell = row["manager_cell"]
                hint = _manager_hint(manager_lines[label])
                if not choices:
                    skippable.add(row["line"])
                    row["can_skip_manager"] = True
                    if row["line"] not in skip_manager_lines:
                        raise ValidationError(
                            f"{cell} 找不到直属上级。部门和岗位已匹配。请填同表或当前账号可见的在职员工姓名或工号。"
                        )
                    row["manager_skipped"] = True
                elif len(choices) > 1 and None in choices.values():
                    raise ValidationError(f"{cell} 直属上级重名，含未通过预检的同名行。请改填对应上级的工号。{hint}")
                elif len(choices) > 1:
                    raise ValidationError(f"{cell} 直属上级重名，匹配到多个工号。请改填对应上级的工号。{hint}")
                elif None in choices.values():
                    raise ValidationError(f"{cell} 同表直属上级未通过预检。{hint}")
                else:
                    manager_no, manager_id = next(iter(choices.values()))
                    if manager_no == facts["employee_no"]:
                        raise ValidationError(f"{cell} 直属上级不能是员工本人。")
                    facts["manager_no"] = manager_no
                    if manager_id is None:
                        row["manager_hint"] = hint
            facts.update(department_id=dept.pk, position_id=job.pk)
            targets[row["line"]] = AssignmentDetails(
                department_id=dept.pk, position_id=job.pk, employment_type_code=facts["employment_type_code"],
                job_title=job.name, manager_employee_id=manager_id,
            )
            snapshot.append((row["line"], dept.pk, job.pk, job.default_grade_level, facts["employee_no"],
                             facts.get("manager_no"), row.get("manager_skipped", False)))
        except ValidationError as error:
            row.update(status="ERROR", messages=error.messages)
    if skip_manager_lines - skippable:
        raise ValidationError("只能对本次未匹配到直属上级的行选择暂不绑定，请重新预检。")
    return targets, snapshot


def managers_first(pending):
    """只放行能完整绑定上级的行。按依赖排序写入，报告保留 Excel 原顺序。"""
    remaining = {item[1]["employee_no"]: item for item in pending}
    ordered, accepted = [], set()
    while remaining:
        ready = [number for number, (_, facts, *_) in remaining.items() if facts.get("manager_no") not in remaining]
        if not ready:
            for row, *_ in remaining.values():
                row.update(status="ERROR", messages=[f'{row["manager_cell"]} 直属上级关系含循环。{row["manager_hint"]}'])
            break
        for number in ready:
            item = remaining.pop(number)
            row, facts, target, _ = item
            # 上级从待处理队列中移除也可能是校验失败。仅已在职或本轮已通过才允许下属继续。
            if "manager_no" in facts and target.manager_employee_id is None and facts["manager_no"] not in accepted:
                row.update(status="ERROR", messages=[
                    f'{row["manager_cell"]} 直属上级未通过预检或不在可见的在职花名册中。{row["manager_hint"]}'
                ])
                continue
            accepted.add(number)
            ordered.append(item)
    return ordered
