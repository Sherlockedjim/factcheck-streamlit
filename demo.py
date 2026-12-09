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
        return Source(**item)

    def compare(self, payload):
        context = payload["claim"]
        case = self.active[(context["quote"], context["subject"])]
        if not case.get("source") or case["source"]["text"] != payload["source"]:
            return {"relation": "unclear", "quote": ""}
        return case.get("comparison", {"relation": "unclear", "quote": ""})
