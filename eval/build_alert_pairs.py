"""Build the alert-summary test set from the verified PSX labels.

One pair = one report: the "new" figures are the current-period values and the
"previous" figures are the comparison column printed in the same report (same
period length, so the change is a fair one). Only rows a person has verified are
used (labeller != claude-draft). Four hand-made edge cases are added and marked
"synthetic": no previous figure, a loss turning into a profit, a profit turning
into a loss, and a previous value of zero.

  python eval/build_alert_pairs.py        -> data/alert_pairs.jsonl
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict

from common import DATA

FIELDS = {"revenue": "Revenue", "net_profit": "Net profit", "eps_basic": "EPS", "total_assets": "Total assets"}


def period_name(doc_id: str, period_end: str) -> str:
    tag = doc_id.split("_", 1)[1] if "_" in doc_id else ""
    y, m, d = period_end.split("-")
    month = ["January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December"][int(m) - 1]
    if tag.startswith("FY"):
        kind = "year"
    elif tag.startswith("H1"):
        kind = "half year"
    elif tag.startswith("9M"):
        kind = "nine months"
    elif tag.startswith("Q"):
        kind = "quarter"
    else:
        kind = "period"
    return f"{kind} ended {int(d)} {month} {y}"


def _num(s: str):
    s = (s or "").strip()
    return float(s) if s else None


def build() -> list[dict]:
    rows = [r for r in csv.DictReader(open(DATA / "psx_labels.csv", encoding="utf-8"))
            if r["labeller"].strip().lower() != "claude-draft" and r["value_current"].strip()]
    by_doc: dict[str, dict] = defaultdict(dict)
    meta: dict[str, dict] = {}
    for r in rows:
        if r["field"] in FIELDS:
            by_doc[r["doc_id"]][r["field"]] = (_num(r["value_current"]), _num(r["value_prior"]))
            meta[r["doc_id"]] = r
    pairs = []
    for doc_id in sorted(by_doc):
        f = by_doc[doc_id]
        if set(f) != set(FIELDS):
            continue                      # need all four figures for a complete alert
        m = meta[doc_id]
        pairs.append({
            "id": doc_id, "kind": "real", "symbol": m["symbol"], "company": m["company"],
            "period": period_name(doc_id, m["period_end"]),
            "unit": m["unit"],          # as the extractor gives it to summarise()
            "new": {k: f[k][0] for k in FIELDS}, "old": {k: f[k][1] for k in FIELDS},
        })
    base = {"symbol": "DEMO", "company": "Demo Industries Limited", "period": "year ended 30 June 2026",
            "unit": "thousands"}
    pairs += [
        {**base, "id": "SYN_no_previous", "kind": "synthetic",
         "new": {"revenue": 1200000, "net_profit": 150000, "eps_basic": 4.5, "total_assets": 3000000},
         "old": {"revenue": None, "net_profit": None, "eps_basic": None, "total_assets": None}},
        {**base, "id": "SYN_loss_to_profit", "kind": "synthetic",
         "new": {"revenue": 900000, "net_profit": 45000, "eps_basic": 1.2, "total_assets": 2500000},
         "old": {"revenue": 800000, "net_profit": -60000, "eps_basic": -1.6, "total_assets": 2400000}},
        {**base, "id": "SYN_profit_to_loss", "kind": "synthetic",
         "new": {"revenue": 700000, "net_profit": -30000, "eps_basic": -0.8, "total_assets": 2300000},
         "old": {"revenue": 950000, "net_profit": 80000, "eps_basic": 2.1, "total_assets": 2350000}},
        {**base, "id": "SYN_zero_previous", "kind": "synthetic",
         "new": {"revenue": 500000, "net_profit": 20000, "eps_basic": 0.5, "total_assets": 1000000},
         "old": {"revenue": 0, "net_profit": 0, "eps_basic": 0, "total_assets": 900000}},
    ]
    return pairs


def main() -> None:
    pairs = build()
    out = DATA / "alert_pairs.jsonl"
    with open(out, "w", encoding="utf-8") as fh:
        for p in pairs:
            fh.write(json.dumps(p) + "\n")
    real = sum(p["kind"] == "real" for p in pairs)
    print(f"{len(pairs)} alert pairs ({real} from verified reports, {len(pairs) - real} synthetic) -> {out}")


if __name__ == "__main__":
    main()
