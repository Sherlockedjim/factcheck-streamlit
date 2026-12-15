"""Offline official records. Only exact, compatible, version-appropriate records
can produce a local verdict; a miss or ambiguity always falls back to online.
"""
import csv
import gzip
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from quantities import normalize, quantity
from schema import Claim, Result, Source

ROOT = Path(__file__).resolve().parent / "data"
COUNTRY = {"全国","中国","我国","中华人民共和国","CHN","China"}
DYNAMIC = ("最新","目前","当前","现在","截至今日","现行","仍有效")
QUALIFIERS = (
    ("实际","不变价","可比价"), ("名义","现价"), ("同比","比上年","增长率","增速","涨幅"),
    ("环比",), ("不含农户","不包括农户"), ("全社会","含农户"), ("规上","规模以上"),
    ("全口径","全部工业","全行业"), ("年末","期末","余额","存量"), ("增量","新增"),
    ("中位数",), ("人均",), ("城镇",), ("农村",),
)


def data_file(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def china_records():
    return data_file("china_official.json")


def policies():
    return data_file("policies.json")


def sources():
    return data_file("sources.json")


def wdi_manifest():
    path = ROOT / "wdi" / "manifest.json"
    return json.loads(path.read_text()) if path.exists() else {"series":{},"attempts":[]}


def wdi_catalog():
    with (ROOT / "wdi_indicators.csv").open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


@lru_cache(maxsize=8)
def _wdi_file(path, mtime):
    with gzip.open(path,"rt",encoding="utf-8") as f:
        return json.load(f)


def load_wdi(code):
    row = wdi_manifest()["series"].get(code)
    if not row:
        return None
    filename = Path(row["file"]).name
    path = ROOT / "wdi" / filename
    return _wdi_file(str(path), path.stat().st_mtime_ns)


def wdi_observations(code, economy=None):
    series=load_wdi(code)
    if not series:
        return []
    return [dict(economy=series["countries"][iso],iso=iso,period=year,value=value)
            for iso,year,value in series["observations"] if not economy or iso==economy]


@dataclass(frozen=True)
class LocalMatch:
    result: Result | None
    message: str
    candidate: Source | None = None


def as_source(record):
    return Source(record["url"],record["title"],record["publisher"],record["published"],
                  record["evidence"],"local_official",dataset_id=record["id"],
                  version=record["version"],verified=record["verified"])


def clean_name(s):
    return normalize(s).casefold()


def version_explicit(claim, record):
    text=normalize(claim.quote+" "+claim.scope)
    published=record["published"]
    return published in text or published.replace("-","") in text or (
        "初步核算" in text and "初步核算" in record["scope"] and
        ("统计公报" in text or "初步核算" in claim.scope)
    )


def scope_safe(claim, record):
    context=normalize(claim.subject+" "+claim.scope+" "+claim.quote)
    expected=normalize(record["indicator"]+" "+record["scope"])
    if re.search(r"第[一二三四1234]季度|[1-9]月份|1[0-2]月|上半年|下半年|季度|环比|单月",context):
        # An explicitly cited annual release date may include month; it still
        # must not be mistaken for a monthly observation.
        if not version_explicit(claim,record) or re.search(r"季度|环比|上半年|下半年|单月",context):
            return False
    if record["indicator"]=="粮食产量" and any(word in context for word in ("夏粮","秋粮","早稻","冬小麦","谷物","进口","出口","播种","单位面积","单产","人均")):
        return False
    if any(word in context for word in ("预测","预计","目标","估算","截至目前","累计至")):
        return False
    for group in QUALIFIERS:
        if any(word in context for word in group) and not any(word in expected for word in group):
            # "增长率" can mean a ratio in the exact named indicator, but
            # an extra disambiguating qualification must never be ignored.
            return False
    if "不含农户" in expected and not any(word in context for word in ("不含农户","不包括农户")):
        return False
    if "规上" in expected or "规模以上" in expected:
        if not any(word in context for word in ("规上","规模以上")):
            return False
    return True


def conclusion(claim, record, source):
    wanted=quantity(claim.value, claim.unit)
    actual=quantity(record["value"],record["unit"])
    if not actual or not wanted or actual[0]!="scalar" or wanted[0]!="scalar" or actual[1]!=wanted[1]:
        return LocalMatch(None,"单位或数值结构不能直接比较，转官方检索。",source)
    if wanted!=actual and re.search(r"约|大致|近\s*\d|左右|超过|不足|至少|至多",claim.quote):
        return LocalMatch(None,"近似值或范围需要进一步核实，转官方检索。",source)
    # Do not call a rounded report figure incorrect (e.g. 1.35e14 vs 1.349084e14).
    if wanted!=actual:
        from decimal import Decimal
        surface=normalize(claim.value).replace(",","")
        try:
            quantum=Decimal(1).scaleb(Decimal(surface).as_tuple().exponent)
            scale=quantity(str(quantum),claim.unit)
            if scale and abs(wanted[2][0]-actual[2][0]) <= abs(scale[2][0])/2:
                return LocalMatch(None,"数值可能是舍入表达，转官方检索。",source)
        except Exception:
            pass
    verdict="证据支持" if wanted==actual else "与证据不符"
    reason=(f"本地官方资料在指标、地区、年度、单位和口径上相符；{record['version']} "
            f"记录为 {record['value']}{record['unit']}。")
    return LocalMatch(Result(claim,verdict,reason,"保留原始发布链接及版本；关键数据仍须人工复核。",
                             source,source.text,stage="local",trace=(f"本地命中｜{record['id']}｜{record['version']}",)),
                      "完全匹配",source)


def local_check(claim):
    if claim.grade not in {"A","B"}:
        return LocalMatch(None,"无需检索")
    if claim.kind=="政策":
        for record in policies():
            if clean_name(claim.subject)!=clean_name(record["name"]):
                continue
            evidence=f"{record['name']}；发文机构：{record['publisher']}；文号：{record['number']}；成文日期：{record['document_date']}"
            source=Source(record["url"],record["name"],record["publisher"],record["published"],evidence,
                          "local_official",dataset_id=record["id"],version=record["version"],verified=record["verified"])
            fields={"文号":"number","机构":"publisher","发布机构":"publisher","成文日期":"document_date","名称":"name"}
            if not any(w in claim.quote for w in DYNAMIC) and claim.field in fields and clean_name(claim.value)==clean_name(record[fields[claim.field]]):
                return LocalMatch(Result(claim,"证据支持","历史政策文件对应字段一致，不代表当前效力。",
                                  "引用官方文件并注明成文日期。",source,evidence,stage="local",
                                  trace=(f"本地命中｜{record['id']}｜历史发布版",)),"完全匹配",source)
            return LocalMatch(None,"对应政策存在，但日期、字段或现行效力尚需联网核对。",source)
        return LocalMatch(None,"本地未收录对应政策，转官方检索。")
    if claim.kind!="统计":
        return LocalMatch(None,"非本地统计或政策资料，转官方检索。")
    year=re.fullmatch(r"((?:19|20)\d{2})(?:年|年度|全年)?",normalize(claim.period))
    if not year or not claim.region:
        return LocalMatch(None,"期间或地区不明确，拒绝直接复用本地数字。")
    name=clean_name(claim.subject)
    if claim.region in COUNTRY:
        records=[r for r in china_records() if r["period"]==year[1] and r["region"]=="全国"
                 and name in {clean_name(r["indicator"]),*(clean_name(a) for a in r["aliases"])}]
        if len(records)==1:
            record=records[0]
            source=as_source(record)
            if any(w in claim.quote for w in DYNAMIC):
                return LocalMatch(None,"主张涉及当前状态，历史快照需联网核实。",source)
            if not scope_safe(claim,record):
                return LocalMatch(None,"本地有同名数据，但口径未完全匹配，转官方检索。",source)
            if record["revision_sensitive"] and not version_explicit(claim,record):
                return LocalMatch(None,"本地为历史发布版，指标可能修订，转官方检索确认。",source)
            return conclusion(claim,record,source)
        if records:
            return LocalMatch(None,"本地存在多条候选，拒绝自动选择版本。",as_source(records[0]))
    # WDI is a distinct source series, not a substitute for national data.
    context=claim.quote+" "+claim.scope
    if not any(w in context.casefold() for w in ("world bank","wdi","世界银行")):
        return LocalMatch(None,"本地未完全匹配；国际口径不得代替国家统计口径，转官方检索。")
    aliases={"中国":"CHN","全国":"CHN","我国":"CHN","美国":"USA","日本":"JPN","德国":"DEU","印度":"IND","英国":"GBR","法国":"FRA","巴西":"BRA","加拿大":"CAN","韩国":"KOR","俄罗斯":"RUS","澳大利亚":"AUS","意大利":"ITA"}
    for spec in wdi_catalog():
        if name not in {clean_name(spec["name"]),clean_name(spec["code"])}:
            continue
        series=load_wdi(spec["code"])
        if not series:
            break
        iso=aliases.get(claim.region,claim.region.upper())
        if iso not in series["countries"]:
            iso=next((key for key,value in series["countries"].items() if value.casefold()==claim.region.casefold()),"")
        rows=[x for x in series["observations"] if x[0]==iso and x[1]==year[1]]
        if len(rows)!=1:
            break
        _,period,value=rows[0]
        record={"id":f"WDI-{spec['code']}-{iso}-{period}","indicator":spec["name"],"scope":spec["scope"],
                "value":str(value),"unit":spec["unit"],"published":series["publication_date"],
                "title":series["name"],"publisher":"世界银行", "url":series["url"],
                "version":series["version"],"verified":series["retrieved"],
                "evidence":f"WDI {spec['code']} | {series['countries'][iso]} | {period} | {value} {spec['unit']} | {series['definition']}"}
        source=as_source(record)
        if not scope_safe(claim,record):
            return LocalMatch(None,"国际资料库同名候选的口径不完全一致，转官方检索。",source)
        if series["version"]=="未公开更新时间" or series["version"] not in context or any(w in context for w in DYNAMIC):
            return LocalMatch(None,"WDI 历史快照命中；未明确版本，需联网确认。",source)
        return conclusion(claim,record,source)
    return LocalMatch(None,"本地未命中，转官方白名单检索。")
