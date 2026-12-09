from collections import defaultdict
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

DETAIL_HEADERS = ("核查编号", "原文摘录", "原文位置", "事实类型", "可核查性", "结论",
                  "判定理由", "证据原文", "证据标题", "证据链接", "修改建议")


def detail_rows(results):
    for index, row in enumerate(results, 1):
        yield (f"FC-{index:03d}", row.claim.quote, row.claim.block.location, row.claim.kind, row.claim.grade,
               row.verdict, row.reason, row.evidence, row.source.title if row.source else "",
               row.source.url if row.source else "", row.suggestion)


def add_row(sheet, values, link_column=None):
    row = sheet.max_row + 1 if sheet["A1"].value is not None else 1
    for column, value in enumerate(values, 1):
        cell = sheet.cell(row, column)
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", str(value))
        cell.data_type = "s"
        cell.alignment = Alignment(vertical="top", wrap_text=True)
        if column == link_column and value:
            cell.hyperlink = value
            cell.style = "Hyperlink"
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    if row > 1:
        sheet.row_dimensions[row].height = 58 if sheet.title == "核查明细" else 44


def style(sheet, widths):
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="126B60")
    for column, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(column)].width = width


def workbook_bytes(results, mode, note=""):
    workbook = Workbook()
    detail = workbook.active
    detail.title = "核查明细"
    sources = workbook.create_sheet("来源网址")
    info = workbook.create_sheet("运行说明")
    add_row(detail, DETAIL_HEADERS)
    add_row(sources, ("来源网址", "证据标题", "发布网站", "发布日期", "关联核查编号"))
    references = defaultdict(list)
    source_by_url = {}
    for row, result in zip(detail_rows(results), results):
        add_row(detail, row, link_column=10)
        if result.source:
            references[result.source.url].append(row[0])
            source_by_url[result.source.url] = result.source
    for url, ids in references.items():
        source = source_by_url[url]
        add_row(sources, (url, source.title, source.publisher, source.date, "、".join(ids)), link_column=1)
    add_row(info, ("项目", "说明"))
    add_row(info, ("运行模式", mode))
    add_row(info, ("处理提示", note))
    add_row(info, ("复核", "核查结论仅依据本次找到的官方原文。请复核文档位置、证据片段和适用口径。"))
    style(detail, (15, 48, 23, 14, 14, 18, 45, 60, 44, 55, 44))
    style(sources, (70, 45, 23, 18, 38))
    style(info, (22, 85))
    payload = BytesIO()
    workbook.save(payload)
    return payload.getvalue()
