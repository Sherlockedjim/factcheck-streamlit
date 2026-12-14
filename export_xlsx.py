from collections import defaultdict
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

DETAIL_HEADERS = ("核查编号", "原文摘录", "原文位置", "事实类型", "可核查性", "结论",
                  "判定理由", "证据原文", "证据标题", "证据链接", "修改建议",
                  "处理环节", "主张主体", "核查字段", "时期", "数值", "单位", "口径", "证据用途", "获取方式")
STAGES = {"classification": "事实分类", "extraction": "事实提取", "search": "公开检索", "fetch": "原文读取",
          "comparison": "证据比对", "quota": "每日调用额度", "claim_limit": "单文件上限", "model": "模型请求", "request": "接口请求"}
METHODS = {"direct": "直接读取原文", "search_content": "搜索返回原文", "fetch_api": "备用读取原文", "unreadable": "尚未读到原文"}


def detail_rows(results):
    for index, row in enumerate(results, 1):
        yield (f"FC-{index:03d}", row.claim.quote, row.claim.block.location, row.claim.kind, row.claim.grade,
               row.verdict, row.reason, row.evidence, row.source.title if row.source else "",
               row.source.url if row.source else "", row.suggestion, STAGES.get(row.stage, row.stage),
                row.claim.entity, row.claim.field or row.claim.subject, row.claim.period,
                row.claim.value, row.claim.unit, row.claim.scope,
                "间接证据，待原始发布方确认" if row.verdict == "间接证据支持" else
                "支持判定的原文" if row.verdict in {"证据支持", "与证据不符", "口径不一致", "信息过时", "部分支持"} else "相关线索，尚未确认",
                METHODS.get(row.source.method, row.source.method) if row.source else "")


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
    trace = workbook.create_sheet("核查过程")
    info = workbook.create_sheet("运行说明")
    add_row(detail, DETAIL_HEADERS)
    add_row(sources, ("来源网址", "证据标题", "发布网站", "发布日期", "获取方式", "关联核查编号"))
    add_row(trace, ("核查编号", "处理环节", "检索词或网址", "记录说明"))
    references = defaultdict(list)
    source_by_url = {}
    for row, result in zip(detail_rows(results), results):
        add_row(detail, row, link_column=10)
        for source in (*result.candidates, *((result.source,) if result.source else ())):
            if row[0] not in references[source.url]:
                references[source.url].append(row[0])
            if source.url not in source_by_url or source.text:
                source_by_url[source.url] = source
        for event in result.trace:
            parts = event.split("｜", 2)
            values = (row[0], *parts, *([""] * (3 - len(parts))))
            add_row(trace, values, link_column=3 if len(parts) > 1 and parts[1].startswith(("https://", "http://")) else None)
    for url, ids in references.items():
        source = source_by_url[url]
        add_row(sources, (url, source.title, source.publisher, source.date, METHODS.get(source.method, source.method), "、".join(ids)), link_column=1)
    add_row(info, ("项目", "说明"))
    add_row(info, ("运行模式", mode))
    add_row(info, ("处理提示", note))
    add_row(info, ("复核", "证据支持须对应同一主体、字段和口径。未确认条目的摘录和链接是相关线索，不代表事实已获证实。"))
    add_row(info, ("来源获取", "direct=直接读取；search_content=搜索接口返回的网页正文；fetch_api=备用网页读取；unreadable=候选网址未读到正文。搜索摘要不作证据。"))
    style(detail, (15, 48, 23, 14, 14, 18, 45, 60, 44, 55, 44, 18, 28, 32, 18, 24, 16, 32, 28, 22))
    style(sources, (70, 45, 23, 18, 22, 38))
    style(trace, (15, 22, 65, 70))
    style(info, (22, 85))
    payload = BytesIO()
    workbook.save(payload)
    return payload.getvalue()
