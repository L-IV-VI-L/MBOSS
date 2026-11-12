"""按经办人确认的表头映射读取原始 CSV，保留物理文件行号。"""

import csv
from io import StringIO

from django.core.exceptions import ValidationError


def _source_reader(content, max_bytes):
    if not isinstance(content, str) or not content.strip():
        raise ValidationError("请选择有表头的 UTF-8 CSV 文件。")
    try:
        byte_count = len(content.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise ValidationError("文件含无效的 UTF-8 字符。") from error
    if byte_count > max_bytes:
        raise ValidationError(f"CSV 文件须在 {max_bytes // 1024} KiB 以内。")
    if any(ord(character) < 32 and character not in "\r\n\t" for character in content):
        raise ValidationError("CSV 含无效的控制字符。")

    reader = csv.reader(StringIO(content.removeprefix("\ufeff"), newline=""), strict=True)
    try:
        header = next(reader, ())
    except csv.Error as error:
        raise ValidationError("第 1 行 CSV 表头格式无效。") from error
    if not any(label.strip() for label in header) or any("\n" in label or "\r" in label for label in header):
        raise ValidationError("请在文件第 1 行填写单行列名。")
    return reader, header


def inspect_source_columns(content, *, max_bytes):
    """返回原表头及其位置，允许经办人区分同名列。"""
    _, header = _source_reader(content, max_bytes)
    return [{"index": index, "label": label.strip()} for index, label in enumerate(header, 1)]


def _mapping_values(header, columns, mapping, required, fixed):
    if not isinstance(mapping, dict) or mapping.keys() - set(columns):
        raise ValidationError("列映射含未知的目标字段。")
    if required - mapping.keys():
        raise ValidationError("请完成所有必填字段的列映射。")
    values = []
    for field in columns:
        if field not in mapping:
            values.append("")
            continue
        entry = mapping[field]
        if isinstance(entry, dict) and entry.keys() == {"column"}:
            index = entry["column"]
            if type(index) is int and 1 <= index <= len(header) and header[index - 1].strip():
                values.append(index - 1)
                continue
        if field in fixed and isinstance(entry, dict) and entry.keys() == {"value"}:
            value = entry["value"]
            if isinstance(value, str) and value.strip() and not any(ord(character) < 32 for character in value):
                try:
                    value.encode("utf-8")
                except UnicodeEncodeError as error:
                    raise ValidationError(f"字段 {field} 的统一值含无效字符。") from error
                values.append(value)
                continue
        raise ValidationError(f"字段 {field} 的原始列或统一值无效。")
    return values


def read_mapped_csv(content, *, columns, mapping, required, fixed, max_bytes, max_rows):
    """按目标字段顺序投影原始记录。宽度错误的行交给业务预检标注。"""
    reader, header = _source_reader(content, max_bytes)
    values = _mapping_values(header, columns, mapping, required, fixed)
    rows = []
    while True:
        line = reader.line_num + 1
        try:
            cells = next(reader, None)
        except csv.Error as error:
            raise ValidationError(f"第 {line} 行 CSV 格式无效。") from error
        if cells is None:
            break
        if not any(cell.strip() for cell in cells):
            continue
        if len(rows) >= max_rows:
            raise ValidationError(f"每批最多导入 {max_rows} 条，请拆分文件。")
        projected = None
        if len(cells) == len(header):
            projected = [cells[value] if isinstance(value, int) else value for value in values]
        rows.append((line, projected))
    if not rows:
        raise ValidationError("文件中没有可导入的记录。")
    return rows
