"""为月出勤预览生成内存中的虚构工作簿，覆盖折算列附图和错误的使用区域声明。"""
from base64 import b64decode, b64encode
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook


def workbook(*sheets, narrow_dimension=False, note_column=None):
    """仅将测试数据编码成上传请求，不读写业务原表。"""
    book = Workbook()
    for index, rows in enumerate(sheets):
        sheet = book.active if index == 0 else book.create_sheet()
        sheet.title = f"出勤{index + 1}"
        for row in rows:
            sheet.append(row)
    data = BytesIO()
    book.save(data)
    if narrow_dimension or note_column is not None:
        data = _package(data, narrow_dimension, note_column)
    return b64encode(data.getvalue()).decode("ascii")


def _package(data, narrow, column):
    import re
    output = BytesIO()
    with ZipFile(data) as source, ZipFile(output, "w", ZIP_DEFLATED) as dest:
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        package_rel = "http://schemas.openxmlformats.org/package/2006/relationships"
        for path in source.namelist():
            raw = source.read(path)
            if path == "xl/worksheets/sheet1.xml":
                if narrow:
                    raw = re.sub(rb'<dimension ref="[^"]+"/>', b'<dimension ref="A1"/>', raw)
                if column is not None:
                    drawing = f'<drawing xmlns:r="{rel}" r:id="rId1"/></worksheet>'.encode()
                    raw = raw.replace(b"</worksheet>", drawing)
            if column is not None and path == "[Content_Types].xml":
                raw = raw.replace(b"</Types>", b'<Default Extension="png" ContentType="image/png"/>'
                    b'<Override PartName="/xl/drawings/drawing1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/></Types>')
            dest.writestr(path, raw)
        if column is not None:
            def relationship(kind, target):
                return (f'<Relationships xmlns="{package_rel}"><Relationship Id="rId1" Type="{rel}/{kind}" '
                        f'Target="{target}"/></Relationships>')
            dest.writestr("xl/worksheets/_rels/sheet1.xml.rels", relationship("drawing", "../drawings/drawing1.xml"))
            dest.writestr("xl/drawings/_rels/drawing1.xml.rels", relationship("image", "../media/test.png"))
            drawing_ns = "http://schemas.openxmlformats.org/drawingml/2006"
            def picture(col):
                return (f"<oneCellAnchor><from><col>{col}</col><row>1</row></from>"
                        '<pic><blipFill><a:blip r:embed="rId1"/></blipFill></pic></oneCellAnchor>')
            dest.writestr("xl/drawings/drawing1.xml", f'<wsDr xmlns="{drawing_ns}/spreadsheetDrawing" '
                          f'xmlns:a="{drawing_ns}/main" xmlns:r="{rel}">{picture(column)}{picture(0)}</wsDr>')
            dest.writestr("xl/media/test.png", b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
    return output


def source_examples(number="TEST001", name="合成出勤"):
    """两种来源的姓名、工号可绑到隔离库的当月合成人员。"""
    daily = [["姓名", "部门", "状态", "工号", "职务", "应出勤天数", "实际出勤天数",
              "2026-11-01 星期日", "2026-11-02 星期一", "确认状态", "折算薪资", "剩余休假天数"],
             [name, "合成部门", "在职", number, "运营", 20, 20.5, "√", "正常(09:02),缺卡(-)", "已确认", "半天调休", 0],
             ["缺号样例", "合成部门", "离职", "-", None, 10, 0, "-", None, None, None, None]]
    grouped = [["姓名", "基本信息", "出勤统计", None, "打卡时间", "每日考勤结果"],
               [None, "工号", "应出勤天数", "工作日出勤天数", "2026-11-01", "2026-11-01 星期日"],
               [name, number, 20, 19.5, "09:00,18:00", "正常"]]
    return workbook(daily, note_column=10), workbook(grouped, narrow_dimension=True)
