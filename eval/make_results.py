"""Regenerate the paper's main results tables from eval/results/summary.json.

Usage:
    python eval/score_stages.py      # rescore the QA logs (no API calls)
    python eval/score_folds.py       # mean +- std over 3 folds (no API calls)
    python eval/make_results.py      # write the tables
or simply:  make results

Writes eval/results/tables/*.md and *.csv (Table 1-6 of the paper).
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parent / "results"
OUT = RESULTS / "tables"


def fmt(v, nd=3):
    if v is None:
        return "-"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and nd is not None:
        v = float(v)
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def pm(d):
    if not d or d.get("mean") is None:
        return "-"
    return f"{d['mean']:.3f} ± {d['std']:.3f}"


def write(name: str, header: list[str], rows: list[list], title: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / f"{name}.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    md = [f"### {title}", "", "| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    md += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    (OUT / f"{name}.md").write_text("\n".join(md) + "\n")
    print("\n".join(md) + "\n")


def main() -> None:
    s = json.loads((RESULTS / "summary.json").read_text())

    # Table 1: retrieval (FinanceBench, 140 test questions)
    rows = []
    for key in ["bm25|open", "bm25x|open", "dense|open", "hybrid|open", "hybridx|open", "hybridx+rerank|open"]:
        r = s.get("retrieval", {}).get(key)
        if not r:
            continue
        rows.append([key.replace("|open", ""), fmt(r.get("recall@1")), fmt(r.get("recall@5")),
                     fmt(r.get("recall@10")), fmt(r.get("mrr@10")), fmt(r.get("ndcg@10")),
                     fmt(r.get("latency_p50_ms"), 0)])
    write("table1_retrieval", ["Retriever", "R@1", "R@5", "R@10", "MRR@10", "nDCG@10", "p50 ms"], rows,
          "Table 1. Retrieval on FinanceBench (140 test questions, 84 filings, open corpus)")

    # Table 2: answer modes on PSX v2 (run 1 + fold mean/std)
    folds = s.get("psx_v2_folds", {}).get("conditions", {})
    rows = []
    for mode in ["rag_direct", "rag_calc", "agent"]:
        q = s["qa_psx_v2"][mode]
        fk = folds.get(f"{mode}|hybridx", {})
        rows.append([mode, fmt(q["accuracy_mean"]), pm(fk.get("overall_accuracy")),
                     pm(fk.get("answerable_accuracy")), pm(fk.get("hallucination_rate")),
                     fmt(q.get("citation_correct")), fmt(q["refusal_rate"]),
                     f"{q['latency_p50_s']} / {q['latency_p95_s']}", fmt(q["cost_per_request_usd"], 5)])
    write("table2_modes", ["Mode", "Overall acc (all 243)", "Overall acc (3 folds)", "Answerable acc (3 folds)",
                           "Hallucination (3 folds)", "Citation correct", "Refusal rate", "Latency p50/p95 s",
                           "Cost/req USD"], rows,
          "Table 2. Answer modes on PSX v2 (243 questions, hybridx, gemini-3.5-flash-lite)")

    pt = s["qa_psx_v2"].get("paired_tests", {})
    rows = [[k.replace("_vs_", " vs "), v.get("a_only_correct"), v.get("b_only_correct"), fmt(v.get("p_value"), 4)] for k, v in pt.items()]
    m = s.get("psx_v2_retrieval_qa", {}).get("mcnemar_bm25_vs_hybridx", {})
    for sub, v in m.items() if isinstance(m, dict) else []:
        if isinstance(v, dict) and "p_value" in v:
            rows.append([f"agent|bm25 vs agent|hybridx ({sub})", v.get("a_only_correct"), v.get("b_only_correct"),
                         fmt(v.get("p_value"), 4)])
    write("table2b_mcnemar", ["Pair", "Only A correct", "Only B correct", "Exact McNemar p"], rows,
          "Table 2b. Paired significance tests on PSX v2")

    # Table 3: RQ1 stages
    rows = []
    for key, v in s["psx_v2_stages"].items():
        fk = folds.get(key, {})
        rows.append([key, fmt(v.get("extraction_accuracy")), fmt(v.get("operand_selection_accuracy")),
                     fmt(v.get("formula_selection_accuracy")), fmt(v.get("arithmetic_accuracy")),
                     fmt(v.get("answerable_accuracy")), pm(fk.get("operand_selection_accuracy"))])
    write("table3_rq1_stages", ["Condition", "Extraction", "Operand sel.", "Formula sel.", "Arithmetic",
                                "Answerable acc", "Operand sel. (3 folds)"], rows,
          "Table 3. RQ1 stage-wise accuracy on PSX v2")

    # Table 4: RQ3 abstention
    rows = []
    for key, v in s["psx_v2_abstention"].items():
        fk = folds.get(key, {})
        rows.append([key, v["tp"], v["fp"], v["fn"], v["tn"], fmt(v["precision"]), fmt(v["recall"]),
                     fmt(v["f1"]), pm(fk.get("abstention_f1")), fmt(v["selective_accuracy"]),
                     fmt(v["answerable_coverage"])])
    write("table4_rq3_abstention", ["Condition", "TP", "FP", "FN", "TN", "Precision", "Recall", "F1",
                                    "F1 (3 folds)", "Selective acc", "Answerable answered"], rows,
          "Table 4. RQ3 abstention (54 unanswerable, 189 answerable)")

    # Table 5: RQ2 transfer
    rows = []
    for t, v in s.get("rq2_transfer", {}).get("templates", {}).items():
        rows.append([t, fmt(v.get("financebench_retrieval_r5_open_hybridx")),
                     fmt(v.get("psx_retrieval_r5_open_hybridx")),
                     f"{fmt(v.get('financebench_accuracy'))} ({v.get('financebench_n_qa')})",
                     f"{fmt(v.get('psx_accuracy'))} ({v.get('psx_n_qa')})"])
    write("table5_rq2_transfer", ["Template", "FinanceBench R@5", "PSX R@5", "FinanceBench acc (n)",
                                  "PSX acc (n)"], rows, "Table 5. RQ2 transfer, same templates")

    # Table 6: extraction
    rows = []
    for key, v in s.get("extraction", {}).items():
        if not isinstance(v, dict) or "field_accuracy" not in v:
            continue
        rows.append([key, fmt(v.get("field_accuracy")), fmt(v.get("field_accuracy_dev")),
                     fmt(v.get("field_accuracy_heldout")), fmt(v.get("unit_accuracy")),
                     fmt(v.get("schema_valid_rate")), fmt(v.get("cost_per_report_usd"), 5)])
    write("table6_extraction", ["Extractor", "Field acc", "Dev", "Held-out", "Unit acc", "Valid JSON",
                                "Cost/report USD"], rows, "Table 6. Extraction on PSX reports")


if __name__ == "__main__":
    main()
