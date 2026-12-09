from dataclasses import dataclass
from typing import Literal

Verdict = Literal["证据支持", "与证据不符", "口径不一致", "信息过时", "证据不足", "非事实性判断", "提取待复核"]

@dataclass(frozen=True)
class Block:
    id: str
    location: str
    text: str

@dataclass(frozen=True)
class Claim:
    block: Block
    quote: str
    kind: str
    grade: str
    subject: str
    period: str = ""
    region: str = ""
    value: str = ""
    unit: str = ""
    scope: str = ""
    field: str = ""

@dataclass(frozen=True)
class Source:
    url: str
    title: str
    publisher: str
    date: str
    text: str

@dataclass(frozen=True)
class Result:
    claim: Claim
    verdict: Verdict
    reason: str
    suggestion: str
    source: Source | None = None
    evidence: str = ""
