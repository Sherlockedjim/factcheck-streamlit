#!/usr/bin/env python3
"""Build the standalone offline index.html from actual official snapshots."""
import base64, csv, gzip, json
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
DATA, STATIC = ROOT / "data", ROOT / "static"
def load(p):
    return json.loads(p.read_text(encoding="utf-8"))
def build():
    wdi, micro = load(DATA/"wdi/manifest.json"), load(DATA/"micro/manifest.json")
    countries, files = {}, {}
    macro_count = micro_count = 0
    for e in wdi["series"].values():
        if e["status"] != "ok": continue
        p = DATA/"wdi"/e["file"]
        with gzip.open(p,"rt",encoding="utf-8") as f: data=json.load(f)
        obs=data["observations"]
        assert len(obs)==e["observations"], p
        assert len({(c,y) for c,y,_ in obs})==len(obs), p
        assert all(v is not None for _,_,v in obs), p
        countries.update(data["countries"])
        files[p.name]=base64.b64encode(p.read_bytes()).decode("ascii")
        macro_count+=len(obs)
    for e in micro["datasets"].values():
        if e["status"] != "ok": continue
        p=DATA/"micro"/e["file"]
        with gzip.open(p,"rt",encoding="utf-8",newline="") as f:
            rr=csv.reader(f); header=next(rr); n=sum(1 for _ in rr)
        assert n==e["rows"] and header==e["fields"], (p,header,e["fields"])
        files[p.name]=base64.b64encode(p.read_bytes()).decode("ascii")
        micro_count+=n
    assert len(countries)==wdi["countries"]
    with (DATA/"wdi_indicators.csv").open(encoding="utf-8",newline="") as f:
        indicators=list(csv.DictReader(f))
    d=dict(wdi={**wdi,"country_count":wdi["countries"],"countries":countries},micro=micro,indicators=indicators,china=load(DATA/"china_official.json"),policies=load(DATA/"policies.json"),sources=load(DATA/"sources.json"),files=files)
    encoded=json.dumps(d,ensure_ascii=False,separators=(",",":")).replace("<","\\u003c")
    html=(STATIC/"template.html").read_text(encoding="utf-8")
    html=html.replace("/*__CSS__*/",(STATIC/"style.css").read_text(encoding="utf-8")).replace("/*__JS__*/",(STATIC/"app.js").read_text(encoding="utf-8")).replace("/*__DATA__*/",encoded)
    p=ROOT/"index.html";p.write_text(html,encoding="utf-8")
    print(f"index.html: {p.stat().st_size:,} bytes; WDI: {macro_count:,} rows; ACS: {micro_count:,} rows; China: {len(d['china'])} rows; embedded files: {len(files)}")
    return p
if __name__=="__main__": build()
