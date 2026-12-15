from dataclasses import dataclass
from typing import Literal

VERDICTS = ("证据支持", "与证据不符", "口径不一致", "信息过时", "证据不足", "非事实性判断")
PROCESS_STATES = ("提取待复核", "未完成核查", "来源读取失败", "未进入核查")
Verdict = Literal["证据支持", "与证据不符", "口径不一致", "信息过时", "证据不足",
                  "非事实性判断", "提取待复核", "未完成核查", "来源读取失败", "未进入核查"]

@dataclass(frozen=True)
class Block:
    id: str
    location: str
    text: str
    context: str = ""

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
    entity: str = ""
    category: str = ""

@dataclass(frozen=True)
class Source:
    url: str
    title: str
    publisher: str
    date: str
    text: str
    method: str = "direct"
    links: tuple[tuple[str, str], ...] = ()
    dataset_id: str = ""
    version: str = ""
    verified: str = ""

@dataclass(frozen=True)
class Result:
    claim: Claim
    verdict: Verdict
    reason: str
    suggestion: str
    source: Source | None = None
    evidence: str = ""
    stage: str = ""
    trace: tuple[str, ...] = ()
    candidates: tuple[Source, ...] = ()


    @property
    def conclusion(self):
        return self.verdict if self.verdict in VERDICTS else ""

    @property
    def status(self):
        if self.verdict in PROCESS_STATES:
            return self.verdict
        return "已判定"
