"""为隔离交接生成完整 CSV，并防护文本单元格的公式起始符。"""

import csv
from io import StringIO
from unicodedata import category, normalize


def _sheet_text(value):
    # 按兼容字符判断公式起始符，保留普通文本和工号前导零。引号和分隔符由 CSV 写入器处理。
    first = next((char for char in normalize("NFKC", value) if not char.isspace() and not category(char).startswith("C")), "")
    if first in ("=", "+", "-", "@") or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def render_handoff_csv(fields, rows, *, text_fields):
    """所有行均成功后返回 UTF-8 字节，金额按已验证的数值格式原样交付。"""
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields, quoting=csv.QUOTE_ALL)
    writer.writeheader()
    for row in rows:
        protected = {field: _sheet_text(row[field]) for field in text_fields if row[field] is not None}
        writer.writerow(row | protected)
    return output.getvalue().encode("utf-8-sig")
