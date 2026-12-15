"""Streamlit UI for evidence review and independent official-data browsing."""
from collections import Counter
from html import escape
import re

import altair as alt
import pandas as pd
import streamlit as st

from export_xlsx import DETAIL_HEADERS, detail_rows
from official_library import china_records, policies, sources, wdi_catalog, wdi_manifest, load_wdi
from schema import VERDICTS
from providers import public_url

COLORS = {"证据支持":"#187C70","与证据不符":"#BF4C4B","口径不一致":"#AC721E",
          "信息过时":"#8363A7","证据不足":"#627A93","非事实性判断":"#A9B0BB",
          "待处理/跳过":"#D6C6B4"}
PRIORITY = {"与证据不符":0,"口径不一致":1,"信息过时":2,"证据不足":3,
            "未完成核查":4,"来源读取失败":4,"提取待复核":4}

def safe(text):
    return escape(str(text))

def source_link(url, label="打开原始官方链接"):
    if public_url(url):
        st.link_button(label, url)

def stats():
    rows=china_records()
    manifest=wdi_manifest()
    downloaded=manifest.get("series",{})
    return len(rows),len({r["indicator"] for r in rows}),len(downloaded),sum(v["observations"] for v in downloaded.values())


def library_preview():
    local,indicators,series,obs=stats()
    st.html(f"""<div class="fc-library"><div><span class="fc-kicker">官方资料库</span><h3>基础事实，先从本地查起。</h3><p>历史数据保留官方发布版、地区与统计口径；没有完全匹配时再联网核查。</p></div>
    <div class="fc-library-stat"><strong>{local:,}</strong><span>中国官方数据记录</span></div>
    <div class="fc-library-stat"><strong>{obs:,}</strong><span>已下载国际观察值</span></div></div>""")
    if st.button("浏览官方资料库", key="open_library",use_container_width=True):
        st.session_state.next_page="官方资料库"
        st.rerun()


def about():
    st.html("""<section class="fc-hero"><div class="fc-kicker">关于 FactCheck</div><h1>让研究里的每个事实<br>都有出处。</h1>
    <p>面向高校学生与初级研究人员的中文研究文稿核查工具。用结构化事实、官方来源和可追溯底稿，把繁琐的资料核对变成可复核的工作流。</p></section>""")
    st.subheader("我们如何核查")
    cols=st.columns(3)
    for col,title,desc in zip(cols,("提取与定位","本地优先","人工复核"),
        ("识别政策与官方统计，保留文档页码、段落和原文。A/B进入核查，C/D保留但跳过。",
         "先使用官方历史数据库的精确匹配，再检索白名单官方原始资料，严格比较口径。",
         "展示六类结论和证据，记录处理失败与待核实条目；下载 Excel 作为核查底稿。")):
        with col:
            with st.container(border=True):
                st.markdown("**"+title+"**")
                st.write(desc)
    a,b=st.columns(2)
    with a:
        st.subheader("适合核查")
        st.markdown("- 政策名称、发文机关、发布日期、文号\n- GDP、就业、价格、财政金融等官方统计\n- 统计所属期、地区、单位及口径")
    with b:
        st.subheader("核查边界")
        st.markdown("- 不核查市场预测、投资建议及主观判断\n- 不自动核查深度企业财务、扫描件与图表\n- 未找到证据不等于事实错误；重要结论须人工复核")
    st.info("隐私：上传内容的可提取文字会发送至第三方 DeepSeek 进行提取与比较。请勿提交未获授权的保密或个人敏感材料。试用样例无需 API Key。")
    st.subheader("结论与执行状态")
    for name,desc in zip(VERDICTS,("同一主体、期间及口径的官方证据支持原文。","可比官方证据明确与原文矛盾。","范围、口径、单位或期间不具直接可比性。","已有明确更新或替代的官方依据。","证据或必要字段不充分，不能判真伪。","观点、预测、评价等非事实对象。")):
        st.markdown(f"**{name}**　{desc}")
    st.caption("提取待复核、来源读取失败、未完成核查、C 类未进入核查是执行状态，不是第七类事实结论。")


def table_download(data, name):
    st.download_button("下载当前数据 CSV",data.to_csv(index=False).encode("utf-8-sig"),name,"text/csv",key=name)


def library():
    st.html("""<section class="fc-hero compact"><div class="fc-kicker">官方资料库</div><h1>在原始出处中找到答案。</h1><p>历史快照可以离线查询。不同机构、币种、期间及版本不混用。</p></section>""")
    try:
        local,indicators,series,obs=stats()
        for c,label,n in zip(st.columns(4),("中国数据记录","中国指标","国际已下载指标","国际观察值"),(local,indicators,series,obs)):
            c.metric(label,f"{n:,}")
        cn,wb,pol,nav=st.tabs(["中国官方统计","国际经济金融 WDI","政策文件","官方来源与微观数据"])
        with cn:
            records=china_records()
            frame=pd.DataFrame(records)
            cols=st.columns([1,1,1.3])
            topic=cols[0].selectbox("主题",["全部"]+sorted(frame.category.unique()),key="cn_topic")
            year=cols[1].selectbox("所属年度",["全部"]+sorted(frame.period.unique(),reverse=True),key="cn_year")
            q=cols[2].text_input("搜索指标/单位/口径",placeholder="例如 GDP、粮食、货币",key="cn_query")
            view=frame
            if topic!="全部":
                view=view[view.category==topic]
            if year!="全部":
                view=view[view.period==year]
            if q:
                view=view[view.apply(lambda row:q.lower() in " ".join(map(str,row.values)).lower(),axis=1)]
            st.caption(f"{len(view):,} 条匹配记录")
            if view.empty:
                st.info("没有完全匹配的本地记录。请更换条件或使用官方来源导航。")
            else:
                opts=sorted(view.indicator.unique())
                chosen=st.selectbox("查看指标趋势与证据",opts,key="cn_indicator")
                timeline=frame[frame.indicator==chosen].copy()
                timeline["数值"]=pd.to_numeric(timeline.value,errors="coerce")
                newest=timeline.sort_values("period",ascending=False).iloc[0]
                a,b=st.columns([1,2])
                with a:
                    st.metric(f"{chosen} · {newest.period}年",f"{newest.value} {newest.unit}")
                    st.caption(newest.scope+"；"+newest.version)
                    source_link(newest.url)
                with b:
                    if len(timeline)>1 and timeline.unit.nunique()==1:
                        st.line_chart(timeline.sort_values("period"),x="period",y="数值",color="#187C70",height=220)
                        st.caption("各年发布版，可能存在后续修订；不等同于最新可比序列。")
                    else:
                        st.caption("该指标暂无多个可比较年度；保留原始记录，不插补。")
                columns={"indicator":"指标","period":"年份","region":"地区","value":"数值","unit":"单位","scope":"口径","publisher":"发布机构","published":"发布日","version":"版本","verified":"核验日","url":"官方链接","id":"资料ID"}
                table=view[list(columns)].rename(columns=columns)
                st.dataframe(table,hide_index=True,column_config={"官方链接":st.column_config.LinkColumn("官方链接",display_text="原文")},height=min(480,43+36*len(table)))
                record_id=st.selectbox("资料详情",view.id.tolist(),format_func=lambda rid: f"{rid} · "+view.loc[view.id==rid,"indicator"].iloc[0]+" · "+view.loc[view.id==rid,"period"].iloc[0])
                r=view[view.id==record_id].iloc[0]
                with st.container(border=True):
                    st.markdown(f"**{r.indicator}｜{r.period} · {r.region}**")
                    st.write(r.evidence)
                    st.caption(f"{r.publisher} · {r.published} · 核验 {r.verified} · {r.version}")
                    if r.revision_sensitive:
                        st.warning("可能修订：未明确版本时，核查流程会转官方检索。")
                    source_link(r.url)
                table_download(table,"china-official.csv")
        with wb:
            manifest=wdi_manifest()
            catalogue=pd.DataFrame(wdi_catalog())
            st.caption(f"世界银行 WDI · 配置 {len(catalogue)} 项 · 实际下载 {series} 项 · {obs:,} 条非空观察值")
            st.markdown("[世界银行数据条款](https://data.worldbank.org/summary-terms-of-use) · [指标 API 文档](https://datahelpdesk.worldbank.org/knowledgebase/articles/889392)")
            if not series:
                st.warning("国际离线快照尚未成功下载。下方是配置目录（不是已有数值）；下载任务完成后将自动读取真实数据。")
            failed=[r for r in manifest.get("attempts",[]) if r["status"]!="ok"]
            if failed:
                with st.expander(f"{len(failed)} 项本轮未成功下载 / 需审核"):
                    st.dataframe(pd.DataFrame(failed),hide_index=True)
            topic=st.selectbox("国际指标主题",sorted(catalogue.category.unique()))
            selection=catalogue[catalogue.category==topic]
            st.dataframe(selection.rename(columns={"code":"指标编码","name":"指标名称","unit":"单位","scope":"统计口径","category":"主题"}).assign(下载状态=selection.code.map(lambda code:"已下载" if code in manifest["series"] else "未下载")),hide_index=True)
            available=selection[selection.code.isin(manifest["series"])]
            if not available.empty:
                code=st.selectbox("选择已下载指标",available.code.tolist(),format_func=lambda c:available.loc[available.code==c,"name"].iloc[0])
                payload=load_wdi(code)
                options=sorted({r[0] for r in payload["observations"]},key=lambda iso:payload["countries"][iso])
                iso=st.selectbox("国家/经济体",options,index=options.index("CHN") if "CHN" in options else 0,format_func=lambda x:payload["countries"][x]+" ("+x+")")
                df=pd.DataFrame([r for r in payload["observations"] if r[0]==iso],columns=["经济体","年份","数值"]).sort_values("年份")
                st.line_chart(df,x="年份",y="数值",color="#187C70",height=270)
                st.caption(f"{payload['spec']['unit']} · 版本 {payload['version']} · 下载 {payload['retrieved']} · 逐条发布日期未提供")
                st.write(payload["source"])
                with st.expander("官方指标定义及统计口径"):
                    st.write(payload["definition"])
                source_link(payload["url"],"查看 WDI 指标及数据")
                table_download(df.assign(指标=code,单位=payload["spec"]["unit"],版本=payload["version"],来源=payload["url"]),"wdi-"+code+".csv")
        with pol:
            for p in policies():
                with st.expander(p["name"]):
                    st.write(f"{p['publisher']} ｜ {p['number']} ｜ 成文 {p['document_date']} ｜ 官网页面发布 {p['published']}")
                    st.caption(f"生效日期：{p['effective']}；{p['status']}；最近核验：{p['verified']}；{p['version']}")
                    source_link(p["url"])
        with nav:
            st.info("收入分组、企业调查比例等是微观相关汇总统计，并非个人或企业原始样本。原始微观资料须遵守许可、匿名化与抽样规则，不能直接证明全国总体事实。")
            st.dataframe(pd.DataFrame(sources()),hide_index=True,column_config={"入口":st.column_config.LinkColumn("官方入口",display_text="访问")})
            st.subheader("公开微观样本 · ACS PUMS")
            from pathlib import Path
            import json
            root=Path(__file__).resolve().parent/"data"/"micro"
            manifest_path=root/"manifest.json"
            records=json.loads(manifest_path.read_text()).get("datasets",{}) if manifest_path.exists() else {}
            if not records:
                st.caption("尚无成功下载的匿名微观样本；GitHub 下载任务会尝试获取 2024 年 AK、NV、DE 的公开个人/住房记录。")
            else:
                st.metric("已下载匿名样本记录",f"{sum(r['rows'] for r in records.values()):,}")
                key=st.selectbox("样本",list(records),format_func=lambda k:records[k]["state"]+" · "+records[k]["type"])
                r=records[key]
                path=root/Path(r["file"]).name
                st.caption(f"{r['version']} · {r['state']} · {r['type']} · {r['rows']:,} 条 · 下载 {r['retrieved']}")
                if r.get("missing_fields"):
                    st.caption("原始文件未提供的选定字段（未填补）："+", ".join(r["missing_fields"]))
                st.dataframe(pd.read_csv(path,nrows=100),hide_index=True)
                st.caption("预览前100条；压缩文件包含所选经济字段及调查权重，不含样本序列ID。仅供研究，不能直接推断总体。收入须使用 ADJINC，住房金额须参考 ADJHSG，并按官方调查权重处理。")
                st.download_button("下载匿名样本 CSV.GZ",path.read_bytes(),path.name,"application/gzip")
                source_link(r["documentation"],"查看原始资料与数据字典")

    except (OSError,ValueError,KeyError,TypeError) as error:
        st.error("官方资料库读取失败。请管理员检查资料文件；文稿核查仍可使用联网路径。")


def summary_chart(counts):
    data=[{"结论":key,"数量":counts.get(key,0),"颜色":color}
          for key,color in COLORS.items()]
    # Donut gives overall mix; adjacent labels show counts even for zero categories.
    if not sum(r["数量"] for r in data):
        return
    chart=alt.Chart(pd.DataFrame(data)).mark_arc(innerRadius=63,outerRadius=95,stroke="#FFFFFF",strokeWidth=2).encode(
        theta=alt.Theta("数量:Q"),color=alt.Color("结论:N",scale=alt.Scale(domain=list(COLORS),range=list(COLORS.values())),legend=None),
        tooltip=["结论:N","数量:Q"]
    ).properties(height=215)
    st.altair_chart(chart,use_container_width=True,theme=None)


def render_results(results, note, name, when, mode, workbook, partial=False):
    total=len(results)
    counts=Counter(r.conclusion for r in results if r.conclusion)
    pending=sum(r.verdict in {"未完成核查","提取待复核","来源读取失败"} for r in results)
    skipped=sum(r.claim.grade in {"C","D"} for r in results)
    ab=sum(r.claim.grade in {"A","B"} for r in results)
    local=sum(r.stage=="local" for r in results)
    has_search=sum(any(t.startswith("检索｜") for t in r.trace) for r in results)
    status="待继续 / 待复核" if pending or partial else "本次处理完成"
    st.divider()
    st.html(f"""<div class="fc-result-title"><div><span class="fc-kicker">核查结果</span><h1>研究文稿核查报告</h1><p>{safe(name)}　·　{safe(when)}　·　{safe(mode)}</p></div><span class="fc-status">{safe(status)}</span></div>""")
    for col,label,value,helptext in zip(st.columns(4),("总条目","A/B 可检索","C/D 跳过","本地直接命中"),(total,ab,skipped,local),
        ("包含未完成与跳过条目","进入核查范围，不表示全部已完成","二手测算或非事实性判断","精确数据匹配并可使用该版本")):
        col.metric(label,f"{value:,}",help=helptext)
    if note:
        st.warning(note)
    left,right=st.columns([1,2])
    with left:
        with st.container(border=True):
            st.markdown("**结论分布**")
            summary_chart({**counts,"待处理/跳过":total-sum(counts.values())})
            st.caption(f"{sum(counts.values())}/{total} 条获得六类结论；{pending} 条待处理。")
    with right:
        with st.container(border=True):
            st.markdown("**按结论筛选**")
            for pair in (VERDICTS[:2],VERDICTS[2:4],VERDICTS[4:]):
                a,b=st.columns(2)
                for col,verdict in zip((a,b),pair):
                    if col.button(f"{verdict}  ·  {counts[verdict]}",key="filter_"+verdict,use_container_width=True):
                        st.session_state["verdict_filter"]=verdict
            a,b=st.columns(2)
            if a.button(f"待处理 / 跳过　{total-sum(counts.values())}",key="filter_pending",use_container_width=True):
                st.session_state["verdict_filter"]="待处理/跳过"
            if b.button("全部结果",key="filter_all",use_container_width=True):
                st.session_state["verdict_filter"]="全部"
    problems=sum(counts[v] for v in ("与证据不符","口径不一致","信息过时"))
    st.caption(f"{'样例模拟检索' if mode=='试用样例' else '实际发起联网检索'} {has_search} 条；优先核对 {problems} 条不符、口径或过时问题，以及 {counts['证据不足']} 条证据不足。")
    priority=[(i,r) for i,r in enumerate(results,1) if r.verdict in PRIORITY]
    if priority:
        st.subheader("优先复核")
        for i,r in sorted(priority,key=lambda x:PRIORITY[x[1].verdict])[:4]:
            st.html(f'<div class="fc-priority"><span style="color:{COLORS.get(r.verdict,"#9A6B44")}">{safe(r.verdict)}</span><strong>FC-{i:03d} · {safe(r.claim.quote[:95])}{"…" if len(r.claim.quote)>95 else ""}</strong><small>{safe(r.claim.block.location)}</small></div>')
    st.subheader("逐条核查明细")
    a,b,c=st.columns([1.4,1,1])
    selected=a.selectbox("结论 / 状态",["全部",*VERDICTS,"待处理/跳过"],key="verdict_filter")
    kinds=b.selectbox("事实类型",["全部"]+sorted({r.claim.kind for r in results}))
    grade=c.selectbox("可核查性",["全部","A","B","C","D","待分级"])
    shown=[(i,r) for i,r in enumerate(results,1)
           if (selected=="全部" or selected==r.conclusion or selected=="待处理/跳过" and not r.conclusion)
           and (kinds=="全部" or r.claim.kind==kinds)
           and (grade=="全部" or (r.claim.grade or "待分级")==grade)]
    st.caption(f"已筛选 {len(shown)} / {total} 条。下载底稿始终导出全部条目。")
    view=st.radio("显示方式",["证据卡片","紧凑表格"],horizontal=True,key="result_view")
    if view=="紧凑表格":
        rows=list(detail_rows(results))
        st.dataframe(pd.DataFrame([rows[i-1] for i,_ in shown],columns=DETAIL_HEADERS),hide_index=True,
                     column_config={"来源链接":st.column_config.LinkColumn("来源链接",display_text="原文")})
    else:
        for i,r in shown:
            c=r.claim
            with st.container(border=True):
                displayed=r.conclusion or r.status
                color=COLORS.get(displayed,"#9A6B44")
                st.html(f'<div class="fc-item"><span class="fc-pill" style="color:{color};border-color:{color}">{safe(displayed)}</span><span class="fc-item-meta">FC-{i:03d}　{safe(c.kind)}　{safe(c.grade or "待分级")}　{safe(c.block.location)}</span></div><div class="fc-quote">{safe(c.quote[:150])}{"…" if len(c.quote)>150 else ""}</div><div class="fc-reason">{safe(r.reason[:165])}{"…" if len(r.reason)>165 else ""}</div>')
                with st.expander("查看原文、核验字段和证据"):
                    st.markdown("**原文定位**")
                    st.caption(c.block.location)
                    st.text(c.quote)
                    if c.block.text != c.quote:
                        with st.expander("查看所在原文段落 / PDF 文本块"):
                            st.text(c.block.text)
                    st.markdown("**结构化核验字段**")
                    fields={"主体":c.entity,"指标/字段":c.field or c.subject,"期间":c.period,"地区":c.region,"数值":c.value,"单位":c.unit,"口径":c.scope}
                    grid=st.columns(2)
                    for n,(label,value) in enumerate(fields.items()):
                        grid[n%2].markdown(f"**{label}**　{safe(value or '未明确')}")
                    st.markdown("**判定理由**")
                    st.write(r.reason)
                    st.caption("处理状态："+r.status)
                    if r.source:
                        st.markdown("**官方证据 / 候选线索**" if r.verdict not in {"证据支持","与证据不符","口径不一致","信息过时"} else "**官方证据**")
                        s=r.source
                        st.caption(f"{s.publisher} · {s.title} · {s.date or '发布日期未知'}")
                        if s.dataset_id:
                            st.caption(f"本地记录 {s.dataset_id} · {s.version} · 最近核验 {s.verified}；下方是结构化摘录。")
                        if r.evidence:
                            st.text(r.evidence)
                        source_link(s.url)
                    else:
                        st.caption("尚无足以确认的官方原文。")
                    st.markdown("**复核建议**")
                    st.write(r.suggestion)
                    if r.trace or r.candidates:
                        with st.expander("处理轨迹与相关来源"):
                            for event in r.trace:
                                st.text(event)
                            for source in r.candidates:
                                if public_url(source.url):
                                    st.markdown(f"[{safe(source.publisher or '候选来源')} · {safe(source.title[:65])}]({source.url})")
    if not shown:
        st.info("没有符合筛选条件的条目。")
    st.download_button("下载 Excel 核查底稿"+("（部分结果）" if pending or partial else ""),workbook,
                       "factcheck-partial.xlsx" if pending or partial else "factcheck-results.xlsx",
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",type="primary")
