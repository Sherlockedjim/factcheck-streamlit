import hashlib
import os
import time
from collections import Counter
from pathlib import Path

import pandas as pd
import streamlit as st

from demo import DEMO_PATH, Demo
from engine import run, resume
from export_xlsx import DETAIL_HEADERS, detail_rows, workbook_bytes
from parse_document import MAX_PAGES, UPLOAD_TYPES, DocumentError, parse_document
from providers import Budget, DeepSeek, ProviderError, daily_request_limit

st.set_page_config(page_title="FactCheck 研究数据核查", page_icon="✓", layout="wide")

st.html("""
<style>
.block-container {max-width: 1120px; padding-top: clamp(2.7rem, 5vw, 4.5rem);}
.fc-masthead {
    border-top: 3px solid #702a3d; border-bottom: 1px solid #dcd4ca;
    padding: 1.25rem 0 clamp(1.5rem, 3.4vw, 2.6rem);
    margin-bottom: .7rem;
}
.fc-brand {
    display: inline-flex; align-items: center; gap: .55rem;
    color: #702a3d; font-size: 1rem; font-weight: 720; letter-spacing: .035em;
}
.fc-brand::before {
    content: ""; display: inline-block; width: .57rem; height: .57rem;
    background: #702a3d;
}
.fc-brief {
    display: grid; grid-template-columns: minmax(0, 1fr) minmax(14rem, .43fr);
    gap: clamp(1.45rem, 4vw, 3.1rem); align-items: end; margin-top: 1.7rem;
}
.fc-masthead h1 {
    color: #252320; font-size: clamp(1.87rem, 4.2vw, 3.15rem);
    line-height: 1.17; font-weight: 720; letter-spacing: -.028em;
    margin: 0 0 .8rem; padding: 0;
}
.fc-masthead p {margin: 0; color: #504c46; line-height: 1.7; font-size: 1rem; text-wrap: pretty;}
.fc-evidence {
    border-left: 1px solid #dcd4ca; padding-left: clamp(1rem, 2.8vw, 2rem);
    margin: 0;
}
.fc-evidence dt {color: #702a3d; font-weight: 680; font-size: .85rem; margin-bottom: .4rem;}
.fc-evidence dd {margin: 0; color: #504c46; line-height: 1.65; font-size: .88rem;}
.st-key-research_intake {
    border: 1px solid #dfd7ce; border-radius: .5rem;
    background-color: #fffdfa; padding: clamp(1rem, 3vw, 1.65rem);
}
[data-testid="stFileUploaderDropzone"] {
    border: 1px dashed #a48c8f; border-radius: .35rem;
    background-color: #f7f4f0; padding: clamp(.9rem, 3vw, 1.2rem);
    transition: border-color .18s ease, background-color .18s ease;
}
[data-testid="stFileUploaderDropzone"]:hover,
[data-testid="stFileUploaderDropzone"]:focus-within {
    background-color: #f2ebe9; border-color: #702a3d;
}
[data-testid="stFileUploaderDropzoneInstructions"] {
    display: flex; flex-direction: column; align-items: flex-start; gap: .23rem;
}
[data-testid="stFileUploaderDropzoneInstructions"]::before {
    content: "拖拽文件到此处，或点击按钮选择文件";
    display: block; color: #3b302e; font-weight: 650;
    font-size: .9rem; line-height: 1.55; margin-bottom: .1rem;
}
.st-key-verification_progress [data-testid="stProgress"] {
    background-color: #fffdfa; border: 1px solid #dfd7ce;
    border-radius: .5rem; padding: .9rem 1.05rem 1rem;
}
.st-key-verification_progress [data-testid="stProgress"] strong {
    color: #702a3d; font-variant-numeric: tabular-nums;
    font-size: 1.35rem; font-weight: 730; margin-right: .3rem;
}
.st-key-verification_progress [role="progressbar"] {
    border-radius: .2rem; background-color: #e9dedf; overflow: hidden;
}
.st-key-verification_progress [role="progressbar"] > div {
    background-color: #702a3d;
}
@media (max-width: 760px) {
    .fc-brief {grid-template-columns: minmax(0, 1fr); gap: 1rem; margin-top: 1.35rem;}
    .fc-brief .fc-evidence {border-left: 0; border-top: 1px solid #e1d9cf; padding: .75rem 0 0;}
}
</style>
<header class="fc-masthead">
<div class="fc-brand">FactCheck</div>
<div class="fc-brief">
    <div>
        <h1>研究数据与公开事实核查</h1>
        <p>面向研究员筛查文稿中数据与公开陈述的真实性，逐条核对数值、统计口径和发布来源。</p>
    </div>
    <dl class="fc-evidence">
        <dt>审核底稿</dt>
        <dd>Excel 保留文稿位置、证据摘录和来源链接，供复核与留痕。</dd>
    </dl>
</div>
</header>
""")


def setting(name, default=""):
    if name in os.environ:
        return os.environ[name]
    try:
        return st.secrets.get(name, default)
    except FileNotFoundError:
        return default


def cap(name, fallback, maximum):
    try:
        return min(max(int(setting(name, fallback)), 1), maximum)
    except (TypeError, ValueError):
        return fallback


def live_provider(key):
    budget = Budget(Path(setting("FACTCHECK_BUDGET_DB", ".factcheck.sqlite3")),
                    daily_request_limit(cap("FACTCHECK_DAILY_REQUESTS", 120, 10000),
                                        cap("FACTCHECK_DAILY_REQUEST_MULTIPLIER", 2, 4)))
    return DeepSeek(key, setting("DEEPSEEK_MODEL", "deepseek-flash"), budget)


with st.container(key="research_intake"):
    st.subheader("提交核查材料")
    mode = st.radio("运行方式", ("联网核查", "试用样例"), horizontal=True)
    demo = mode == "试用样例"
    key = setting("DEEPSEEK_API_KEY")
    upload = None
    if demo:
        st.info("试用样例使用预置事实和已记录的官方证据，结果用于展示流程。")
        st.download_button("下载样例 PDF", DEMO_PATH.read_bytes(), "factcheck-sample.pdf", "application/pdf")
    else:
        st.caption(f"仅支持 PDF、PPT、PPTX。PDF 最多 {MAX_PAGES} 页，PowerPoint 最多 {MAX_PAGES} 张幻灯片。每个文件不超过 10 MB。")
        st.caption("逐条保留原文和来源；未完成、读取失败与证据不足会分别说明。")
        upload = st.file_uploader("上传研究文稿（支持拖拽）", type=UPLOAD_TYPES)
        if not key:
            st.info("联网核查等待管理员配置 DeepSeek，当前可使用试用样例。")
        else:
            st.caption("点击核查后，可提取的文字会发送至 DeepSeek。请仅上传可交给第三方处理的文件。")

    blob = DEMO_PATH.read_bytes() if demo else upload.getvalue() if upload else b""
    name = DEMO_PATH.name if demo else upload.name if upload else ""
    identity = (mode, name, hashlib.sha256(blob).hexdigest())
    if st.session_state.get("identity") != identity:
        st.session_state.identity = identity
        st.session_state.pop("report", None)
        st.session_state.pop("workbook", None)
        st.session_state.pop("document_warning", None)

    start = st.button("开始核查", type="primary", disabled=not blob or (not demo and not key))
with st.container(key="verification_progress"):
    progress_slot = st.empty()

if start:
    st.session_state.pop("report", None)
    st.session_state.pop("workbook", None)
    elapsed = time.monotonic() - st.session_state.get("last_started", -100.0)
    if not demo and elapsed < 8:
        st.warning("请稍等几秒再发起下一次核查。")
    else:
        if not demo:
            st.session_state.last_started = time.monotonic()
        bar = progress_slot.progress(2, "**2%** · 正在解析文件")

        def report_progress(fraction, stage):
            percent = round(10 + 84 * fraction)
            bar.progress(percent, f"**{percent}%** · {stage}")

        try:
            blocks, warning = parse_document(name, blob)
            st.session_state.document_warning = warning
            provider = Demo() if demo else live_provider(key)
            results, truncated = run(blocks, provider, cap("FACTCHECK_MAX_CLAIMS", 80, 120), report_progress)
            notes = [warning] if warning else []
            unresolved = sum(result.verdict == "提取待复核" for result in results)
            if unresolved:
                notes.append(f"有 {unresolved} 条或段原文未能可靠提取，已列为「提取待复核」。")
            unfinished = sum(result.verdict == "未完成核查" for result in results)
            if unfinished:
                notes.append(f"有 {unfinished} 条尚未完成核查，请按条目原因恢复后继续。")
            if not demo:
                try:
                    used, maximum, remaining = provider.budget.status()
                    notes.append(f"网站今日调用：已用 {used}/{maximum} 次，剩余 {remaining} 次。")
                except ProviderError:
                    notes.append("今日调用计数暂不可读取，已保留本次核查结果。")
            if truncated:
                notes.append("文档中部分内容达到核查上限。未完成的主张会标出原因。请拆分文档继续核查。")
            note = " ".join(notes)
            bar.progress(97, "**97%** · 正在生成 Excel")
            st.session_state.workbook = workbook_bytes(results, mode, note)
            st.session_state.report = results, note
        except (ProviderError, DocumentError) as error:
            progress_slot.empty()
            st.error(str(error))

if "report" in st.session_state and not demo and key:
    previous, _ = st.session_state.report
    pending_count = sum(result.verdict in {"未完成核查", "来源读取失败", "提取待复核"} for result in previous)
    if pending_count and st.button(f"继续未完成的核查（{pending_count}条）"):
        provider = live_provider(key)
        resumed = resume(previous, provider, cap("FACTCHECK_MAX_CLAIMS", 80, 120),
                         lambda fraction, stage: progress_slot.progress(round(100 * fraction), stage))
        note = " ".join(filter(None, (st.session_state.get("document_warning", ""), "本次继续未完成项，已完成结果保留。")))
        try:
            used, maximum, remaining = provider.budget.status()
            note += f" 网站今日调用：已用 {used}/{maximum} 次，剩余 {remaining} 次。"
        except ProviderError:
            note += " 今日调用计数暂不可读取。"
        st.session_state.report = resumed, note
        st.session_state.workbook = workbook_bytes(resumed, mode, note)

if "report" in st.session_state:
    progress_slot.progress(100, "**100%** · 本次处理已结束")
    results, note = st.session_state.report
    st.divider()
    st.subheader("核查结果")
    st.caption("证据支持表示已核对原始来源；间接证据支持表示公开查询平台字段相符，仍需原始发布方确认。其余链接可能只是相关线索，详见判定理由和核查过程。")
    if note:
        st.warning(note)
    counts = Counter(result.verdict for result in results)
    if not results:
        st.info("未提取到可展示的主张。")
    else:
        st.caption(" · ".join(f"{verdict} {count} 条" for verdict, count in counts.items()))
        selected = st.multiselect("按结论筛选", list(counts), default=list(counts))
        table = pd.DataFrame(detail_rows(results), columns=DETAIL_HEADERS)
        shown = table[table["结论"].isin(selected)]
        st.dataframe(shown, hide_index=True, column_config={"证据链接": st.column_config.LinkColumn("证据链接")})
    workbook = st.session_state.get("workbook")
    if workbook is None:
        workbook = workbook_bytes(results, mode, note)
    st.download_button("下载 Excel 核查底稿", workbook,
                       "factcheck-results.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
