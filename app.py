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

st.markdown("""
<style>
.block-container {max-width: 1130px; padding-top: 3.4rem;}
.fc-banner {background: #153b34; color: #f3faf6; border-radius: 20px;
padding: 2.2rem 2.5rem; margin-bottom: 1.4rem;}
.fc-banner p {margin: 0; color: #c7ded4; font-size: 1.04rem}
.fc-banner h1 {padding: 0; margin: .35rem 0 .5rem; color: #f3faf6; font-size: clamp(1.8rem, 4vw, 3.15rem)}
.fc-brand {font-size: .92rem; color: #9ee4ce; font-weight: 650;}
</style>
<div class="fc-banner">
<div class="fc-brand">FactCheck</div>
<h1>公开政策与官方统计核查</h1>
<p>上传课程报告或研究初稿，逐条查看公开来源证据并导出 Excel 核查底稿。</p>
</div>
""", unsafe_allow_html=True)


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
    upload = st.file_uploader("上传报告", type=["pdf", "docx", "ppt", "pptx"])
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

if st.button("开始核查", type="primary", disabled=not blob or (not demo and not key)):
    st.session_state.pop("report", None)
    elapsed = time.monotonic() - st.session_state.get("last_started", -100.0)
    if not demo and elapsed < 8:
        st.warning("请稍等几秒再发起下一次核查。")
    else:
        if not demo:
            st.session_state.last_started = time.monotonic()
        bar = st.progress(0, "正在解析文件")
        try:
            blocks, warning = parse_document(name, blob)
            provider = Demo() if demo else DeepSeek(
                key, setting("DEEPSEEK_MODEL", "deepseek-flash"),
                Budget(Path(setting("FACTCHECK_BUDGET_DB", ".factcheck.sqlite3")),
                       cap("FACTCHECK_DAILY_REQUESTS", 120, 10000)))
            results, truncated = run(blocks, provider, cap("FACTCHECK_MAX_CLAIMS", 50, 120), bar.progress)
            notes = [warning] if warning else []
            unresolved = sum(result.verdict == "提取待复核" for result in results)
            if unresolved:
                notes.append(f"有 {unresolved} 条或段原文未能可靠提取，已列为「提取待复核」。")
            if truncated:
                notes.append("文档中部分内容达到核查上限。未完成的主张会标出原因。请拆分文档继续核查。")
            st.session_state.report = results, " ".join(notes)
        except (ProviderError, DocumentError) as error:
            bar.empty()
            st.error(str(error))

if "report" in st.session_state:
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
    st.download_button("下载 Excel 核查底稿", workbook_bytes(results, mode, note),
                       "factcheck-results.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
