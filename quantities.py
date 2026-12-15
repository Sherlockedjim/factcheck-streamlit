"""Validate quantities against original text without flattening ranges or lists."""
import re
import unicodedata
from decimal import Decimal, InvalidOperation

UNITS = {
    "万亿元": ("元", 10**12), "亿元": ("元", 10**8), "万元": ("元", 10**4), "元": ("元", 1),
    "万亿美元": ("美元", 10**12), "亿美元": ("美元", 10**8), "万美元": ("美元", 10**4), "美元": ("美元", 1),
    "万辆": ("辆", 10**4), "辆": ("辆", 1), "万户": ("户", 10**4), "户": ("户", 1),
    "‰": ("‰", 1), "元/美元": ("元/美元", 1), "万公顷": ("公顷",10**4), "公顷": ("公顷",1),
    "亿人": ("人", 10**8), "万人": ("人", 10**4), "人": ("人", 1),
    "亿吨": ("吨", 10**8), "万吨": ("吨", 10**4), "吨": ("吨", 1),
    "%": ("%", 1), "百分点": ("百分点", 1),
    "万千瓦": ("千瓦", 10**4), "亿千瓦": ("千瓦", 10**8), "千瓦": ("千瓦", 1),
    "万平方米": ("平方米", 10**4), "亿平方米": ("平方米", 10**8), "平方米": ("平方米", 1),
    "W": ("W", 1), "mW": ("W", Decimal("0.001")), "μW": ("W", Decimal("0.000001")),
    "nm": ("nm", 1), "μm": ("nm", 1000), "mm": ("nm", 10**6),
    "Hz": ("Hz", 1), "kHz": ("Hz", 1000), "MHz": ("Hz", 10**6), "GHz": ("Hz", 10**9),
    "dB": ("dB", 1), "套": ("套", 1), "台": ("台", 1), "项": ("项", 1),
}
NUMBER_TOKEN = r"[+\-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
NUMBER_PATTERN = re.compile(r"(?<![0-9.,+\-])(?P<number>" + NUMBER_TOKEN + r")(?![0-9]|[.,][0-9])")
RANGE = r"(?:—+|–|~|至|到|-)"
LIST = r"(?:、|,|;)"
VALUE = NUMBER_TOKEN + r"(?:\s*(?:" + RANGE + "|" + LIST + r")\s*" + NUMBER_TOKEN + ")*"
UNIT_NAMES = sorted(UNITS, key=len, reverse=True)
UNIT_TEXT = "|".join(map(re.escape, UNIT_NAMES))
QUANTITY_PATTERN = re.compile(r"(?<![\d.])(?P<value>" + VALUE + r")\s*(?P<unit>" + UNIT_TEXT + r")(?![A-Za-zμ])")


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text)))


def number_surface(text):
    return unicodedata.normalize("NFKC", str(text)).replace("−", "-").replace("µ", "μ")


def numeric(value, unit):
    try:
        number = Decimal(normalize(value).replace(",", "").replace("−", "-"))
        if not number.is_finite() or abs(number) > Decimal(10**20):
            return None
        base, factor = UNITS.get(normalize(unit), (normalize(unit), 1))
        return base, number * factor
    except (InvalidOperation, ValueError):
        return None


def quantity(value, unit):
    value = number_surface(value).strip()
    if re.fullmatch(NUMBER_TOKEN, value):
        parsed = numeric(value, unit)
        return ("scalar", parsed[0], (parsed[1],)) if parsed else None
    span = re.fullmatch(r"(" + NUMBER_TOKEN + r")\s*" + RANGE + r"\s*(" + NUMBER_TOKEN + ")", value)
    if span:
        ends = [numeric(x, unit) for x in span.groups()]
        if all(ends) and ends[0][1] <= ends[1][1]:
            return "range", ends[0][0], tuple(x[1] for x in ends)
        return None
    parts = re.split(r"\s*" + LIST + r"\s*", value)
    if len(parts) > 1 and all(re.fullmatch(NUMBER_TOKEN, part) for part in parts):
        values = [numeric(part, unit) for part in parts]
        if all(values):
            return "list", values[0][0], tuple(sorted({x[1] for x in values}))
    return None


def contains_number(value, text):
    wanted = numeric(value, "")
    return wanted is not None and any(numeric(m["number"], "") == wanted
                                     for m in NUMBER_PATTERN.finditer(number_surface(text)))


def source_quantity(value, unit, quote, block_text):
    unit = number_surface(unit).strip().removeprefix("人民币").strip()
    requested = number_surface(value).strip()
    if unit and requested.endswith(unit):
        requested = requested[:-len(unit)].strip()
    expected = quantity(requested, unit)
    if expected is None:
        return None
    literal = number_surface(quote)
    matches = list(QUANTITY_PATTERN.finditer(literal))
    if unit and unit not in UNITS:
        custom = re.compile(r"(?P<value>" + VALUE + r")\s*(?P<unit>" + re.escape(unit) + r")")
        matches.extend(custom.finditer(literal))
    points = set()
    for match in matches:
        found = quantity(match["value"], match["unit"])
        if found == expected:
            return match["value"].strip(), match["unit"]
        if found and found[1] == expected[1] and found[0] in {"scalar", "list"}:
            points.update(found[2])
    if expected[0] == "list" and set(expected[2]).issubset(points):
        return requested, unit
    context = number_surface(block_text)
    header = r"(?:[（(]\s*" + re.escape(unit) + r"\s*[）)]|单位\s*[:：]\s*" + re.escape(unit) + r"(?![\w%]))"
    if unit and "|" in context and re.search(header, context):
        for match in re.finditer(VALUE, literal):
            if quantity(match[0], unit) == expected:
                return match[0], unit
    return None
