"""只读检查并投影明确选择的 XLSX 工作表，不自动解释业务字段。"""

import base64
from binascii import Error as Base64Error
from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import re
from xml.etree.ElementTree import fromstring
from zipfile import BadZipFile, LargeZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZipCompressionError

from django.core.exceptions import ValidationError
from openpyxl import load_workbook
from openpyxl.styles.numbers import is_datetime
from openpyxl.utils.exceptions import InvalidFileException

from kit.csv_mapping import _mapping_values


MAX_WORKBOOK_BYTES = 512 * 1024
WORKBOOK_JSON_BYTES = 4 * ((MAX_WORKBOOK_BYTES + 2) // 3) + 16 * 1024
MAX_EXPANDED_BYTES = 8 * 1024 * 1024
MAX_ZIP_ENTRIES = 128
MAX_WORKSHEETS = 32
MAX_HEADER_ROW = 100
MAX_COLUMNS = 256
MAX_PHYSICAL_ROWS = 1000
MAX_HEADER_LABEL = 256
XML_DECLARATION = re.compile(br"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
XLSX_WORKBOOK_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
ARCHIVE_ERRORS = (LargeZipFile, InvalidFileException, OSError, SyntaxError,
                  ValueError, KeyError, IndexError, AttributeError, TypeError, OverflowError, RuntimeError, EOFError)


def _decode_workbook(data):
    if not isinstance(data, str) or not data or len(data) > 4 * ((MAX_WORKBOOK_BYTES + 2) // 3):
        raise ValidationError("请选择不超过 512 KiB 的 .xlsx 工作簿。")
    try:
        content = base64.b64decode(data, validate=True)
    except (Base64Error, ValueError) as error:
        raise ValidationError("工作簿文件内容无效。") from error
    if not content or len(content) > MAX_WORKBOOK_BYTES:
        raise ValidationError("请选择不超过 512 KiB 的 .xlsx 工作簿。")
    return content


def _inspect_archive(content):
    """在 OpenPyXL 解析前核对展开边界、普通工作簿格式和 XML 声明。"""
    with ZipFile(BytesIO(content)) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise ValidationError(
                f"工作簿包含 {len(entries)} 个内部条目，超过 {MAX_ZIP_ENTRIES} 个的上限。请只保留要导入的工作表，移除图片和附件后另存为 .xlsx。"
            )
        expanded = sum(entry.file_size for entry in entries)
        if expanded > MAX_EXPANDED_BYTES:
            raise ValidationError(
                f"工作簿展开大小为 {expanded:,} 字节，超过 {MAX_EXPANDED_BYTES // 1024**2} MiB。请只复制数据值到新模板，或分批上传。"
            )
        seen = set()
        content_types = None
        for entry in entries:
            name = entry.orig_filename
            # 条目名称来自上传内容，可能含员工资料。只说明检查结果，不回显内部路径。
            if not name or "\x00" in name:
                raise ValidationError("工作簿内部有空名称或无效字符。请从原系统重新导出 .xlsx 文件。")
            # 部分导出工具仅在零字节目录占位中混用分隔符。跨平台用原名识别，
            # 只在校验时统一目录写法，不重打包，不改变数据文件名和预检摘要。
            canonical = name.replace("\\", "/")
            directory = canonical.endswith("/")
            if "\\" in name and not (directory and entry.compress_type == ZIP_STORED
                                     and entry.file_size == entry.compress_size == entry.CRC == 0):
                raise ValidationError("工作簿内部路径使用了反斜杠。请用 Excel 或 WPS 打开，另存为新的 .xlsx 文件后重新上传。")
            if entry.filename.replace("\\", "/") != canonical or (directory and entry.file_size):
                raise ValidationError("工作簿内的目录或文件标识不一致。请重新导出普通 .xlsx 文件。")
            normalized = canonical.casefold()
            parts = normalized.removesuffix("/").split("/")
            if ":" in parts[0] or any(part in {"", ".", ".."} for part in parts):
                raise ValidationError("工作簿内部路径含空目录或相对路径标记。请重新导出，或将数据按列粘贴为值到新模板。")
            if normalized in seen:
                raise ValidationError("工作簿内部存在同名文件或目录，无法确定读取哪一份。请下载新模板，按列粘贴为值后重新上传。")
            if entry.flag_bits & 1:
                raise ValidationError("工作簿内部文件已加密。请由有权限的人员另存为不含打开密码的 .xlsx 副本后上传。")
            if entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                raise ValidationError(
                    f"工作簿使用了不支持的压缩方式（编号 {entry.compress_type}）。请用 Excel 或 WPS 另存为普通 .xlsx 文件后重新上传。"
                )
            seen.add(normalized)
            if normalized.startswith(("xl/externallinks/", "xl/macrosheets/", "xl/activex/")) or "vbaproject" in normalized:
                raise ValidationError("请选择不含外部工作簿链接或宏的普通 .xlsx 文件。")
            if directory:
                continue
            data = archive.read(entry)
            # 去除编码填充字节后再检查，覆盖常见 UTF-8、UTF-16 和 UTF-32 表示。
            if XML_DECLARATION.search(data.replace(b"\x00", b"")):
                raise ValidationError("工作簿含不受支持的 XML DTD 或实体声明。")
            if name == "[Content_Types].xml":
                content_types = {part.attrib.get("ContentType", "") for part in fromstring(data)}
            elif normalized.endswith(".rels"):
                for relationship in fromstring(data):
                    if relationship.get("TargetMode", "").casefold() == "external":
                        raise ValidationError("请选择不含外部链接的 .xlsx 文件。")
        if content_types is None or XLSX_WORKBOOK_TYPE not in content_types or any(
            "macroenabled" in value.casefold() or "vba" in value.casefold() for value in content_types
        ):
            raise ValidationError("请选择普通 .xlsx 工作簿。")


@contextmanager
def _open_workbook(data):
    content = _decode_workbook(data)
    workbook = None
    try:
        _inspect_archive(content)
        # 读取公式类型以供拒绝，关闭外链和宏保留。解析只访问内存中的工作簿内容。
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False, keep_vba=False)
        if not 1 <= len(workbook.worksheets) <= MAX_WORKSHEETS:
            raise ValidationError(f"工作簿须包含 1 至 {MAX_WORKSHEETS} 张普通工作表。")
        yield workbook, content
    except (BadZipFile, ZipCompressionError) as error:
        if content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            message = "文件采用旧版 Office 格式或已加密。请用 Excel 或 WPS 打开，另存为未加密的 .xlsx 副本。"
        elif content.startswith(b"PK"):
            message = "工作簿压缩数据不完整或校验失败。请重新下载原文件，或打开后另存为新的 .xlsx 文件。"
        else:
            message = "没有识别到 .xlsx 文件结构。请用 Excel 或 WPS 另存为 .xlsx，直接修改文件后缀无效。"
        raise ValidationError(message) from error
    except ARCHIVE_ERRORS as error:
        raise ValidationError("工作簿结构或单元格格式无效，请检查 .xlsx 文件。") from error
    finally:
        if workbook is not None:
            workbook.close()


def _selected_sheet(workbook, sheet, header_row):
    if not isinstance(sheet, str) or not sheet or len(sheet) > 31:
        raise ValidationError("请选择工作簿中的有效工作表。")
    if type(header_row) is not int or not 1 <= header_row <= MAX_HEADER_ROW:
        raise ValidationError(f"表头行须为 1 至 {MAX_HEADER_ROW} 的整数。")
    selected = next((row for row in workbook.worksheets if row.title == sheet), None)
    if selected is None:
        raise ValidationError("请选择工作簿中的有效工作表。")
    # 部分导出文件的维度声明与真实单元格不符，按物理行读取并独立设上限。
    selected.reset_dimensions()
    return selected


def _cell_text(cell, row_number, column_number):
    if cell.data_type == "f":
        raise ValidationError(f"第 {row_number} 行第 {column_number} 列含公式，请改为已核对的值。")
    if cell.data_type == "e":
        raise ValidationError(f"第 {row_number} 行第 {column_number} 列含工作表错误值。")
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, str):
        if any(ord(character) < 32 and character not in "\r\n\t" for character in value):
            raise ValidationError(f"第 {row_number} 行第 {column_number} 列含无效字符。")
        return value
    if type(value) is datetime and value.time() == time.min and is_datetime((cell.number_format or "").lower()) == "date":
        # Excel 常用午夜数值保存纯日期，由单元格自己的格式区分实际日期时间。
        return value.date().isoformat()
    if type(value) in (date, datetime, time):
        return value.isoformat()
    if type(value) in (int, float, Decimal):
        number = Decimal(str(value))
        if number.is_finite():
            return format(number, "f")
    raise ValidationError(f"第 {row_number} 行第 {column_number} 列的单元格类型不受支持。")


def _column_labels(worksheet, header_row):
    headers = next(worksheet.iter_rows(min_row=header_row, max_row=header_row), ())
    if any(_nonblank(cell) for cell in headers[MAX_COLUMNS:]):
        raise ValidationError(f"表头最多支持 {MAX_COLUMNS} 列。")
    # 公式或错误单元格不提供可映射的列名。其他列仍保留原位置。
    labels = [_cell_text(cell, header_row, index).strip()[:MAX_HEADER_LABEL] if cell.data_type not in {"f", "e"} else ""
              for index, cell in enumerate(headers[:MAX_COLUMNS], 1)]
    while labels and not labels[-1]:
        labels.pop()
    if not labels:
        raise ValidationError(f"第 {header_row} 行没有可用列名。")
    return labels


def inspect_workbook_sheets(data):
    """读取工作簿中可供明确选择的普通工作表名称。"""
    with _open_workbook(data) as (workbook, _):
        return [{"name": sheet.title} for sheet in workbook.worksheets]


def inspect_workbook_columns(data, sheet, header_row):
    """读取所选表头行的列号和显示名称。"""
    with _open_workbook(data) as (workbook, _):
        worksheet = _selected_sheet(workbook, sheet, header_row)
        return [{"index": index, "label": label} for index, label in enumerate(_column_labels(worksheet, header_row), 1)]


def _nonblank(cell):
    value = cell.value
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _project_rows(worksheet, header_row, labels, values, max_rows):
    mapped_columns = {value for value in values if type(value) is int}
    rows = []
    for row_number, cells in enumerate(worksheet.iter_rows(min_row=header_row + 1, max_col=len(labels)), header_row + 1):
        if row_number > header_row + MAX_PHYSICAL_ROWS:
            raise ValidationError(f"表头后最多检查 {MAX_PHYSICAL_ROWS} 个物理行，请拆分工作表。")
        row_cells = (cells[index] for index in mapped_columns) if mapped_columns else cells
        if not any(_nonblank(cell) for cell in row_cells):
            continue
        if len(rows) >= max_rows:
            raise ValidationError(f"每批最多导入 {max_rows} 条，请拆分文件。")
        by_column = {index: _cell_text(cells[index], row_number, index + 1) for index in sorted(mapped_columns)}
        rows.append((row_number, [by_column[value] if type(value) is int else value for value in values]))
    if not rows:
        raise ValidationError("所选工作表没有可导入的记录。")
    return rows


def read_workbook_rows(workbook, *, columns, mapping, required, fixed, max_rows):
    """按列映射投影业务值，返回物理行号及绑定原文件、工作表和表头的摘要。"""
    if not isinstance(workbook, dict) or workbook.keys() != {"data", "sheet", "header_row"}:
        raise ValidationError("请提供工作簿、所选工作表和表头行。")
    sheet, header_row = workbook["sheet"], workbook["header_row"]
    with _open_workbook(workbook["data"]) as (book, content):
        worksheet = _selected_sheet(book, sheet, header_row)
        labels = _column_labels(worksheet, header_row)
        values = _mapping_values(labels, columns, mapping, required, fixed)
        rows = _project_rows(worksheet, header_row, labels, values, max_rows)
    evidence = json.dumps([sha256(content).hexdigest(), sheet, header_row], ensure_ascii=False, separators=(",", ":"))
    return rows, sha256(evidence.encode("utf-8")).hexdigest()
