"""从已经过工作簿校验的 XLSX 中定位折算薪资列附图，文件及图片均在内存中读取。"""
from base64 import b64encode
from collections import defaultdict
from io import BytesIO
from posixpath import basename, dirname, join, normpath
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

from openpyxl.utils import get_column_letter


REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MAX_INLINE_BYTES = 1024 * 1024


def _targets(archive, part, kind):
    """按当前 XML 部件解析内部关系编号，支持相对、绝对的包内路径。"""
    path = join(dirname(part), "_rels", basename(part) + ".rels")
    if path not in archive.namelist():
        return {}
    result = {}
    for rel in fromstring(archive.read(path)):
        if rel.get("Type", "").endswith("/" + kind) and rel.get("TargetMode") != "External":
            target = rel.get("Target", "")
            resolved = normpath(join(dirname(part), target)).lstrip("/")
            if resolved.startswith("xl/") and resolved in archive.namelist():
                result[rel.get("Id")] = resolved
    return result


def salary_pictures(content, sheet_path, column):
    """按图片左上角锚定的行列归属原单。未能内联的图片仍标注原表位置。"""
    rows, images, known = defaultdict(list), {}, {}
    total = 0
    with ZipFile(BytesIO(content)) as archive:
        drawings = _targets(archive, sheet_path, "drawing")
        if not drawings:
            return rows, images
        sheet = fromstring(archive.read(sheet_path))
        for drawing in sheet.findall("{*}drawing"):
            part = drawings.get(drawing.get(REL + "id"))
            if not part:
                continue
            targets = _targets(archive, part, "image")
            for anchor in fromstring(archive.read(part)):
                origin = anchor.find("{*}from")
                pic = anchor.find("{*}pic")
                if origin is None or pic is None or origin.findtext("{*}col") != str(column):
                    continue
                row = origin.findtext("{*}row", "")
                if not row.isdecimal() or len(row) > 7:
                    continue
                line = int(row) + 1
                note = {"cell": f"{get_column_letter(column + 1)}{line}"}
                rows[line].append(note)
                blip = pic.find(".//{*}blip")
                target = targets.get(blip.get(REL + "embed")) if blip is not None else None
                if not target or not target.startswith("xl/media/"):
                    continue
                if target not in known and total + archive.getinfo(target).file_size <= MAX_INLINE_BYTES:
                    raw = archive.read(target)
                    mime = ("image/png" if raw.startswith(b"\x89PNG\r\n\x1a\n") else
                            "image/jpeg" if raw.startswith(b"\xff\xd8\xff") else "")
                    if mime:
                        key = str(len(images) + 1)
                        known[target] = key
                        images[key] = "data:" + mime + ";base64," + b64encode(raw).decode("ascii")
                        total += len(raw)
                if target in known:
                    note["image"] = known[target]
    return rows, images
