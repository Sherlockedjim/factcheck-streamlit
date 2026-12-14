"""Recheck old extraction failures locally without sending a document anywhere."""
import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import claims_from
from parse_document import parse_document
from quantities import normalize
from schema import Claim


def check(pdf, export):
    blocks, warning = parse_document(pdf.name, pdf.read_bytes())
    rows = list(csv.DictReader(export.open(encoding="utf-8-sig", newline="")))
    checks = []
    for row in rows:
        if row["结论"] != "提取待复核":
            continue
        detail = row["判定理由"].partition("模型本次提取为 ")[2].removesuffix("。")
        if " " not in detail:
            checks.append({"id": row["核查编号"], "recovered": False, "reason": "旧导出缺少数值和单位"})
            continue
        value, unit = detail.rsplit(" ", 1)
        candidates = [block for block in blocks if normalize(row["原文摘录"]) in normalize(block.text)]
        recovered = False
        for block in candidates:
            raw = {"claims": [{"block_id": block.id, "quote": row["原文摘录"], "kind": row["事实类型"],
                               "grade": "A", "subject": "原导出数值复查", "value": value, "unit": unit}]}
            result, _ = claims_from(raw, [block], 1)
            if result and isinstance(result[0], Claim):
                recovered = True
                break
        checks.append({"id": row["核查编号"], "recovered": recovered})
    return {"paragraphs": len(blocks), "warning": warning, "extraction_checks": checks,
            "recovered": sum(check["recovered"] for check in checks), "checked": len(checks),
            "scope": "只验证原文定位和数值提取；未运行联网检索或模型判定"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    result = check(args.pdf, args.export)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["checked"] and result["recovered"] == result["checked"] else 1)
