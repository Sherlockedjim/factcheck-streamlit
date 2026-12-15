from collections import defaultdict
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

DETAIL_HEADERS = ("核查编号","原文位置","原文摘录","事实类型","可核查性","结论",
                  "判定理由","核验要点","证据原文","来源信息","来源链接")
STAGES = {"classification":"事实分类","extraction":"事实提取","local":"本地资料库匹配","search":"官方检索",
          "fetch":"原文读取","comparison":"证据判定","quota":"每日调用额度","claim_limit":"单文件上限","model":"模型请求","request":"接口请求"}
METHODS = {"direct":"直接读取原文","search_content":"搜索接口返回的正文","fetch_api":"备用读取原文",
           "unreadable":"尚未读到原文","local_official":"本地官方结构化记录"}

def detail_rows(results):
    for index,row in enumerate(results,1):
        c,s = row.claim,row.source
        fields = "；".join(f"{k}：{v}" for k,v in (
            ("主体",c.entity),("指标/字段",c.field or c.subject),("时期",c.period),("地区",c.region),
            ("数值",c.value),("单位",c.unit),("口径",c.scope),("处理状态",row.status),
            ("修改建议",row.suggestion)) if v)
        info = "；".join(filter(None, (s.publisher,s.title,s.date,METHODS.get(s.method,s.method),
                 f"资料ID：{s.dataset_id}" if s.dataset_id else "", f"版本：{s.version}" if s.version else "",
                 f"核验：{s.verified}" if s.verified else "",
                 "相关线索/待确认" if row.verdict not in {"证据支持","与证据不符","口径不一致","信息过时"} else ""))) if s else ""
        yield (f"FC-{index:03d}",c.block.location,c.quote,c.kind,c.grade,
               row.conclusion or f"—（{row.status}）",row.reason,fields,row.evidence,info,s.url if s else "")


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
    add_row(sources, ("来源网址", "证据标题", "发布网站", "发布日期", "获取方式", "关联核查编号", "资料ID", "版本", "最近核验"))
    add_row(trace, ("核查编号", "处理环节", "检索词或网址", "记录说明"))
    references = defaultdict(list)
    source_by_url = {}
    for row, result in zip(detail_rows(results), results):
        add_row(detail, row, link_column=11)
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
        add_row(sources, (url, source.title, source.publisher, source.date, METHODS.get(source.method, source.method), "、".join(ids), source.dataset_id, source.version, source.verified), link_column=1)
    add_row(info, ("项目", "说明"))
    add_row(info, ("运行模式", mode))
    add_row(info, ("处理提示", note))
    add_row(info, ("复核", "证据支持须对应同一主体、字段和口径。未确认条目的摘录和链接是相关线索，不代表事实已获证实。"))
    add_row(info, ("来源获取", "direct=直接读取；search_content=搜索接口返回的网页正文；fetch_api=备用网页读取；unreadable=候选网址未读到正文。local_official=本地官方结构化记录；搜索摘要不作证据。"))
    style(detail, (15, 24, 54, 14, 14, 22, 48, 60, 66, 62, 65))
    style(sources, (70, 45, 23, 18, 22, 38, 30, 32, 18))
    style(trace, (15, 22, 65, 70))
    style(info, (22, 85))
    payload = BytesIO()
    workbook.save(payload)
    return payload.getvalue()
