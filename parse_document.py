import io
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pdfplumber
from docx import Document
from docx.table import Table
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from schema import Block

MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 10
MAX_TEXT = 24_000
OFFICE_ARCHIVE_LIMIT = 80 * 1024 * 1024
COMPOUND_FILE = bytes.fromhex("D0CF11E0A1B11AE1")


class DocumentError(ValueError):
    pass


def clean(value):
    return re.sub(r"[\t\u3000 ]+", " ", value.replace("\x00", "")).strip()


def table_text(rows):
    return "\n".join(" | ".join(clean(cell or "") for cell in row) for row in rows if any(row))


def pdf_blocks(blob):
    with pdfplumber.open(io.BytesIO(blob)) as source:
        if len(source.pages) > MAX_PAGES:
            raise DocumentError(f"PDF 共 {len(source.pages)} 页，超过 10 页。")
        blocks, unreadable, margins = [], [], Counter()
        for page in source.pages:
            for area in (page.crop((0, 0, page.width, page.height * .07)),
                         page.crop((0, page.height * .93, page.width, page.height))):
                margins.update({clean(line) for line in (area.extract_text() or "").splitlines() if clean(line)})
        repeated = {line for line, count in margins.items() if count >= 2 and len(source.pages) >= 2}
        for page in source.pages:
            tables = page.find_tables()
            body = page.filter(lambda obj: not any(obj.get("object_type") == "char"
                and box[0] <= (obj["x0"] + obj["x1"]) / 2 <= box[2]
                and box[1] <= (obj["top"] + obj["bottom"]) / 2 <= box[3]
                for box in (table.bbox for table in tables)))
            midpoint = page.width / 2
            body_words = body.extract_words()
            left = [word for word in body_words if word["x1"] < midpoint - 8]
            right = [word for word in body_words if word["x0"] > midpoint + 8]
            across = [word for word in body_words if word["x0"] <= midpoint + 8 and word["x1"] >= midpoint - 8]
            if len(left) >= 15 and len(right) >= 15 and len(across) <= 1:
                columns = [body.crop((0, 0, midpoint, page.height)), body.crop((midpoint, 0, page.width, page.height))]
            else:
                columns = [body]
            order = 0
            for column in columns:
                paragraphs = []
                previous_bottom = None
                for entry in column.extract_text_lines(return_chars=False):
                    line = clean(entry["text"])
                    in_margin = entry["top"] < page.height * .07 or entry["bottom"] > page.height * .93
                    if not line or (in_margin and line in repeated):
                        continue
                    close = previous_bottom is not None and entry["top"] - previous_bottom <= 7
                    previous_bottom = entry["bottom"]
                    if paragraphs and close and not re.search(r"[。！？；.!?]$", paragraphs[-1]):
                        separator = " " if paragraphs[-1][-1:].isascii() and line[:1].isascii() else ""
                        paragraphs[-1] += separator + line
                    else:
                        paragraphs.append(line)
                for paragraph in paragraphs:
                    order += 1
                    blocks.append((f"第 {page.page_number} 页 · 文本 {order}", paragraph))
            for index, table in enumerate(tables, 1):
                value = table_text(table.extract())
                if value:
                    blocks.append((f"第 {page.page_number} 页 · 表格 {index}", value))
            if not order and not any(table_text(table.extract()) for table in tables):
                unreadable.append(page.page_number)
        if not blocks:
            raise DocumentError("未识别到文字。请使用带文字层的 PDF，扫描件需先 OCR。")
        warning = f"第 {', '.join(map(str, unreadable))} 页未识别到文字，可能含扫描图或空白页。" if unreadable else ""
        return blocks, warning


def validate_office_archive(blob, marker):
    with ZipFile(io.BytesIO(blob)) as archive:
        if marker not in archive.namelist():
            raise DocumentError("文件内容与扩展名不符，或文件没有可读的 Office 文档结构。")
        if sum(item.file_size for item in archive.infolist()) > OFFICE_ARCHIVE_LIMIT:
            raise DocumentError("Office 文件解压体积超过限制。")


def convert_office(blob, suffix, target):
    executable = shutil.which("libreoffice") or shutil.which("soffice")
    if not executable:
        raise DocumentError("当前服务缺少 Office 转换组件，请先将文件另存为 PDF 或 PPTX。")
    with TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / f"source{suffix}"
        source.write_bytes(blob)
        subprocess.run([executable, f"-env:UserInstallation={(root / 'profile').as_uri()}",
                        "--headless", "--convert-to", target, "--outdir", directory, str(source)],
                       check=True, timeout=35, capture_output=True)
        return (root / f"source.{target.split(':', 1)[0]}").read_bytes()


def render_docx(blob):
    return convert_office(blob, ".docx", "pdf:writer_pdf_Export")


def docx_blocks(blob):
    validate_office_archive(blob, "word/document.xml")
    document = Document(io.BytesIO(blob))
    with pdfplumber.open(io.BytesIO(render_docx(blob))) as rendered:
        if len(rendered.pages) > MAX_PAGES:
            raise DocumentError(f"DOCX 渲染后共 {len(rendered.pages)} 页，超过 10 页。")
    blocks, paragraphs, tables = [], 0, 0
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            tables += 1
            value = table_text([[cell.text for cell in row.cells] for row in item.rows])
            location = f"表格 {tables}"
        else:
            paragraphs += 1
            value = clean(item.text)
            location = f"段落 {paragraphs}"
        if value:
            blocks.append((location, value))
    return blocks, "DOCX 使用段落和表格定位。图片和图表中的文字未纳入核查。"



def shape_contents(shapes):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from shape_contents(shape.shapes)
        elif shape.has_table:
            yield "表格", table_text([[cell.text for cell in row.cells] for row in shape.table.rows])
        elif shape.has_text_frame:
            yield "文本", "\n".join(filter(None, (clean(p.text) for p in shape.text_frame.paragraphs)))


def presentation_blocks(blob, suffix):
    if suffix == ".ppt":
        blob = convert_office(blob, ".ppt", "pptx:Impress MS PowerPoint 2007 XML")
    validate_office_archive(blob, "ppt/presentation.xml")
    slides = Presentation(io.BytesIO(blob)).slides
    if len(slides) > MAX_PAGES:
        raise DocumentError(f"PPT 共 {len(slides)} 张幻灯片，超过 10 张。")
    blocks, missing = [], []
    for number, slide in enumerate(slides, 1):
        parts = [(label, value) for label, value in shape_contents(slide.shapes) if value]
        if not parts:
            missing.append(str(number))
        for index, (label, value) in enumerate(parts, 1):
            blocks.append((f"第 {number} 张幻灯片 · {label} {index}", value))
    note = f"幻灯片共 {len(slides)} 张，含隐藏页。图片、图表和演讲者备注未纳入核查。"
    if missing:
        note += f" 第 {'、'.join(missing)} 张没有可提取文字。"
    return blocks, note

def parse_document(name, blob):
    if not blob or len(blob) > MAX_BYTES:
        raise DocumentError("请上传非空且不超过 10 MB 的文件。")
    suffix = Path(name).suffix.lower()
    try:
        if suffix == ".pdf" and blob.startswith(b"%PDF-"):
            items, warning = pdf_blocks(blob)
        elif suffix == ".docx" and blob.startswith(b"PK"):
            items, warning = docx_blocks(blob)
        elif (suffix == ".pptx" and blob.startswith(b"PK")
              or suffix == ".ppt" and blob.startswith(COMPOUND_FILE)):
            items, warning = presentation_blocks(blob, suffix)
        else:
            raise DocumentError("请上传有效的 PDF、DOCX、PPT 或 PPTX 文件。")
    except DocumentError:
        raise
    except Exception as error:
        raise DocumentError("无法解析文件。请检查文件是否损坏、加密或能正常打开。") from error
    if not items:
        raise DocumentError("文件没有可提取的正文或表格。")
    if sum(len(value) for _, value in items) > MAX_TEXT:
        raise DocumentError("可提取文字超过 24,000 字符，请拆分文件。")
    if sum(value.count("\ufffd") for _, value in items):
        warning += " 部分文本含乱码，请复核原文。"
    return [Block(str(index), location, value) for index, (location, value) in enumerate(items, 1)], warning
