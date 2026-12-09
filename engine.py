import re
import unicodedata
from dataclasses import asdict
from decimal import Decimal, InvalidOperation

from providers import ProviderError, public_url, publisher
from schema import Block, Claim, Result

UNITS = {
    "万亿元": ("元", 10**12), "亿元": ("元", 10**8), "万元": ("元", 10**4), "元": ("元", 1),
    "亿人": ("人", 10**8), "万人": ("人", 10**4), "人": ("人", 1),
    "亿吨": ("吨", 10**8), "万吨": ("吨", 10**4), "吨": ("吨", 1),
    "%": ("%", 1), "百分点": ("百分点", 1),
}
KINDS = {"政策", "统计", "事件", "引用", "其他"}
FIELDS = ("period", "region", "value", "unit", "scope", "field")


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def numeric(value, unit):
    try:
        number = Decimal(normalize(value).replace(",", "").replace("−", "-"))
        if not number.is_finite() or abs(number) > Decimal(10**20):
            return None
        unit = normalize(unit)
        base, factor = UNITS.get(unit, (unit, 1))
        return base, number * factor
    except InvalidOperation:
        return None


def contains_number(value, text):
    value = normalize(value).replace(",", "").replace("−", "-")
    content = normalize(text).replace(",", "").replace("−", "-")
    return bool(re.search(r"(?<![\d.\-+])" + re.escape(value) + r"(?![\d.])", content))


def claims_from(raw, blocks, limit):
    if not isinstance(raw, dict) or not isinstance(raw.get("claims"), list):
        raise ProviderError("事实提取结果缺少 claims 列表。")
    output, known, used = [], {block.id: block for block in blocks}, set()
    for item in raw["claims"]:
        if not isinstance(item, dict) or any(not isinstance(item.get(field, ""), str)
                for field in ("block_id", "quote", "kind", "grade", "subject", *FIELDS)):
            raise ProviderError("事实提取结果的字段类型有误。")
        block = known.get(item.get("block_id"))
        quote, kind = item.get("quote", "").strip(), item.get("kind")
        grade, subject = item.get("grade"), item.get("subject", "").strip()
        if not block or not quote or quote not in block.text or kind not in KINDS or grade not in {"A", "B", "C", "D"}:
            raise ProviderError("提取内容无法回到原文，或分类无效。")
        value = item.get("value", "")
        if kind == "统计" and grade in {"A", "B"} and value and not contains_number(value, quote):
            raise ProviderError("提取的统计数值无法在原文找到。")
        claim = Claim(block, quote, kind, grade, subject, **{key: item.get(key, "").strip() for key in FIELDS})
        if claim not in used:
            used.add(claim)
            output.append(claim)
    return output[:limit], len(output) > limit


SUBJECT_ALIASES = {
    "粮食产量": ("粮食总产量", "粮食总产", "粮食（万吨）"),
    "粮食总产量": ("粮食产量", "粮食（万吨）"),
    "工业增加值": ("规模以上工业增加值", "规上工业增加值"),
    "国内生产总值": ("GDP",),
}


def queries(claim):
    if claim.kind == "统计":
        local = next((domains for region, domains in {
            "广东": ("stats.gd.gov.cn",), "北京": ("tjj.beijing.gov.cn",), "上海": ("tjj.sh.gov.cn",),
        }.items() if region in claim.region), ())
        domains = local + ("stats.gov.cn", "gov.cn")
    else:
        domains = ("gov.cn", "ndrc.gov.cn", "mof.gov.cn") if claim.kind == "政策" else ()
    base = " ".join(filter(None, (claim.subject, claim.period, claim.region)))
    if not base:
        base = claim.quote[:72]
    alias = SUBJECT_ALIASES.get(claim.subject, ())
    alternative = " ".join(filter(None, (alias[0] if alias else claim.subject, claim.period)))
    scoped = " ".join(filter(None, (base, claim.scope)))
    return dict.fromkeys((query, sites) for query, sites in (
        (base, domains), (alternative, domains), (scoped or base, ()), (alternative, ())
    ) if query)


def topic_match(source, claim):
    terms = (claim.subject, *SUBJECT_ALIASES.get(claim.subject, ()))
    text = normalize(source.text)
    return any(term and normalize(term) in text for term in terms)


def official_statistic(claim, source):
    # High-confidence patterns for explicit nationwide annual statistics.
    # Match the released value or qualification, never a stored answer.
    if (claim.kind != "统计" or publisher(source.url) != "国家统计局"
            or claim.region not in {"全国", "中国", "我国"}):
        return None
    year = re.fullmatch(r"(20[0-9]{2})年?", claim.period)
    if not year:
        return None
    source_text = re.sub(r"\s+", "", source.text)
    year_title = year[1] + r"年(?:全年|国民经济|经济运行|主要统计|年度|[0-9]+月份及全年)"
    if not re.match(r"[^0-9]{0,80}" + year[1] + "年", normalize(source.title)) and not (
        re.match(r"[^0-9]{0,130}" + year[1] + "年", source_text)
        or re.search(year_title, source_text[:500])
    ):
        return None
    quote = normalize(claim.quote)
    pattern = None
    relation = ""
    if (normalize(claim.subject) in {"粮食", "粮食产量", "粮食总产量", "粮食总产"}
            and not any(w in quote for w in ("夏粮", "秋粮", "同比", "增速", "早稻", "冬小麦",
                                             "播种", "人均", "进口", "出口", "库存", "增产", "节粮", "预测"))
            and claim.unit in {"万吨", "亿吨", "吨"}):
        pattern = r"(?:全年)?全国粮食(?:总)?产量(?:为|达|达到)?(?P<value>[\d,.]+)(?P<unit>亿吨|万吨|吨)"
        relation = "same"
    if ("工业增加值" in claim.subject and any(w in quote for w in ("全口径", "全行业", "全部工业"))
            and claim.unit in {"%", "％"}):
        pattern = r"全年(?:全国)?规模以上工业增加值(?:比上年|同比)?增长[\d.]+[%％]"
        relation = "scope"
    if not pattern:
        return None
    match = re.search(pattern, source_text)
    if match and not any(other in source_text[max(0, match.start()-15):match.start()]
                         for other in (str(int(year[1])-1) + "年", str(int(year[1])+1) + "年")):
        return decide(claim, source, {"relation": relation, "quote": match[0], **match.groupdict()})
    return None


def excerpt(text, claim):
    if len(text) <= 18000:
        return text
    terms = [term for term in (claim.subject, *SUBJECT_ALIASES.get(claim.subject, ()), claim.period, claim.region) if term]
    lines = text.splitlines()
    indices = sorted(range(len(lines)), key=lambda index: -sum(term in lines[index] for term in terms))[:20]
    selected = set(range(min(24, len(lines))))
    for index in indices:
        selected.update(range(max(0, index - 4), min(len(lines), index + 8)))
    return "\n".join(lines[index] for index in sorted(selected))[:18000]



def exact_evidence(quote, text):
    if not isinstance(quote, str) or not quote.strip() or len(quote) > 1600:
        return ""
    if quote in text:
        return quote
    compact, offsets = [], []
    for offset, char in enumerate(text):
        if not char.isspace():
            for normalized in normalize(char):
                compact.append(normalized)
                offsets.append(offset)
    needle = normalize(quote)
    start = "".join(compact).find(needle)
    if not needle or start < 0:
        return ""
    return text[offsets[start]:offsets[start + len(needle) - 1] + 1]

def decide(claim, source, response):
    if not isinstance(response, dict) or not public_url(source.url):
        return None
    quote, relation = exact_evidence(response.get("quote"), source.text), response.get("relation")
    if not quote or (not publisher(source.url) and response.get("primary") is not True):
        return None
    evidence = quote
    if relation == "outdated" and any(word in claim.quote for word in ("最新", "现行", "仍然", "仍有效", "目前", "现有效")):
        return Result(claim, "信息过时", "官方来源有明确的更新或效力变化。", "按证据注明适用时间或版本。", source, evidence)
    if relation == "scope" and claim.kind == "统计":
        return Result(claim, "口径不一致", "来源与主张所用统计口径不同。", "注明定义和统计范围后再比较。", source, evidence)
    if claim.kind == "政策" and relation in {"supports", "contradicts"}:
        if not claim.field or not claim.value:
            return None
        if claim.field in {"名称", "机构", "文号", "成文日期", "发布日期"}:
            match = normalize(claim.value) in normalize(quote)
            if (relation == "supports") != match:
                return None
        if relation == "supports":
            return Result(claim, "证据支持", "政策原文支持该主张。", "补充官方原文链接。", source, evidence)
        return Result(claim, "与证据不符", "同一政策的对应字段与原文不符。", "按官方原文修改。", source, evidence)
    if claim.kind not in {"政策", "统计"} and relation in {"supports", "contradicts"}:
        if relation == "supports":
            return Result(claim, "证据支持", "发布方原文支持这项公开信息。", "附上原文链接供复核。", source, evidence)
        return Result(claim, "与证据不符", "发布方原文对同一事实给出了不同说法。", "按发布方原文修改。", source, evidence)
    if claim.kind != "统计" or relation != "same" or not all((claim.period, claim.unit, claim.value)):
        return None
    value, unit = response.get("value"), response.get("unit")
    if not isinstance(value, str) or not isinstance(unit, str) or not value or not unit:
        return None
    if not contains_number(value, quote) or normalize(unit) not in normalize(quote):
        return None
    actual, stated = numeric(value, unit), numeric(claim.value, claim.unit)
    if not actual or not stated or actual[0] != stated[0]:
        return None
    if actual[1] == stated[1]:
        return Result(claim, "证据支持", "统一单位后，数值与可核验来源相同。", "注明口径并补充来源链接。", source, evidence)
    if any(word in claim.quote for word in ("约", "大致", "左右", "近")):
        return None
    return Result(claim, "与证据不符", f"同口径来源数值为 {value}{unit}。", f"复核后修改为 {value}{unit}。", source, evidence)


def verify(claim, provider, source_cache=None):
    if claim.grade == "D":
        return Result(claim, "非事实性判断", "预测或观点", "标注其性质，并由作者复核。")
    if source_cache is None:
        source_cache = {}
    payload = asdict(claim)
    payload.pop("block")
    tried, possible = set(), None
    error = ""

    def assess(source, model=True):
        nonlocal possible
        key = (source.url, source.text)
        if key in tried:
            return None
        result = official_statistic(claim, source) if publisher(source.url) else None
        if model and not result:
            result = decide(claim, source, provider.compare({"claim": payload, "source": excerpt(source.text, claim)}))
        if model or result:
            tried.add(key)
        if result and result.verdict == "口径不一致":
            possible = possible or result
            return None
        return result

    try:
        cached = [source for source in source_cache.values() if source]
        for source in cached:
            result = assess(source, model=False)
            if result:
                return result
        if possible:
            return possible
        for source in [source for source in cached if topic_match(source, claim)][:2]:
            result = assess(source)
            if result:
                return result
        for query, domains in queries(claim):
            checked, attempted = 0, 0
            for item in provider.search(query, domains):
                if not isinstance(item, dict) or not public_url(item.get("url")):
                    continue
                url = public_url(item["url"])
                cache_key = (url, item.get("text", "") if isinstance(item.get("text"), str) else "")
                if cache_key not in source_cache:
                    attempted += 1
                    source_cache[cache_key] = provider.fetch(item)
                source = source_cache[cache_key]
                if source and (source.url, source.text) not in tried:
                    checked += 1
                    result = assess(source)
                    if result:
                        return result
                if checked >= 3 or attempted >= 6:
                    break
            if possible:
                return possible
    except ProviderError as exc:
        error = str(exc)
    if possible:
        return possible
    return Result(claim, "证据不足", error or "本次公开检索未取得能核实这项主张的可读原文。",
                  "补充指标口径、出处或可访问原文后复核。")


def extraction_batches(blocks):
    batch, size = [], 0
    for block in blocks:
        for offset in range(0, len(block.text), 3800):
            text = block.text[offset:offset + 4000]
            if size + len(text) > 6200:
                yield batch
                batch, size = [], 0
            batch.append(Block(f"{block.id}:{offset}", block.location, text))
            size += len(text)
    if batch:
        yield batch


def run(blocks, provider, maximum=50, progress=None):
    if progress:
        progress(0, "正在提取事实")
    claims, seen, truncated = [], set(), False
    for batch in extraction_batches(blocks):
        payload = {"limit": 45, "blocks": [asdict(block) for block in batch]}
        items, capped = claims_from(provider.extract(payload), batch, 44)
        truncated |= capped
        for item in items:
            signature = (item.block.location, item.quote, item.kind, item.subject, item.value, item.field)
            if signature not in seen:
                seen.add(signature)
                claims.append(item)
    cache, results = {}, []
    truncated |= len(claims) > maximum
    for index, claim in enumerate(claims):
        if index >= maximum and claim.grade != "D":
            results.append(Result(claim, "证据不足", "本次达到单文件核查条数上限，尚未检索该条。",
                                  "拆分文件后继续核查。"))
            continue
        if progress:
            progress(index / len(claims), f"正在核查 {index + 1}/{len(claims)}")
        results.append(verify(claim, provider, cache))
    if progress:
        progress(1, "核查完成")
    return results, truncated
