"""识别分组月报、逐日考勤汇总和简式出勤表，保留 HR 核对所需的原表事实。"""
from collections import Counter
from dataclasses import dataclass
from datetime import date
import re

from django.core.exceptions import ValidationError

from kit.workbook_import import MAX_COLUMNS, MAX_PHYSICAL_ROWS, _cell_text, _open_workbook
from .attendance_sheet_pictures import salary_pictures


METRIC_GROUPS = {"出勤统计", "异常统计", "请假统计", "加班统计"}
DAILY_GROUPS = ("打卡时间", "每日考勤结果")
PERSON_FIELDS = {"姓名", "工号", "部门", "员工状态", "考勤组", "职务", "入职日期", "离职日期"}
REVIEW_FIELDS = {"确认状态", "折算薪资", "剩余休假天数"}
MAX_PREVIEW_PEOPLE = 200
FLAT_METRICS = {
    "应出勤天数", "应出勤时长(小时)", "工作日出勤天数", "实际出勤天数", "休息日出勤天数",
    "休息或未排班天数", "实际出勤时长(小时)", "上班缺卡次数", "下班缺卡次数", "旷工天数",
}
EMPTY_MARKS = {"", "-", "--", "—", "/"}
DATE_HEADER = re.compile(r"(\d{4}-\d{2}-\d{2})(?:\s+星期[一二三四五六日天]|T00:00:00)?")
MONTH_VALUE = re.compile(r"(\d{4})-(\d{2})(?:-01)?")


@dataclass
class Layout:
    """列号对应原工作表；重复的日期按一级表头分别归入打卡或结果。"""
    header_row: int
    person: dict
    metrics: dict
    daily: dict
    format_name: str
    period_col: int | None = None


def _text(cells, column, line):
    if column is None or column >= len(cells):
        return ""
    cell = cells[column]
    value = _cell_text(cell, line, column + 1).strip()
    if len(value) > 512:
        raise ValidationError(f"第 {line} 行第 {column + 1} 列内容过长，请核对。")
    return value


def _label(value):
    return str(value or "").strip().replace("（", "(").replace("）", ")")


def _add(mapping, key, value, line):
    if key in mapping:
        raise ValidationError(f"第 {line} 行有重复表头或日期，请核对。")
    mapping[key] = value


def _date_header(value, line):
    match = DATE_HEADER.fullmatch(value)
    if match:
        try:
            return date.fromisoformat(match[1]).isoformat()
        except ValueError:
            pass
    raise ValidationError(f"第 {line} 行的每日明细含无效日期。")


def _layout(sheet):
    # 月报可能把使用区域声明成 A1，即使真实数据有上百列。按物理表头识别。
    sheet.reset_dimensions()
    rows = iter(sheet.iter_rows(max_row=12))
    for line, cells in enumerate(rows, 1):
        top = [_label(c.value) for c in cells]
        wide = {"打卡时间", "每日考勤结果", "出勤统计"}.issubset(top)
        if wide:
            second = next(rows, ())
            labels = [_label(c.value) for c in second]
            line += 1
        else:
            labels = top
            if not {"姓名", "工号", "应出勤天数"}.issubset(labels):
                continue
        if max(len(top), len(labels)) > MAX_COLUMNS:
            raise ValidationError(f"出勤表头最多支持 {MAX_COLUMNS} 列。")
        person, metrics = {}, {}
        daily = {group: {} for group in DAILY_GROUPS}
        group, period_col = "", None
        for i, label in enumerate(labels):
            if wide and i < len(top) and top[i]:
                group = top[i]
            if wide and i < len(top) and top[i] == "姓名" and not label:
                label = "姓名"
            if not wide and label == "状态":
                label = "员工状态"
            if wide and group in DAILY_GROUPS and label:
                key = _date_header(_text(second, i, line), line)
                _add(daily[group], key, i, line)
            elif not wide and re.match(r"^\d{4}[-/]", label):
                # 人工汇总将标记、上下班时间和异常写在同一格；照录整格。
                key = _date_header(_text(cells, i, line), line)
                _add(daily["每日考勤结果"], key, i, line)
            elif label in PERSON_FIELDS:
                _add(person, label, i, line)
            elif not wide and label in REVIEW_FIELDS:
                _add(metrics, label, (i, "原表核对信息"), line)
            elif (wide and group in METRIC_GROUPS and label) or (not wide and label in FLAT_METRICS):
                _add(metrics, label, (i, group if wide else "出勤统计"), line)
            elif not wide and label in {"月份", "所属月份", "归属月"}:
                if period_col is not None:
                    raise ValidationError("简式出勤表只能有一列所属月份。")
                period_col = i
        if not {"姓名", "工号"}.issubset(person) or "应出勤天数" not in metrics:
            raise ValidationError("月报缺少姓名、工号或应出勤天数列。")
        punches, results = daily.values()
        if wide and (not punches or punches.keys() != results.keys()):
            raise ValidationError("打卡时间与每日考勤结果的日期必须一一对应。")
        if len({day[:7] for day in results}) > 1:
            raise ValidationError("每日明细跨月，请按月拆分工作表。")
        if not wide and (not results and period_col is None or not {"工作日出勤天数", "实际出勤天数"}.intersection(metrics)):
            raise ValidationError("请提供月份列或逐日日期列，并填写应出勤及实际出勤天数。")
        format_name = "分组月度汇总" if wide else "逐日考勤汇总" if results else "简式出勤"
        return Layout(line, person, metrics, daily, format_name, period_col)
    return None


def _number(cells, column, line):
    value = _text(cells, column, line)
    if value in EMPTY_MARKS:
        return ""
    # Excel 中有些工号以数值加 00000 掩码保存，核对时保留其显示的前导零。
    cell = cells[column]
    if type(cell.value) is int and cell.value >= 0 and re.fullmatch(r"0{1,32}", cell.number_format or ""):
        return value.zfill(len(cell.number_format))
    return value


def _period(value, line):
    match = MONTH_VALUE.fullmatch(value)
    if match and 1 <= int(match[2]) <= 12 and int(match[1]) > 0:
        return value[:7]
    raise ValidationError(f"第 {line} 行所属月份无效，请填写 YYYY-MM 或该月一日。")


def _report(sheet, layout, content):
    """按员工行投影原表，图片只关联到本张表实际的折算薪资单元格。"""
    rows, day_keys = [], sorted(layout.daily["每日考勤结果"])
    period = day_keys[0][:7] if day_keys else None
    note_images, images = {}, {}
    if "折算薪资" in layout.metrics:
        note_images, images = salary_pictures(content, sheet._worksheet_path, layout.metrics["折算薪资"][0])
    groups = [group for group in DAILY_GROUPS if layout.daily[group]]
    used_columns = max([*layout.person.values(), *(col for col, _ in layout.metrics.values()),
                        *(col for group in groups for col in layout.daily[group].values()), layout.period_col or 0]) + 1
    for line, cells in enumerate(sheet.iter_rows(min_row=layout.header_row + 1, max_col=used_columns), layout.header_row + 1):
        if line > layout.header_row + MAX_PHYSICAL_ROWS:
            raise ValidationError("出勤表的物理行数超出限制，请拆分工作表。")
        if not any(c.value is not None and str(c.value).strip() for c in cells):
            continue
        identity = {label: _text(cells, col, line) for label, col in layout.person.items()}
        number = _number(cells, layout.person["工号"], line)
        if not number and identity["姓名"] in {"合计", "小计", "总计"}:
            continue
        if len(rows) >= MAX_PREVIEW_PEOPLE:
            raise ValidationError(f"每张表最多预览 {MAX_PREVIEW_PEOPLE} 条员工记录，请拆分。")
        if layout.period_col is not None:
            row_month = _period(_text(cells, layout.period_col, line), line)
            if period and row_month != period:
                raise ValidationError(f"第 {line} 行月份与本表归属月不一致，请核对月份及日期列。")
            period = row_month
        rows.append({
            "line": line, "name": identity["姓名"], "number": number, "department": identity.get("部门", ""),
            "employment_status": identity.get("员工状态", ""), "group": identity.get("考勤组", ""),
            "position": identity.get("职务", ""), "note_images": note_images.get(line, []),
            "hired_on": identity.get("入职日期", ""), "left_on": identity.get("离职日期", ""),
            "metrics": {label: _text(cells, col, line) for label, (col, _) in layout.metrics.items()},
            "days": [[_text(cells, layout.daily[group][day], line) for group in groups] for day in day_keys],
        })
    if not rows:
        raise ValidationError("工作表没有员工记录。")
    counts = Counter(row["number"] for row in rows if row["number"])
    for row in rows:
        row["identity_issue"] = ("缺少工号" if not row["number"] else "工号重复" if counts[row["number"]] > 1
                                 else "缺少姓名" if row["name"] in EMPTY_MARKS else "")
    return {"sheet": sheet.title, "format_name": layout.format_name, "period": period, "dates": day_keys,
            "day_fields": groups, "rows": rows, "images": images,
            "metric_groups": {label: group for label, (_, group) in layout.metrics.items()}}


def preview_workbook(data, sheet_name=None):
    """自动选择唯一可识别的可见工作表；有多张时先让 HR 选择，再解析员工行。"""
    with _open_workbook(data) as (book, content):
        candidates = [(s, layout) for s in book.worksheets if s.sheet_state == "visible"
                      and (sheet_name is None or s.title == sheet_name) and (layout := _layout(s)) is not None]
        if not candidates:
            raise ValidationError("未找到分组月度汇总、逐日考勤汇总或简式出勤表，请检查表头。")
        if len(candidates) > 1:
            return {"sheets": [s.title for s, _ in candidates]}
        return _report(*candidates[0], content)
