"""Read only the displayed cells and list validation ranges of the local collection template."""

import os
from pathlib import Path
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

TEMPLATE = Path("大模型数据采集模板_v6.xlsx")
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
CELL = re.compile(r"([A-Z]{1,3})([1-9]\d*)")
LIST = re.compile(r"'?([^'!]+)'?!\$([A-Z]+)\$(\d+):\$\2\$(\d+)")


def column(letters):
    n = 0
    for letter in letters:
        n = n * 26 + ord(letter) - 64
    return n - 1


def text(node):
    return "".join(part.text or "" for part in node.iterfind(".//{*}t"))


def sheet_data(root, shared):
    cells = {}
    for cell in root.findall("{*}sheetData/{*}row/{*}c"):
        ref = CELL.fullmatch(cell.get("r", ""))
        if not ref:
            continue
        value = cell.findtext("{*}v")
        kind = cell.get("t")
        if kind == "inlineStr":
            value = text(cell)
        elif kind == "s" and value is not None:
            value = shared[int(value)]
        elif kind == "b":
            value = "TRUE" if value == "1" else "FALSE"
        if value is None or value == "":
            continue
        cells[int(ref[2]) - 1, column(ref[1])] = value
    if not cells:
        return {"rows": [], "lists": {}}
    height = 1 + max(i for i, j in cells)
    width = 1 + max(j for i, j in cells)
    if height * width > 250000:
        raise ValueError("表格范围过大，无法在网页预览")
    rows = [[cells.get((i, j)) for j in range(width)] for i in range(height)]
    lists = {}
    for rule in root.findall("{*}dataValidations/{*}dataValidation"):
        if rule.get("type") != "list":
            continue
        target = LIST.fullmatch(rule.findtext("{*}formula1") or "")
        if not target:
            continue
        for region in rule.get("sqref", "").split():
            start = CELL.fullmatch(region.split(":")[0].replace("$", ""))
            if start:
                lists[column(start[1])] = {
                    "sheet": target[1],
                    "col": column(target[2]),
                    "first": int(target[3]) - 1,
                    "end": int(target[4]),
                    "prompt": rule.get("prompt", ""),
                }
    return {"rows": rows, "lists": lists}


def workbook():
    path = Path(os.environ.get("UG_TEMPLATE_PATH") or TEMPLATE).expanduser()
    if path.is_symlink() or not path.is_file():
        raise ValueError("请放入本地采集模板或设置 UG_TEMPLATE_PATH")
    try:
        with ZipFile(path) as archive:

            def read(name):
                if archive.getinfo(name).file_size > 16 * 1024 * 1024:
                    raise ValueError("工作表文件过大")
                return ET.fromstring(archive.read(name))

            root = read("xl/workbook.xml")
            links = {
                r.get("Id"): r.get("Target")
                for r in read("xl/_rels/workbook.xml.rels")
                if r.get("TargetMode") != "External" and r.get("Type", "").endswith("/worksheet")
            }
            shared = (
                [text(t) for t in read("xl/sharedStrings.xml")]
                if "xl/sharedStrings.xml" in archive.namelist()
                else []
            )
            result = []
            for sheet in root.findall("{*}sheets/{*}sheet"):
                if sheet.get("state", "visible") != "visible":
                    continue
                name = sheet.get("name")
                part = posixpath.normpath(posixpath.join("xl", links[sheet.attrib[REL]])).lstrip("/")
                if not part.startswith("xl/worksheets/"):
                    raise ValueError("工作表路径无效")
                result.append({"name": name, **sheet_data(read(part), shared)})
            if not result:
                raise ValueError("没有可显示的工作表")
            return {"sheets": result}
    except (BadZipFile, ET.ParseError, KeyError, IndexError, OSError) as exc:
        raise ValueError("无法读取采集模板，请检查项目中的工作簿") from exc
