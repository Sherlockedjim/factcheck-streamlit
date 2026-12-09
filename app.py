import hashlib
import os
import time
from collections import Counter
from pathlib import Path

import pandas as pd
import streamlit as st

from demo import DEMO_PATH, Demo
from engine import run
from export_xlsx import DETAIL_HEADERS, detail_rows, workbook_bytes
from parse_document import DocumentError, parse_document
from providers import Budget, DeepSeek, ProviderError

st.set_page_config(page_title="FactCheck 官方事实核查", page_icon="✓", layout="wide")

st.html("""
<style>
.block-container {max-width: 1120px; padding-top: 3.25rem;}
.fc-banner {
    position: relative; isolation: isolate; overflow: hidden;
    border: 1px solid #60203a; border-radius: 1.25rem;
    background: linear-gradient(116deg, #2b111e 8%, #57152f 62%, #6e2140 100%);
    box-shadow: 0 14px 36px #48152a20;
    color: #fcf7f4; padding: clamp(1.45rem, 4.5vw, 3.15rem);
    margin-bottom: 1.35rem;
}
.fc-banner::after {
    content: ""; position: absolute; z-index: -1; inset: 0; pointer-events: none;
    background:
        repeating-linear-gradient(90deg, transparent 0 53px, #f2c5c119 54px 55px),
        repeating-linear-gradient(0deg, transparent 0 34px, #f2c5c114 35px 36px);
    mask-image: linear-gradient(90deg, transparent 33%, #000 100%);
}
.fc-brand {
    display: inline-block; border-bottom: 1px solid #e6b8aa; padding-bottom: .33rem;
    color: #f1c4b7; font-size: .84rem; font-weight: 650; letter-spacing: .105em;
}
.fc-banner h1 {
    color: #fcf7f4; font-size: clamp(1.65rem, 4.4vw, 3.2rem);
    line-height: 1.16; font-weight: 730; margin: .8rem 0 .65rem; padding: 0;
}
.fc-banner p {margin: 0; color: #f3d9de; font-size: .99rem; max-width: 43rem;}
[data-testid="stFileUploaderDropzone"] {
    border: 1px dashed #ac647a; border-radius: .95rem;
    background: #fbf0f3; padding: clamp(.9rem, 3vw, 1.35rem);
    transition: border-color .18s ease, box-shadow .18s ease, background-color .18s ease;
}
[data-testid="stFileUploaderDropzone"]:hover,
[data-testid="stFileUploaderDropzone"]:focus-within {
    background: #f7e5eb; border-color: #861d42; box-shadow: 0 0 0 3px #861d421c;
}
[data-testid="stFileUploaderDropzoneInstructions"]::before {
    content: "拖拽文件到此处，或点击按钮选择文件";
    display: block; color: #67243f; font-weight: 650;
    font-size: .9rem; line-height: 1.55; margin-bottom: .1rem;
}
.st-key-verification_progress [data-testid="stProgress"] {
    background: linear-gradient(115deg, #fff9fa, #f8edf0);
    border: 1px solid #e5cbd4; border-radius: .9rem; padding: .95rem 1.12rem 1.05rem;
}
.st-key-verification_progress [data-testid="stProgress"] strong {
    color: #76183b; font-variant-numeric: tabular-nums;
    font-size: 1.35rem; font-weight: 750; margin-right: .3rem;
}
.st-key-verification_progress [role="progressbar"] {
    border-radius: .35rem; background: #ecd5de; overflow: hidden;
}
.st-key-verification_progress [role="progressbar"] > div {
    background: linear-gradient(90deg, #671334 0%, #94234c 66%, #bb6a78 100%);
}
@media (max-width: 640px) {
    .block-container {padding-top: 2.25rem;}
    .fc-banner {border-radius: .95rem; margin-bottom: .6rem;}
}
</style>
<header class="fc-banner">
<div class="fc-brand">FactCheck</div>
<h1>公开政策与官方统计核查</h1>
<p>上传课程报告或研究初稿，逐条查看公开来源证据并导出 Excel 核查底稿。</p>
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


st.subheader("核查文件")
mode = st.radio("运行方式", ("联网核查", "试用样例"), horizontal=True)
demo = mode == "试用样例"
key = setting("DEEPSEEK_API_KEY")
upload = None
if demo:
    st.info("试用样例使用预置事实和已记录的官方证据，结果用于展示流程。")
    st.download_button("下载样例 PDF", DEMO_PATH.read_bytes(), "factcheck-sample.pdf", "application/pdf")
else:
    st.caption("支持 PDF、DOCX、PPT、PPTX，最多 10 页或 10 张幻灯片、10 MB。")
    st.caption("读不准的条目会标为「提取待复核」，其余条目继续核查。")
    upload = st.file_uploader("上传报告（支持拖拽）", type=["pdf", "docx", "ppt", "pptx"])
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
            provider = Demo() if demo else DeepSeek(
                key, setting("DEEPSEEK_MODEL", "deepseek-flash"),
                Budget(Path(setting("FACTCHECK_BUDGET_DB", ".factcheck.sqlite3")),
                       cap("FACTCHECK_DAILY_REQUESTS", 120, 10000)))
            results, truncated = run(blocks, provider, cap("FACTCHECK_MAX_CLAIMS", 50, 120), report_progress)
            notes = [warning] if warning else []
            unresolved = sum(result.verdict == "提取待复核" for result in results)
            if unresolved:
                notes.append(f"有 {unresolved} 条或段原文未能可靠提取，已列为「提取待复核」。")
            if truncated:
                notes.append("文档中部分内容达到核查上限。未完成的主张会标出原因。请拆分文档继续核查。")
            note = " ".join(notes)
            bar.progress(97, "**97%** · 正在生成 Excel")
            st.session_state.workbook = workbook_bytes(results, mode, note)
            st.session_state.report = results, note
        except (ProviderError, DocumentError) as error:
            progress_slot.empty()
            st.error(str(error))

if "report" in st.session_state:
    progress_slot.progress(100, "**100%** · 核查完成")
    results, note = st.session_state.report
    st.divider()
    st.subheader("核查结果")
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
