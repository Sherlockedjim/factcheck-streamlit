import re
import unicodedata
from dataclasses import asdict
from decimal import Decimal, InvalidOperation

from providers import ProviderError, publisher
from schema import Claim, Result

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
        if kind not in {"统计", "政策"} and grade in {"A", "B"}:
            grade = "C"
        value = item.get("value", "")
        if kind == "统计" and grade in {"A", "B"} and value and not contains_number(value, quote):
            raise ProviderError("提取的统计数值无法在原文找到。")
        claim = Claim(block, quote, kind, grade, subject, **{key: item.get(key, "").strip() for key in FIELDS})
        if claim not in used:
            used.add(claim)
            output.append(claim)
    return output[:limit], len(output) > limit


def candidates(claim, provider):
    if claim.kind == "统计":
        local = next((domains for region, domains in {
            "广东": ("stats.gd.gov.cn",), "北京": ("tjj.beijing.gov.cn",), "上海": ("tjj.sh.gov.cn",),
        }.items() if region in claim.region), ())
        domains = local + ("stats.gov.cn", "gov.cn")
    else:
        domains = ("gov.cn", "ndrc.gov.cn", "mof.gov.cn", "miit.gov.cn", "mee.gov.cn")
    keywords = " ".join(filter(None, (claim.subject, claim.period, claim.region, claim.scope)))
    if not keywords:
        return
    seen = set()
    for item in provider.search(keywords, domains):
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        url = item["url"]
        if url in seen or not publisher(url):
            continue
        seen.add(url)
        source = provider.fetch(item)
        if source and publisher(source.url):
            yield source
        if len(seen) >= 2:
            break


def excerpt(text, claim):
    if len(text) <= 13000:
        return text
    terms = [term for term in (claim.subject, claim.period, claim.region, claim.scope) if term]
    lines = text.splitlines()
    indices = sorted(range(len(lines)), key=lambda index: -sum(term in lines[index] for term in terms))[:8]
    selected = set(range(min(15, len(lines))))
    for index in indices:
        selected.update(range(max(0, index - 3), min(len(lines), index + 4)))
    return "\n".join(lines[index] for index in sorted(selected))[:13000]


def decide(claim, source, response):
    if not isinstance(response, dict):
        return None
    quote, relation = response.get("quote"), response.get("relation")
    if not isinstance(quote, str) or not quote.strip() or len(quote) > 1600 or quote not in source.text:
        return None
    evidence = quote
    if relation == "outdated" and any(word in claim.quote for word in ("最新", "现行", "仍然", "仍有效", "目前", "现有效")):
        return Result(claim, "信息过时", "官方来源有明确的更新或效力变化。", "按证据注明适用时间或版本。", source, evidence)
    if relation == "scope":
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
    if claim.kind != "统计" or relation != "same" or not all((claim.period, claim.region, claim.unit, claim.value)):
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
        return Result(claim, "证据支持", "统一单位后，数值与官方来源相同。", "注明口径并补充官方链接。", source, evidence)
    if any(word in claim.quote for word in ("约", "大致", "左右", "近")):
        return None
    return Result(claim, "与证据不符", f"同口径官方数值为 {value}{unit}。", f"复核后修改为 {value}{unit}。", source, evidence)


def verify(claim, provider):
    if claim.grade in {"C", "D"}:
        return Result(claim, "非事实性判断" if claim.grade == "D" else "证据不足",
                      "预测或观点" if claim.grade == "D" else "二手测算或超出官方政策与统计核查范围",
                      "标注其性质，并由作者复核。")
    results = []
    error = ""
    try:
        for source in candidates(claim, provider):
            payload = asdict(claim)
            payload.pop("block")
            result = decide(claim, source, provider.compare({"claim": payload, "source": excerpt(source.text, claim)}))
            if result:
                results.append(result)
    except ProviderError as exc:
        error = str(exc)
    decisive = [item for item in results if item.verdict != "口径不一致"] or results
    if decisive and len({item.verdict for item in decisive}) == 1:
        return decisive[0]
    if decisive:
        error = "官方证据指向不同结论，需要核对版本或口径。"
    return Result(claim, "证据不足", error or "未找到能匹配指标、时期、地区和口径的可读官方原文。",
                  "补充统计定义或政策文号后复核。")


def run(blocks, provider, maximum=12, progress=None):
    if progress:
        progress(0, "正在提取事实")
    payload = {"limit": maximum + 1, "blocks": [asdict(block) for block in blocks]}
    claims, truncated = claims_from(provider.extract(payload), blocks, maximum)
    results = []
    for index, claim in enumerate(claims):
        if progress:
            progress(index / len(claims), f"正在核查 {index + 1}/{len(claims)}")
        results.append(verify(claim, provider))
    if progress:
        progress(1, "核查完成")
    return results, truncated
