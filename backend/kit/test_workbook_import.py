"""用内存中的合成工作簿验证列投影、原始行号和读取边界。"""

import base64
from datetime import date, datetime
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from django.core.exceptions import ValidationError
from openpyxl import Workbook

from kit.workbook_import import (
    MAX_COLUMNS, MAX_EXPANDED_BYTES, MAX_HEADER_ROW, MAX_PHYSICAL_ROWS, MAX_WORKBOOK_BYTES, MAX_WORKSHEETS, MAX_ZIP_ENTRIES,
    inspect_workbook_columns, inspect_workbook_sheets, read_workbook_rows,
)


def _base64(book):
    stream = BytesIO()
    book.save(stream)
    return base64.b64encode(stream.getvalue()).decode("ascii")


class WorkbookImportTests(TestCase):
    def book(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "经营原表"
        sheet.append(["报表说明"])
        sheet.append([])
        sheet.append(["来源号", None, "金额", "金额", "读取时刻", "日期", "备注"])
        sheet.append(["000012", None, 0, 0.000001, datetime(2026, 11, 3, 0, 0), date(2026, 11, 3), "=3+5"])
        sheet["G5"] = "未映射备注"
        sheet["G6"] = "#N/A"
        sheet["A7"] = "000013"
        sheet["E7"] = datetime(2026, 11, 3, 22, 0)
        sheet["F7"] = date(2026, 11, 3)
        other = workbook.create_sheet("另一工作表")
        other.append(["来源号", None, "金额", "金额", "读取时刻", "日期"])
        other.append(["001", None, 10, 30, datetime(2026, 11, 4, 2, 0), date(2026, 11, 4)])
        return workbook

    def request(self, data, *, sheet="经营原表", header_row=3, mapping=None, max_rows=100):
        columns = ("source", "zero", "amount", "captured_at", "date", "kind")
        if mapping is None:
            mapping = {"source": {"column": 1}, "zero": {"column": 3}, "amount": {"column": 4},
                       "captured_at": {"column": 5}, "date": {"column": 6}, "kind": {"value": "INTERVAL"}}
        return read_workbook_rows({"data": data, "sheet": sheet, "header_row": header_row}, columns=columns,
                                  mapping=mapping, required={"source"}, fixed={"kind"}, max_rows=max_rows)

    def repack(self, data, *, replace=None, add=None):
        stream = BytesIO()
        with ZipFile(BytesIO(base64.b64decode(data))) as source, ZipFile(stream, "w", compression=ZIP_DEFLATED) as result:
            for name in source.namelist():
                result.writestr(name, replace[name] if replace and name in replace else source.read(name))
            for name, value in (add or {}).items():
                result.writestr(name, value)
        return base64.b64encode(stream.getvalue()).decode("ascii")

    def test_selects_sheet_and_header_and_preserves_physical_rows_and_values(self):
        data = _base64(self.book())
        self.assertEqual(inspect_workbook_sheets(data), [{"name": "经营原表"}, {"name": "另一工作表"}])
        labels = inspect_workbook_columns(data, "经营原表", 3)
        self.assertEqual(labels[:4], [{"index": 1, "label": "来源号"}, {"index": 2, "label": ""},
                                      {"index": 3, "label": "金额"}, {"index": 4, "label": "金额"}])
        rows, fingerprint = self.request(data)
        self.assertEqual(rows, [
            (4, ["000012", "0", "0.000001", "2026-11-03T00:00:00", "2026-11-03", "INTERVAL"]),
            (7, ["000013", "", "", "2026-11-03T22:00:00", "2026-11-03", "INTERVAL"]),
        ])
        self.assertRegex(fingerprint, "^[a-f0-9]{64}$")

    def test_fingerprint_binds_original_workbook_sheet_and_header(self):
        workbook = self.book()
        data = _base64(workbook)
        rows, first = self.request(data)
        self.assertEqual(self.request(data), (rows, first))
        _, other_sheet = self.request(data, sheet="另一工作表", header_row=1)
        _, other_header = self.request(data, header_row=1, mapping={"source": {"column": 1}})
        workbook["经营原表"]["G5"] = "与投影无关的修改"
        changed_rows, changed_file = self.request(_base64(workbook))
        self.assertEqual(changed_rows, rows)
        self.assertEqual(len({first, other_sheet, other_header, changed_file}), 4)

    def test_mapped_formula_and_error_report_physical_row_while_unmapped_are_ignored(self):
        data = _base64(self.book())
        self.request(data)
        with self.assertRaisesRegex(ValidationError, "第 4 行第 7 列含公式"):
            self.request(data, mapping={"source": {"column": 7}})
        book = self.book()
        book["经营原表"]["G4"] = "普通备注"
        with self.assertRaisesRegex(ValidationError, "第 6 行第 7 列含工作表错误值"):
            self.request(_base64(book), mapping={"source": {"column": 7}})
        with self.assertRaises(ValidationError):
            self.request(data, mapping={"source": {"column": 2}})
        with self.assertRaises(ValidationError):
            self.request(data, mapping={"source": {"column": 1}, "amount": {"value": "1"}})

    def test_limits_sheet_header_business_rows_and_sparse_physical_rows(self):
        book = self.book()
        data = _base64(book)
        for sheet, header in (("不在工作簿", 3), ("经营原表", True), ("经营原表", MAX_HEADER_ROW + 1), ("经营原表", 2)):
            with self.subTest(sheet=sheet, header=header), self.assertRaises(ValidationError):
                inspect_workbook_columns(data, sheet, header)
        with self.assertRaisesRegex(ValidationError, "每批最多导入 1 条"):
            self.request(data, max_rows=1)
        book["经营原表"].cell(3 + MAX_PHYSICAL_ROWS + 1, 1, "超出物理范围")
        with self.assertRaisesRegex(ValidationError, "物理行"):
            self.request(_base64(book))
        book["经营原表"].cell(3, MAX_COLUMNS + 4, "超出范围的列")
        with self.assertRaisesRegex(ValidationError, "表头最多"):
            inspect_workbook_columns(_base64(book), "经营原表", 3)
        for index in range(MAX_WORKSHEETS):
            book.create_sheet(f"超额{index}")
        with self.assertRaisesRegex(ValidationError, "普通工作表"):
            inspect_workbook_sheets(_base64(book))

    def test_rejects_dtd_and_external_links_before_openpyxl_parses(self):
        data = _base64(self.book())
        for encoding in ("utf-8", "utf-16"):
            declaration = '<!DOCTYPE workbook [<!ENTITY entry "content">]><workbook />'.encode(encoding)
            altered = self.repack(data, replace={"xl/workbook.xml": declaration})
            with self.subTest(encoding=encoding), patch("kit.workbook_import.load_workbook") as loader:
                with self.assertRaisesRegex(ValidationError, "DTD 或实体"):
                    inspect_workbook_sheets(altered)
                loader.assert_not_called()
        book = self.book()
        book["经营原表"]["G5"].hyperlink = "https://example.invalid/"
        with patch("kit.workbook_import.load_workbook") as loader:
            with self.assertRaisesRegex(ValidationError, "外部链接"):
                inspect_workbook_sheets(_base64(book))
            loader.assert_not_called()

    def test_rejects_invalid_archive_and_enforces_preparse_limits(self):
        data = _base64(self.book())
        for invalid in ("abc?", base64.b64encode(b"not a workbook").decode("ascii"),
                        base64.b64encode(b"a" * (MAX_WORKBOOK_BYTES + 1)).decode("ascii")):
            with self.assertRaises(ValidationError):
                inspect_workbook_sheets(invalid)
        files = {f"extra/{index}.txt": b"x" for index in range(MAX_ZIP_ENTRIES + 1)}
        for altered, reason in (
            (self.repack(data, add=files), "内部条目.*128"),
            (self.repack(data, add={"expanded.txt": b"x" * (MAX_EXPANDED_BYTES + 1)}), "展开大小.*8 MiB"),
        ):
            with patch("kit.workbook_import.load_workbook") as loader:
                with self.assertRaisesRegex(ValidationError, reason):
                    inspect_workbook_sheets(altered)
                loader.assert_not_called()
        macro = self.repack(data, add={"xl/vbaProject.bin": b"synthetic"})
        with self.assertRaisesRegex(ValidationError, "宏"):
            inspect_workbook_sheets(macro)

    def test_archive_diagnostics_include_remedy_without_exposing_entry_names(self):
        data = _base64(self.book())
        for files, reason in (
            ({"private/name": b"", "PRIVATE/NAME": b""}, "同名文件或目录.*粘贴为值"),
            ({"private/../data": b""}, "相对路径.*重新导出"),
            ({"private//data": b""}, "空目录.*重新导出"),
        ):
            with self.subTest(reason=reason), patch("kit.workbook_import.load_workbook") as loader:
                with self.assertRaisesRegex(ValidationError, reason) as caught:
                    inspect_workbook_sheets(self.repack(data, add=files))
                self.assertNotIn("private", str(caught.exception).lower())
                loader.assert_not_called()
        # 模拟 ZIP 读取到的元信息，无需在磁盘上保存加密或损坏的工作簿。
        for name, flag, method, reason in (
            ("private\\data", 0, 8, "反斜杠.*另存为"),
            ("private\x00data", 0, 8, "无效字符.*重新导出"),
            ("private", 1, 8, "加密.*密码"),
            ("private", 0, 12, "压缩方式.*编号 12.*另存为"),
        ):
            entry = ZipInfo(name)
            entry.flag_bits, entry.compress_type = flag, method
            with self.subTest(reason=reason), patch.object(ZipFile, "infolist", return_value=[entry]), \
                    patch("kit.workbook_import.load_workbook") as loader:
                with self.assertRaisesRegex(ValidationError, reason) as caught:
                    inspect_workbook_sheets(data)
                self.assertNotIn("private", str(caught.exception))
                loader.assert_not_called()

    def test_mixed_separator_directory_markers_do_not_change_the_workbook(self):
        original = _base64(self.book())

        def with_markers(*markers):
            # Windows 在写 ZIP 时会替换反斜杠。用等长占位符同时还原文件头和目录中的原始名称。
            stream = BytesIO(base64.b64decode(original))
            with ZipFile(stream, "a") as archive:
                for path, content in markers:
                    archive.writestr(path.replace("\\", "@"), content)
            raw = stream.getvalue()
            for path, _ in markers:
                raw = raw.replace(path.replace("\\", "@").encode(), path.encode())
            return base64.b64encode(raw).decode()

        mixed = with_markers(("xl\\worksheets/", b""), ("xl\\worksheets\\_rels/", b""), ("xl\\theme\\", b""))
        rows, fingerprint = self.request(original)
        mixed_rows, mixed_fingerprint = self.request(mixed)
        self.assertEqual(mixed_rows, rows)
        self.assertNotEqual(mixed_fingerprint, fingerprint)
        for markers, reason in (
            ((("xl\\worksheets/file.xml", b""),), "反斜杠"),
            ((("xl\\worksheets/", b"payload"),), "反斜杠"),
            ((("xl\\..\\private/", b""),), "相对路径"),
            ((("xl\\/private/", b""),), "空目录"),
            ((("C:\\private/", b""),), "路径"),
            ((("xl\\theme/", b""), ("XL/THEME/", b"")), "同名文件或目录"),
            ((("xl\\externalLinks/", b""),), "外部工作簿"),
        ):
            with self.subTest(reason=reason), patch("kit.workbook_import.load_workbook") as loader:
                with self.assertRaisesRegex(ValidationError, reason):
                    inspect_workbook_sheets(with_markers(*markers))
                loader.assert_not_called()

        # 目录标记也必须先检查加密标志，不能看到末尾分隔符就跳过。
        encrypted = ZipInfo("xl\\theme/")
        encrypted.CRC, encrypted.flag_bits = 0, 1
        with patch.object(ZipFile, "infolist", return_value=[encrypted]), self.assertRaisesRegex(ValidationError, "加密"):
            inspect_workbook_sheets(original)

    def test_distinguishes_old_office_invalid_extension_and_incomplete_archive(self):
        for content, reason in (
            (bytes.fromhex("d0cf11e0a1b11ae1"), "旧版 Office 格式或已加密"),
            (b"not excel", "直接修改文件后缀无效"),
            (b"PK\x03\x04", "不完整或校验失败.*重新下载"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValidationError, reason):
                inspect_workbook_sheets(base64.b64encode(content).decode("ascii"))
