import re
from dataclasses import asdict, replace
from hashlib import sha256
from urllib.parse import urlsplit

from providers import ProviderError, QuotaExceeded, public_url, publisher
from quantities import (UNITS, NUMBER_TOKEN, NUMBER_PATTERN, normalize, number_surface,
                        numeric, contains_number, source_quantity, quantity as parse_quantity)
from schema import Block, Claim, Result, Source
from official_library import LocalMatch, local_check

KINDS = {"政策", "统计", "事件", "引用", "其他"}
FIELDS = ("period", "region", "value", "unit", "scope", "field", "entity", "category")
CATEGORIES = {"官方统计", "企业登记", "产品参数", "人物履历", "科研获奖", "公开采购", "股权融资", "政策", "其他"}


def extraction_issue(block, quote, kind, subject, reason):
    claim = Claim(block, quote or block.text[:240], kind or "其他", "", subject)
    return Result(claim, "提取待复核", reason, "对照标注位置检查原文、数值和单位。该条未进入联网核查。", stage="extraction")


def category_of(claim):
    if claim.kind == "政策":
        return "政策"
    if claim.category in CATEGORIES and claim.category != "其他":
        return claim.category
    text = claim.subject + claim.quote
    for words, category in (("认缴|融资前|持股|股权|股东|出资", "股权融资"),
                            ("获奖|发明奖|专利奖|银奖|二等奖|一等奖", "科研获奖"),
                            ("信用代码|法定代表|注册|成立日期|成立于", "企业登记"),
                            ("采购|成交|中标|招标", "公开采购"),
                            ("博士|毕业|任职|研究员|教授|学习|入职", "人物履历"),
                            ("波长|波段|功率|激光器|线宽|nm|μm", "产品参数")):
        if re.search(words, text):
            return category
    if claim.kind == "统计" and (claim.region in {"全国", "中国", "我国"} or any(w in text for w in ("生产总值", "工业增加值", "粮食产量", "固定资产投资"))):
        return "官方统计"
    return "其他"


def entity_from(fields, block, quote):
    entity = fields.get("entity", "")
    context = block.text + "\n" + block.context
    if entity and normalize(entity) in normalize(context):
        return entity
    person = re.search(r"\d+(?:\.\d+)+\s+([\u4e00-\u9fff]{2,4})[，,、]", block.context)
    if person:
        return person[1]
    company = re.search(r"[\u4e00-\u9fff]{2,24}(?:有限责任公司|股份有限公司|有限公司)", quote)
    if company:
        return company[0]
    companies = re.findall(r"[\u4e00-\u9fff]{2,24}(?:有限责任公司|股份有限公司|有限公司)", block.context)
    return companies[0] if companies else ""


def quantity_anchor(value, unit, block, anchor):
    parsed = source_quantity(value, unit, anchor, block.text)
    if parsed:
        return anchor, parsed
    # Repair a clipped quote using its own original paragraph, never a value
    # invented by the model or a similarly numbered sentence elsewhere.
    for match in re.finditer(r"[^。！？]+[。！？]?", block.text):
        sentence = match[0]
        parsed = source_quantity(value, unit, sentence, block.text)
        if parsed and normalize(anchor) in normalize(sentence):
            return sentence, parsed
    if len(block.text) <= 1600 and normalize(anchor) in normalize(block.text):
        parsed = source_quantity(value, unit, block.text, block.text)
        if parsed:
            return block.text, parsed
    return anchor, None


def claims_from(raw, blocks, limit):
    if not isinstance(raw, dict) or not isinstance(raw.get("claims"), list):
        raise ProviderError("事实提取结果缺少 claims 列表。")
    output, known, used = [], {block.id: block for block in blocks}, set()
    unlocated = Block("unknown", "原文位置未定位", "")
    for item in raw["claims"]:
        if not isinstance(item, dict):
            output.append(extraction_issue(unlocated, "", "", "", "模型未返回可定位的条目。"))
            continue
        fields = {key: value.strip() for key, value in item.items() if isinstance(value, str)}
        block = known.get(fields.get("block_id"))
        quote, kind = fields.get("quote", ""), fields.get("kind", "")
        grade, subject = fields.get("grade", ""), fields.get("subject", "")
        anchor = exact_evidence(quote, block.text) if block else ""
        if quote and not anchor:
            matches = [(candidate, actual) for candidate in blocks
                       if (actual := exact_evidence(quote, candidate.text))]
            if len(matches) == 1:
                block, anchor = matches[0]
        if not block or not anchor or kind not in KINDS or grade not in {"A", "B", "C", "D"}:
            output.append(extraction_issue(block or unlocated, anchor, kind if kind in KINDS else "", subject,
                                          "模型提取的片段无法逐字对应原文，或分类缺失。"))
            continue
        values = {key: fields.get(key, "") for key in FIELDS}
        values["entity"] = entity_from(fields, block, anchor)
        if kind == "统计" and grade in {"A", "B"}:
            anchor, parsed = quantity_anchor(values["value"], values["unit"], block, anchor)
            if not parsed:
                model_quantity = (values["value"] + " " + values["unit"]).strip()[:60]
                reason = ("未在原文片段中定位到可确认的统计数值和单位。"
                          + (f"模型本次提取为 {model_quantity}。" if model_quantity else "模型未同时提供数值和单位。"))
                output.append(extraction_issue(block, anchor, kind, subject, reason))
                continue
            values["value"], values["unit"] = parsed
        claim = Claim(block, anchor, kind, grade, subject, **values)
        claim = replace(claim, category=category_of(claim))
        if claim not in used:
            used.add(claim)
            output.append(claim)
    return output[:limit], len(output) > limit


def extract_batch(batch, provider):
    payload = {"limit": 45, "blocks": [asdict(block) for block in batch]}
    try:
        extracted, capped = claims_from(provider.extract(payload), batch, 44)
    except QuotaExceeded:
        raise
    except ProviderError as first_error:
        if first_error.code not in {"provider_error", "invalid_model_output"}:
            raise
        try:
            items, capped = claims_from(provider.extract({**payload, "reread": True}), batch, 44)
            if items:
                return items, capped
        except QuotaExceeded:
            raise
        except ProviderError as error:
            if error.code not in {"provider_error", "invalid_model_output"}:
                raise
            reason = f"这段文稿的事实提取重试未完成。{error}"
        else:
            reason = "这段文稿的首次事实提取失败，重读后没有得到可确认的主张。"
        return [extraction_issue(block, "", "", "", reason) for block in batch], False

    issues = [item for item in extracted if isinstance(item, Result)]
    if not issues:
        return extracted, capped
    known_ids = {issue.claim.block.id for issue in issues}
    scope = [block for block in batch if block.id in known_ids] if "unknown" not in known_ids else batch
    try:
        retry_payload = {"limit": 45, "blocks": [asdict(block) for block in scope], "reread": True,
                         "repair": [{"block_id": issue.claim.block.id, "quote": issue.claim.quote,
                                     "subject": issue.claim.subject, "reason": issue.reason} for issue in issues]}
        retried, retry_capped = claims_from(provider.extract(retry_payload), scope, 44)
    except QuotaExceeded:
        return extracted, capped
    except ProviderError:
        return extracted, capped
    recovered = [row for row in retried if isinstance(row, Claim)]
    output = []
    for row in extracted:
        if isinstance(row, Claim):
            output.append(row)
            continue
        original = row.claim
        matches = [claim for claim in recovered if claim.block.id == original.block.id
                   and original.quote and normalize(original.quote) in normalize(claim.quote)
                   and (not original.subject or normalize(original.subject) == normalize(claim.subject))]
        output.append(matches[0] if len(matches) == 1 else row)
    output.extend(recovered)
    return output, capped or retry_capped


SUBJECT_ALIASES = {
    "粮食产量": ("粮食总产量", "粮食总产", "粮食（万吨）"),
    "粮食总产量": ("粮食产量", "粮食（万吨）"),
    "工业增加值": ("规模以上工业增加值", "规上工业增加值"),
    "国内生产总值": ("GDP",),
}


def queries(claim):
    category = category_of(claim)
    if category == "官方统计":
        local = next((sites for region, sites in {
            "广东": ("stats.gd.gov.cn",), "北京": ("tjj.beijing.gov.cn",), "上海": ("tjj.sh.gov.cn",),
        }.items() if region in claim.region), ())
        domains = local + ("stats.gov.cn", "gov.cn", "pbc.gov.cn", "mof.gov.cn", "safe.gov.cn", "customs.gov.cn", "worldbank.org", "imf.org", "oecd.org", "bea.gov", "bls.gov", "census.gov")
    else:
        domains = {
            "政策": ("gov.cn",), "科研获奖": ("gov.cn", "edu.cn", "ac.cn"),
            "人物履历": ("edu.cn", "ac.cn"), "公开采购": ("gov.cn", "ac.cn", "edu.cn"),
        }.get(category, ())
    subject = claim.subject or claim.quote[:72]
    entity = claim.entity if claim.entity and normalize(claim.entity) not in normalize(subject) else ""
    base = " ".join(filter(None, (entity, subject, claim.period, claim.region)))
    alias = SUBJECT_ALIASES.get(claim.subject, ())
    alternate = " ".join(filter(None, (entity, alias[0] if alias else subject, claim.period, claim.scope)))
    original = " ".join(filter(None, (entity, claim.quote[:100])))
    # Company parameters and ownership start on the open web, never at a
    # national statistics bureau just because their value is numeric.
    return dict.fromkeys((query, sites) for query, sites in (
        (base, domains), (alternate, ()), (base, ()), (original, ())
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

def identity_matches(claim, source, quote):
    category = category_of(claim)
    if category == "官方统计" or claim.kind == "政策":
        return True
    identity = normalize(source.title + "\n" + quote)
    if claim.entity and normalize(claim.entity) not in identity:
        return False
    projects = re.findall(r'[“"]([^”"]{8,100})[”"]', claim.quote)
    named_projects = [project for project in projects if normalize(project) in normalize(claim.subject)]
    projects = named_projects or projects
    if projects and not all(normalize(project) in identity for project in projects):
        return False
    if claim.entity or projects:
        return True
    return len(claim.subject) >= 6 and normalize(claim.subject) in identity


def registry_source(source):
    host = urlsplit(source.url).hostname or ""
    registries = ("qcc.com", "tianyancha.com", "shuidi.cn", "qixin.com", "aiqicha.baidu.com")
    return any(host == domain or host.endswith("." + domain) for domain in registries)


def source_is_primary(source, response):
    host = urlsplit(source.url).hostname or ""
    secondary = ("qcc.com", "tianyancha.com", "shuidi.cn", "qixin.com",
                 "baike.baidu.com", "aiqicha.baidu.com", "zhihu.com")
    if any(host == domain or host.endswith("." + domain) for domain in secondary):
        return False
    return bool(publisher(source.url)) and response.get("primary") is not False


def conditions_match(claim, source, quote, response):
    if any(response.get(flag) is False for flag in ("entity_match", "time_match", "field_match")):
        return False
    context = number_surface(source.title + "\n" + quote)
    years = re.findall(r"(?:19|20)\d{2}", claim.period)
    if years and any(year not in context for year in years):
        return False
    if category_of(claim) == "股权融资":
        for marker in ("融资前", "融资后", "认缴", "实缴"):
            if marker in claim.scope + claim.quote and marker not in context:
                return False
    bands = re.findall(r"\d+(?:\.\d+)?\s*μm", number_surface(claim.scope))
    if not bands:
        quoted = set(re.findall(r"\d+(?:\.\d+)?\s*μm", number_surface(claim.quote)))
        bands = list(quoted) if len(quoted) == 1 else []
    if bands and not all(normalize(band) in normalize(context) for band in bands):
        return False
    return True


def decide(claim, source, response):
    if not isinstance(response, dict) or not public_url(source.url):
        return None
    quote = exact_evidence(response.get("quote"), source.text)
    relation = response.get("relation")
    if not quote or not identity_matches(claim, source, quote):
        return None
    primary = source_is_primary(source, response)
    if not primary:
        return None

    def matched(verdict, reason, suggestion):
        return Result(claim, verdict, reason, suggestion, source, quote, stage="comparison")

    if relation == "scope" and claim.kind == "统计":
        if not primary or response.get("entity_match") is False or not topic_match(source,claim):
            return None
        return Result(claim, "口径不一致", "原始来源涉及同一事项，但产品、统计范围或融资时点不同。",
                      "保留来源，按相同口径继续核实。", source, quote, stage="comparison")
    if not conditions_match(claim, source, quote, response):
        return None
    if relation == "partial":
        if not primary:
            return None
        return Result(claim, "证据不足", "原始来源仅支持主张的一部分，尚不能确认全部条件。",
                      "对照证据中已确认的字段，补齐其余原始材料。", source, quote, stage="comparison")
    if relation == "outdated" and any(word in claim.quote for word in ("最新", "现行", "仍然", "仍有效", "目前", "现有效")):
        return matched("信息过时", "官方来源有明确的更新或效力变化。", "注明适用时间或版本。")
    if claim.kind == "政策" and relation in {"supports", "contradicts"}:
        if not claim.field or not claim.value:
            return None
        if claim.field in {"名称", "机构", "文号", "成文日期", "发布日期"}:
            match = normalize(claim.value) in normalize(quote)
            if (relation == "supports") != match:
                return None
        return matched("证据支持" if relation == "supports" else "与证据不符",
                       "政策对应字段已与原文核对。", "注明政策原文和适用版本。")
    if claim.kind not in {"政策", "统计"} and relation in {"supports", "contradicts"}:
        return matched("证据支持" if relation == "supports" else "与证据不符",
                       "原始发布方对同一主体、字段和事件给出了对应原文。", "附上原文链接供复核。")
    if claim.kind != "统计" or relation != "same" or not all((claim.unit, claim.value)):
        return None
    if category_of(claim) == "官方统计" and not claim.period:
        return None
    value, unit = response.get("value"), response.get("unit")
    if not isinstance(value, str) or not isinstance(unit, str):
        return None
    actual_surface = source_quantity(value, unit, quote, source.text)
    if not actual_surface:
        return None
    actual = parse_quantity(*actual_surface)
    stated = parse_quantity(claim.value, claim.unit)
    if not actual or not stated or actual[1] != stated[1]:
        return None
    if actual == stated:
        return matched("证据支持", "同一主体与口径下，数值、范围或枚举与原始来源一致。", "注明产品型号或时点并附上原文。")
    if actual[0] != stated[0]:
        if not primary:
            return None
        return Result(claim, "证据不足", "来源给出的数量结构与主张不同，不能用单值代替完整范围或列表。",
                      "核对全部端点、波长或产品配置。", source, quote, stage="comparison")
    if re.search(r"(?:约|大致|近)\s*\d|\d\s*左右", claim.quote):
        return None
    return matched("与证据不符", f"同口径原文为 {actual_surface[0]}{actual_surface[1]}。", "对照证据核对后修改。")


class EvidenceSession:
    """One bounded retrieval session shared by every claim in a document."""
    def __init__(self, provider):
        self.provider = provider
        self.sources = {}
        self.searches = {}
        self.comparisons = {}
        self.stopped = None

    def search(self, query, domains):
        key = (re.sub(r"\s+", " ", query).strip(), tuple(domains))
        if key not in self.searches:
            self.searches[key] = self.provider.search(query, domains)
        return self.searches[key]

    def fetch(self, item):
        url = public_url(item.get("url", ""))
        if url not in self.sources or (self.sources[url] is None and item.get("content")):
            self.sources[url] = self.provider.fetch(item)
        return self.sources[url]

    def compare(self, claim, source):
        identity = tuple(getattr(claim, field) for field in ("kind", "subject", "quote", *FIELDS))
        key = (identity, source.url, sha256(source.text.encode()).hexdigest())
        if key not in self.comparisons:
            payload = asdict(claim)
            payload.pop("block")
            self.comparisons[key] = self.provider.compare({
                "claim": payload,
                "source": {"url": source.url, "title": source.title, "publisher": source.publisher,
                           "date": source.date, "method": source.method, "text": excerpt(source.text, claim)}
            })
        return self.comparisons[key]


def relevance(source, claim):
    text = normalize(source.title + "\n" + source.text)
    entity_match = bool(claim.entity and normalize(claim.entity) in text)
    subject_match = any(term and normalize(term) in text for term in (claim.subject, *SUBJECT_ALIASES.get(claim.subject, ())))
    if not entity_match and not subject_match:
        return 0
    score = 4 * entity_match + 3 * subject_match
    score += sum(term in text for term in (claim.period, claim.field) if term)
    return score


def related_excerpt(source, claim):
    terms = [term for term in (claim.entity, claim.subject, claim.value, claim.field) if term]
    lines = source.text.splitlines()
    best = max(range(len(lines)), key=lambda i: sum(normalize(term) in normalize(lines[i]) for term in terms), default=0)
    return "\n".join(lines[max(0, best - 1):best + 4])[:1200]


def related_links(source, claim):
    terms = [claim.subject, claim.field, claim.entity]
    if claim.unit == "nm":
        terms.extend(re.findall(r"\d+(?:\.\d+)?", claim.value))
    category = category_of(claim)
    terms.extend({"产品参数": ("产品", "product", "频率转换", "激光器"),
                  "企业登记": ("公司简介", "关于我们", "about", "历程"),
                  "人物履历": ("个人简介", "教育", "经历", "团队"),
                  "科研获奖": ("获奖", "奖项", "成果")}.get(category, ()))
    ranked = sorted(source.links, key=lambda item: -sum(normalize(term) in normalize(item[1]) for term in terms if term))
    return [{"url": url, "title": label} for url, label in ranked
            if any(normalize(term) in normalize(label) for term in terms if term)][:2]


def match_local(claim):
    try:
        return local_check(claim)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return LocalMatch(None, "本地数据库读取异常，已转联网检索；请管理员核对资料文件。")


def verify(claim, provider, source_cache=None, local=None, step=None):
    if claim.grade == "C":
        return Result(claim, "未进入核查", "二手测算或衍生估算，不进入自动检索。", "由作者补充测算方法及原始输入。", stage="classification")
    if claim.grade == "D":
        return Result(claim, "非事实性判断", "预测或观点", "标注其性质，并由作者复核。", stage="classification")
    if isinstance(source_cache, EvidenceSession):
        session = source_cache
    elif isinstance(source_cache, dict):
        session = source_cache.setdefault("__session__", EvidenceSession(provider))
    else:
        session = EvidenceSession(provider)
    local = local if local is not None else match_local(claim)
    if local.result:
        return local.result
    trace, candidates, leads, tried = [f"本地资料库｜{local.candidate.dataset_id if local.candidate else '未直接命中'}｜{local.message}"], {}, {}, set()
    if local.candidate:
        candidates["local:"+local.candidate.dataset_id] = local.candidate
    if session.stopped:
        return Result(claim, "未完成核查", str(session.stopped), "恢复调用后继续。", stage=session.stopped.stage,
                      trace=tuple(trace), candidates=tuple(candidates.values()))
    possible, comparisons, fetches, hits, unreadable = None, 0, 0, 0, 0
    if step:
        step("官方检索")

    def finish(result):
        retained = dict(leads)
        retained.update(candidates)
        return replace(result, trace=tuple(trace), candidates=tuple(retained.values())[:12])

    def assess(source):
        nonlocal possible, comparisons
        if not source or source.url in tried:
            return None
        tried.add(source.url)
        candidates[source.url] = source
        trace.append(f"读取成功｜{source.url}｜{source.method}")
        if not source_is_primary(source, {}):
            trace.append(f"非白名单线索｜{source.url}｜仅供人工复核")
            return None
        if step:
            step("证据判定")
        direct = official_statistic(claim, source)
        if direct:
            return direct
        if relevance(source, claim) == 0:
            trace.append(f"来源筛选｜{source.url}｜页面未出现当前主体或指标，继续查找")
            return None
        if comparisons >= 8:
            return None
        comparisons += 1
        response = session.compare(claim, source)
        result = decide(claim, source, response)
        trace.append(f"证据比较｜{source.url}｜{result.verdict if result else '主体、字段、时期或原文未完全匹配'}")
        if result and result.verdict in {"证据不足", "口径不一致"}:
            priority = {"证据不足": 0, "口径不一致": 1}
            if possible is None or priority[result.verdict] > priority[possible.verdict]:
                possible = result
            return None
        return result

    try:
        cached = sorted((source for source in session.sources.values() if source and source.method != "local_official" and relevance(source, claim) > 0),
                        key=lambda source: -relevance(source, claim))
        for source in cached[:3]:
            result = assess(source)
            if result:
                return finish(result)
        for query, domains in queries(claim):
            query_comparisons = comparisons
            trace.append(f"检索｜{query}｜{'、'.join(domains) or '不限域名'}")
            if step:
                step("官方检索")
            items = session.search(query, domains)
            valid = [item for item in items if isinstance(item, dict) and public_url(item.get("url", ""))]
            hits += len(valid)
            # Prefer primary institutions and pages naming the actual entity;
            # secondary results are retained as leads, not promoted to proof.
            valid.sort(key=lambda item: -(2 * bool(publisher(item["url"])) +
                       bool(claim.entity and claim.entity in str(item.get("title", "")))))
            for item in valid[:6]:
                if fetches >= 12 or comparisons >= 8 or comparisons - query_comparisons >= 3:
                    break
                if item["url"] in tried or (item["url"] in leads and not item.get("content")):
                    continue
                leads[item["url"]] = Source(item["url"], str(item.get("title") or item["url"]),
                                            publisher(item["url"]) or urlsplit(item["url"]).hostname,
                                            str(item.get("date") or ""), "", "unreadable")
                if not publisher(item["url"]):
                    trace.append(f"非白名单线索｜{item['url']}｜不作最终证据")
                    continue
                source = session.fetch(item)
                fetches += 1
                if not source:
                    unreadable += 1
                    detail = getattr(provider, "fetch_errors", {}).get(item["url"], "未读取到正文")
                    trace.append(f"读取失败｜{item['url']}｜{detail}")
                    continue
                result = assess(source)
                if result:
                    return finish(result)
                # Follow concrete links exposed by a verified page, including
                # company product directories, instead of repeating searches.
                if source_is_primary(source, {"primary": bool(claim.entity and normalize(claim.entity) in normalize(source.title))}):
                    for linked in related_links(source, claim):
                        if fetches >= 12 or comparisons >= 8 or comparisons - query_comparisons >= 3:
                            break
                        linked_source = session.fetch(linked)
                        fetches += 1
                        if linked_source:
                            result = assess(linked_source)
                            if result:
                                return finish(result)
            if comparisons >= 8 or fetches >= 12:
                break
    except QuotaExceeded as exc:
        session.stopped = exc
        trace.append("执行中断｜每日调用额度已用完")
        source = max(candidates.values(), key=lambda s: relevance(s, claim), default=None)
        return finish(Result(claim, "未完成核查", str(exc), "次日继续，或由管理员调整网站额度。",
                             source, related_excerpt(source, claim) if source else "", stage="quota"))
    except ProviderError as exc:
        if exc.code in {"http_401", "http_402"}:
            session.stopped = exc
        trace.append(f"执行失败｜{exc.stage}｜{exc.code}｜{exc}")
        source = max(candidates.values(), key=lambda s: relevance(s, claim), default=None)
        return finish(Result(claim, "未完成核查", str(exc), "恢复接口或账户后继续；已有来源保留供复核。",
                             source, related_excerpt(source, claim) if source else "", stage=exc.stage))
    if possible:
        return finish(possible)
    source = max((s for s in candidates.values() if s.method != "local_official"), key=lambda s: relevance(s, claim), default=None)
    if unreadable:
        lead = next((s for s in leads.values() if publisher(s.url) and s.url not in tried), None)
        return finish(Result(claim, "来源读取失败", "官方候选链接读取失败，无法完成核查。", "恢复来源访问后继续。", lead, stage="fetch"))
    if source:
        verdict = "证据不足"
        return finish(Result(claim, verdict, "已读取相关页面，但原文尚未完整确认同一主体、字段、时点和口径。",
                             "查看已保留的相关原文和链接；必要时补充对应版本的原始材料。",
                             source, related_excerpt(source, claim), stage="comparison"))
    if hits:
        return finish(Result(claim, "证据不足", "检索仅获得非白名单或未能证明事实的线索。","请补充官方原始资料。",stage="search"))
    return finish(Result(claim, "证据不足", "本次检索未返回可用候选来源。",
                         "补充发布机构、官网入口、明确时点或原始材料。", stage="search"))


def extraction_batches(blocks):
    batch, size = [], 0
    for block in blocks:
        for offset in range(0, len(block.text), 3800):
            text = block.text[offset:offset + 4000]
            if size + len(text) > 6200:
                yield batch
                batch, size = [], 0
            batch.append(Block(f"{block.id}:{offset}", block.location, text, block.context))
            size += len(text)
    if batch:
        yield batch


def run(blocks, provider, maximum=80, progress=None):
    if progress:
        progress(0, "正在提取事实")
    items, seen, truncated = [], set(), False
    batches = list(extraction_batches(blocks))
    stopped = None
    for index, batch in enumerate(batches, 1):
        if progress:
            progress(.25 * (index - 1) / len(batches), f"正在提取事实 {index}/{len(batches)}")
        if stopped:
            extracted = [Result(Claim(block, block.text[:1600], "其他", "", ""), "未完成核查",
                                str(stopped), "恢复调用后继续提取和核查。", stage=stopped.stage) for block in batch]
            capped = False
        else:
            try:
                extracted, capped = extract_batch(batch, provider)
            except ProviderError as exc:
                stopped = exc
                extracted = [Result(Claim(block, block.text[:1600], "其他", "", ""), "未完成核查",
                                    str(exc), "恢复调用后继续提取和核查。", stage=exc.stage) for block in batch]
                capped = False
        truncated |= capped
        for entry in extracted:
            item = entry.claim if isinstance(entry, Result) else entry
            issue = entry.reason if isinstance(entry, Result) else ""
            signature = (item.block.location, item.quote, item.kind, item.subject, *(getattr(item, key) for key in FIELDS), issue)
            if signature not in seen:
                seen.add(signature)
                items.append(entry)
    cache, results, checked = EvidenceSession(provider), [], 0
    cache.stopped = stopped
    eligible = [(index,item) for index,item in enumerate(items) if isinstance(item,Claim) and item.grade in {"A","B"}]
    local_results = {}
    if progress:
        progress(.25, f"本地资料库匹配 0/{len(eligible)}")
    for n,(index,item) in enumerate(eligible,1):
        local_results[index] = match_local(item)
        if progress:
            progress(.25 + .25*n/max(1,len(eligible)), f"本地资料库匹配 {n}/{len(eligible)}")
    misses=sum(not match.result for match in local_results.values())
    if progress:
        progress(.5, f"本地匹配完成：{len(eligible)-misses} 条直接命中；{misses} 条需官方检索")
    for index,item in enumerate(items):
        if isinstance(item,Result):
            results.append(item)
        elif item.grade in {"A","B"} and checked >= maximum:
            truncated=True
            results.append(Result(item,"未完成核查","已达到单文件核查条数上限。","拆分文件或调整上限后继续。",stage="claim_limit"))
        else:
            if item.grade in {"A","B"}:
                checked+=1
            def notify(stage):
                if progress:
                    progress(.5+.5*index/max(1,len(items)), f"{stage} · 已处理 {index}/{len(items)} 条")
            results.append(verify(item,provider,cache,local_results.get(index),notify))
        if progress:
            progress(.5+.5*(index+1)/max(1,len(items)), f"已处理 {index+1}/{len(items)} 条")
    if progress:
        progress(1, "证据判定完成")
    return results,truncated


def resume(results, provider, maximum=80, progress=None):
    """Continue interrupted work without re-extracting completed facts."""
    pending = {"未完成核查", "来源读取失败", "提取待复核"}
    session = EvidenceSession(provider)
    for result in results:
        for source in (*result.candidates, *((result.source,) if result.source else ())):
            if source.text and source.method != "local_official":
                session.sources[source.url] = source
    output, checked = [], 0
    for index, result in enumerate(results):
        if result.verdict not in pending:
            output.append(result)
        elif session.stopped or checked >= maximum:
            reason = str(session.stopped) if session.stopped else "本次达到继续核查条数上限。"
            stage = session.stopped.stage if session.stopped else "claim_limit"
            output.append(replace(result, verdict="未完成核查", reason=reason, stage=stage))
        elif result.claim.grade in {"A", "B", "C", "D"}:
            checked += 1
            output.append(verify(result.claim, provider, session))
        else:
            recovered, _ = run([result.claim.block], provider, maximum=max(1, maximum - checked))
            checked += len(recovered)
            output.extend(recovered)
            interrupted = next((item for item in recovered if item.verdict == "未完成核查" and item.stage != "claim_limit"), None)
            if interrupted:
                session.stopped = QuotaExceeded() if interrupted.stage == "quota" else ProviderError(interrupted.reason, stage=interrupted.stage)
        if progress:
            progress((index + 1) / max(1, len(results)), f"继续核查 {index + 1}/{len(results)}")
    return output
