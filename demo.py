import json
from pathlib import Path

from schema import Source

ROOT = Path(__file__).parent
DEMO_PATH = ROOT / "fixtures" / "01-statistics.pdf"
BENCHMARK = ROOT / "fixtures" / "benchmark.json"


class Demo:
    def __init__(self, records=None):
        self.records = records if records is not None else json.loads(BENCHMARK.read_text())["cases"]
        self.active = {}

    def extract(self, payload):
        claims = []
        for case in self.records:
            for block in payload["blocks"]:
                if case["quote"] in block["text"]:
                    fields = case["claim"]
                    claims.append({"block_id": block["id"], "quote": case["quote"], **fields})
                    self.active[(case["quote"], fields["subject"])] = case
                    break
        return {"claims": claims[:payload["limit"]]}

    def search(self, query, domains):
        items = {}
        for case in self.active.values():
            if query.startswith(case["claim"]["subject"]) and case.get("source"):
                items[case["source"]["url"]] = case["source"]
        return list(items.values())

    def fetch(self, item):
        text = "\n".join(dict.fromkeys(case["source"]["text"] for case in self.active.values()
                                     if case.get("source") and case["source"]["url"] == item["url"]))
        return Source(**{**item, "text": text or item["text"]})

    def compare(self, payload):
        context = payload["claim"]
        case = self.active[(context["quote"], context["subject"])]
        source_text = payload["source"]["text"]
        if not case.get("source") or case["source"]["text"] not in source_text:
            return {"relation": "unclear", "quote": ""}
        return case.get("comparison", {"relation": "unclear", "quote": ""})
