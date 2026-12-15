import hashlib
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import streamlit as st

from dashboard import about, library, library_preview, render_results
from demo import DEMO_PATH, Demo
from engine import run, resume
from export_xlsx import workbook_bytes
from parse_document import MAX_PAGES, UPLOAD_TYPES, DocumentError, parse_document
from providers import Budget, DeepSeek, ProviderError, daily_request_limit

st.set_page_config(page_title="FactCheck | 研究证据工作台",page_icon="✓",layout="wide")

st.html("""
<style>
:root {--ink:#23313d;--muted:#62717b;--wine:#702a3d;--teal:#187c70;--line:#e3e2df;}
.stApp {background:#f7f6f2;}
.block-container {max-width:1320px;padding-top:2.5rem;padding-bottom:4rem;}
[data-testid="stHeader"] {background:rgba(247,246,242,.94);}
h1,h2,h3 {letter-spacing:-.025em;color:var(--ink);}
.fc-brand {display:flex;align-items:center;justify-content:space-between;border-top:3px solid var(--wine);padding:.85rem 0 .55rem;border-bottom:1px solid var(--line);}
.fc-logo {font-weight:800;letter-spacing:-.045em;font-size:1.65rem;color:var(--wine);}
.fc-brand-sub {font-size:.82rem;color:var(--muted);letter-spacing:.025em;}
.fc-hero {background:linear-gradient(120deg,#23313d 0%,#33474c 100%);border-radius:18px;padding:clamp(1.6rem,4.5vw,3.1rem);color:#fff;margin:.9rem 0 .9rem;box-shadow:0 10px 30px rgba(35,49,61,.08);position:relative;overflow:hidden;}
.fc-hero::after {content:"";width:480px;height:480px;border:1px solid rgba(255,255,255,.12);border-radius:50%;position:absolute;right:-160px;top:-270px;box-shadow:0 0 0 38px rgba(255,255,255,.025),0 0 0 76px rgba(255,255,255,.018);pointer-events:none;}
.fc-kicker {font-size:.78rem;letter-spacing:.12em;font-weight:720;color:var(--teal);display:block;margin-bottom:.5rem;}
.fc-hero .fc-kicker {color:#9ed3bd;}
.fc-hero h1 {font-size:clamp(2rem,4.3vw,3.65rem);line-height:1.16;color:#fff;padding:0;margin:.45rem 0 1rem;max-width:850px;font-weight:760;}
.fc-hero p {font-size:1.03rem;line-height:1.8;max-width:770px;color:#e3ece9;margin:0;position:relative;z-index:1;}
.fc-hero.compact {padding:1.5rem 2.2rem;}
.fc-hero.compact h1 {font-size:clamp(1.9rem,3.6vw,2.75rem);}
[data-testid="stMetric"] {background:#fff;border:1px solid var(--line);border-radius:13px;padding:1rem 1.15rem;min-height:110px;box-shadow:0 3px 12px rgba(45,53,55,.025);}
[data-testid="stMetricLabel"] p {color:#667680;font-size:.88rem;font-weight:600;}
[data-testid="stMetricValue"] {color:var(--ink);font-weight:730;letter-spacing:-.045em;}
[data-testid="stVerticalBlockBorderWrapper"] {background:#fff;border-radius:12px;}
.st-key-research_intake {background:#fff;border:1px solid var(--line);padding:clamp(1rem,3vw,1.55rem);border-radius:16px;}
[data-testid="stFileUploaderDropzone"] {border:1px dashed #b9b5b0;border-radius:12px;background:#faf9f7;}
[data-testid="stFileUploaderDropzoneInstructions"]::before {content:"拖拽文件到这里，或点击选择";display:block;color:#26353e;font-weight:650;}
div[data-testid="stButton"] button,div[data-testid="stDownloadButton"] button {border-radius:9px;font-weight:630;}
.fc-process {display:flex;flex-wrap:wrap;gap:.55rem;margin:1.1rem 0;color:var(--muted);font-size:.84rem;}
.fc-process span {padding:.42rem .7rem;border:1px solid #dfe4e0;border-radius:7px;background:#fff;}
.fc-library {background:#eef4ef;border:1px solid #dce8df;border-radius:13px;padding:1.5rem;display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:1.4rem;align-items:center;margin-top:1rem;}
.fc-library h3 {margin:0 0 .45rem;padding:0;font-size:1.25rem;}
.fc-library p {color:var(--muted);margin:0;font-size:.9rem;}
.fc-library-stat {border-left:1px solid #d2dfd5;padding-left:1.3rem;display:flex;flex-direction:column;gap:.1rem;}
.fc-library-stat strong {font-size:1.75rem;color:#1a6d5e;font-weight:760;letter-spacing:-.06em;}
.fc-library-stat span {font-size:.78rem;color:#62717b;}
.fc-result-title {display:flex;align-items:center;justify-content:space-between;gap:1rem;margin:1.25rem 0 1rem;}
.fc-result-title h1 {font-size:clamp(1.9rem,3.4vw,2.65rem);margin:0;padding:0;line-height:1.2;}
.fc-result-title p {color:var(--muted);font-size:.88rem;margin:.55rem 0 0;overflow-wrap:anywhere;}
.fc-status {border:1px solid #c7dace;background:#e9f2ec;color:#235f50;border-radius:8px;padding:.6rem .85rem;font-weight:650;font-size:.83rem;white-space:nowrap;}
.fc-priority {display:grid;grid-template-columns:95px 1fr minmax(95px,auto);gap:12px;align-items:center;background:#fff;border:1px solid var(--line);border-radius:9px;padding:.85rem 1rem;margin:.45rem 0;font-size:.89rem;}
.fc-priority span {font-weight:700;}
.fc-priority strong {font-weight:580;color:var(--ink);overflow-wrap:anywhere;}
.fc-priority small {color:var(--muted);}
.fc-item {display:flex;align-items:center;justify-content:space-between;gap:.65rem;flex-wrap:wrap;margin-bottom:.7rem;}
.fc-pill {border:1px solid;border-radius:6px;font-weight:700;font-size:.78rem;padding:.25rem .58rem;background:#fff;}
.fc-item-meta {font-size:.8rem;color:#6c7a84;}
.fc-quote {color:#22313d;font-size:1.06rem;font-weight:640;line-height:1.65;overflow-wrap:anywhere;}
.fc-reason {color:#62717b;font-size:.88rem;margin-top:.5rem;line-height:1.6;overflow-wrap:anywhere;}
[data-testid="stExpander"] details {border-color:#e1e3e2;border-radius:8px;}
[data-testid="stText"] {white-space:pre-wrap;overflow-wrap:anywhere;}
@media(max-width:760px){.fc-library{grid-template-columns:1fr 1fr;gap:1rem}.fc-library>div:first-child{grid-column:span 2}.fc-library-stat{padding-left:.6rem}.fc-result-title{align-items:flex-start;flex-direction:column}.fc-priority{grid-template-columns:1fr;gap:.25rem}.fc-brand-sub{display:none}}
</style>
<header class="fc-brand"><span class="fc-logo">FactCheck.</span><span class="fc-brand-sub">研究证据工作台</span></header>
""")

def setting(name,default=""):
    if name in os.environ:
        return os.environ[name]
    try:
        return st.secrets.get(name,default)
    except (FileNotFoundError,st.errors.StreamlitSecretNotFoundError):
        return default


def cap(name,fallback,maximum):
    try:
        return min(max(int(setting(name,fallback)),1),maximum)
    except (ValueError,TypeError):
        return fallback


def live_provider(key):
    budget=Budget(Path(setting("FACTCHECK_BUDGET_DB",".factcheck.sqlite3")),
                  daily_request_limit(cap("FACTCHECK_DAILY_REQUESTS",120,10000),cap("FACTCHECK_DAILY_REQUEST_MULTIPLIER",2,4)))
    return DeepSeek(key,setting("DEEPSEEK_MODEL","deepseek-flash"),budget)


if "next_page" in st.session_state:
    st.session_state.page=st.session_state.pop("next_page")
page=st.radio("页面",["文稿核查","官方资料库","关于网站"],horizontal=True,key="page",label_visibility="collapsed")
if page=="官方资料库":
    library()
    st.stop()
if page=="关于网站":
    about()
    st.stop()

st.html("""<section class="fc-hero"><span class="fc-kicker">文稿核查</span><h1>从每条研究事实，<br>追溯至权威证据。</h1><p>上传中文 PDF 或 DOCX，提取政策和官方统计，先查离线官方资料库，再核查官方来源。生成清晰的证据面板与 Excel 底稿。</p></section>""")
st.html('<div class="fc-process"><span>文档解析</span><span>事实提取与分级</span><span>本地资料匹配</span><span>官方检索</span><span>证据判定</span><span>Excel 底稿</span></div>')

with st.container(key="research_intake"):
    st.subheader("提交研究文稿")
    mode=st.radio("运行方式",("联网核查","试用样例"),index=1 if st.session_state.get("last_mode")=="试用样例" else 0,horizontal=True,key="mode")
    st.session_state.last_mode=mode
    demo=mode=="试用样例"
    key=setting("DEEPSEEK_API_KEY")
    upload=None
    consent=False
    if demo:
        st.info("样例使用预置事实及已记录官方证据演示流程，不调用第三方接口。")
        st.download_button("下载样例 PDF",DEMO_PATH.read_bytes(),"factcheck-sample.pdf","application/pdf")
        consent=True
    else:
        st.caption(f"中文 PDF / DOCX · PDF 最多 {MAX_PAGES} 页 · 单文件不超过 10 MB · 不支持扫描件和图片图表自动核查")
        upload=st.file_uploader("上传研究文稿",type=UPLOAD_TYPES,key="upload")
        consent=st.checkbox("我确认有权上传该文件，并同意可提取文字发送至 DeepSeek 等第三方服务进行事实提取及证据比较。",key="consent")
        if not key:
            st.info("联网核查需管理员配置 DeepSeek API Key。可先体验离线资料库与试用样例。")
    blob=DEMO_PATH.read_bytes() if demo else upload.getvalue() if upload else b""
    name=DEMO_PATH.name if demo else upload.name if upload else ""
    identity=(mode,name,hashlib.sha256(blob).hexdigest())
    # Preserve a completed report on navigation; a new upload/mode resets it.
    if not blob and "report" in st.session_state and st.session_state.get("identity",("",))[0]==mode:
        identity=st.session_state.identity
        name=identity[1]
    if st.session_state.get("identity")!=identity:
        st.session_state.identity=identity
        for field in ("report","workbook","document_warning","when","verdict_filter","result_view"):
            st.session_state.pop(field,None)
    start=st.button("开始核查",type="primary",use_container_width=True,disabled=not blob or not consent or (not demo and not key),key="start")

progress_slot=st.empty()
if start:
    elapsed=time.monotonic()-st.session_state.get("last_started",-100)
    if not demo and elapsed<8:
        st.warning("请稍等几秒再发起下一次核查。")
    else:
        for field in ("report","workbook","verdict_filter","result_view"):
            st.session_state.pop(field,None)
        if not demo:
            st.session_state.last_started=time.monotonic()
        with progress_slot.container():
            status=st.status("正在解析文档",expanded=True)
            with status:
                current=st.empty()
                checklist=st.empty()
            steps=["文档解析","事实提取与分级","本地资料库匹配","官方检索","证据判定","Excel 生成"]
            finished=set()
            skipped=set()
            def show(stage,detail):
                status.update(label=detail,state="running")
                current.write(detail)
                checklist.markdown("\n".join(f"- {'✅' if s in finished else '—' if s in skipped else '▶' if s==stage else '○'} {s}" for s in steps))
            def report_progress(fraction,stage):
                if stage.startswith("正在提取"):
                    active=steps[1]
                elif stage.startswith("本地"):
                    active=steps[2]
                    finished.add(steps[1])
                else:
                    active=steps[3] if stage.startswith("官方检索") else steps[4]
                    finished.update(steps[:3])
                show(active,stage)
            try:
                show(steps[0],"正在解析 PDF / DOCX")
                blocks,warning=parse_document(name,blob)
                st.session_state.document_warning=warning
                finished.add(steps[0])
                provider=Demo() if demo else live_provider(key)
                results,truncated=run(blocks,provider,cap("FACTCHECK_MAX_CLAIMS",80,120),report_progress)
                finished.update(steps[:3])
                if any(any(e.startswith("检索｜") for e in r.trace) for r in results):
                    finished.add(steps[3])
                else:
                    skipped.add(steps[3])
                finished.add(steps[4])
                pending=sum(r.status in {"未完成核查","来源读取失败","提取待复核"} for r in results)
                notes=[warning] if warning else []
                if pending:
                    notes.append(f"{pending} 条未完成或提取/来源异常，底稿明确标为部分结果。")
                if truncated:
                    notes.append("达到单文件核查上限；剩余原文须拆分后继续。")
                note=" ".join(notes)
                show(steps[5],"正在生成 Excel 核查底稿")
                workbook=workbook_bytes(results,mode,note)
                finished.add(steps[5])
                st.session_state.workbook=workbook
                st.session_state.report=results,note,truncated
                st.session_state.when=datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M (北京时间)")
                checklist.markdown("\n".join(("— " if s in skipped else "✅ ")+s+("（无需检索）" if s in skipped else "") for s in steps))
                status.update(label="处理已结束，存在待复核项" if pending or truncated else "核查及 Excel 底稿生成完成",
                              state="error" if pending or truncated else "complete",expanded=bool(pending or truncated))
            except (ProviderError,DocumentError,ValueError) as error:
                status.update(label="任务未完成",state="error",expanded=True)
                st.error(str(error))

if "report" in st.session_state:
    previous,note,truncated=st.session_state.report
    pending_count=sum(r.verdict in {"未完成核查","来源读取失败","提取待复核"} for r in previous)
    if pending_count and not demo and key and consent and st.button(f"继续未完成核查（{pending_count}条）",key="resume"):
        try:
            provider=live_provider(key)
            resumed=resume(previous,provider,cap("FACTCHECK_MAX_CLAIMS",80,120),
                           lambda fraction,stage:progress_slot.info(stage))
            note=" ".join(filter(None,(st.session_state.get("document_warning",""),"已继续未完成条目；已完成结果保留。")))
            st.session_state.report=resumed,note,truncated
            st.session_state.workbook=workbook_bytes(resumed,mode,note)
        except ProviderError as error:
            st.error(str(error))
    results,note,truncated=st.session_state.report
    render_results(results,note,name,st.session_state.get("when",""),mode,st.session_state.workbook,truncated)
else:
    try:
        library_preview()
    except (OSError,ValueError,KeyError):
        st.warning("官方资料库暂不可读；可继续联网核查。")

# Admin-only information (never show daily quota on ordinary results).
admin_secret=setting("FACTCHECK_ADMIN_TOKEN")
if admin_secret:
    with st.sidebar.expander("管理员 / 调试"):
        entered=st.text_input("管理员访问码",type="password",key="admin_access")
        import hmac
        if entered and hmac.compare_digest(entered,str(admin_secret)):
            try:
                used,maximum,remaining=live_provider(key).budget.status()
                st.metric("今日已用",f"{used}/{maximum}")
                st.caption(f"剩余额度 {remaining}")
            except ProviderError:
                st.warning("调用计数暂不可读。")
