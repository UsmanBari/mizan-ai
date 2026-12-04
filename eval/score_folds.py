"""Mean and standard deviation over 3 stratified folds of the PSX v2 question set.

The assignment asks for results over repeated runs "(three or more seeds or data splits)".
This script splits the 243 PSX v2 questions into 3 fixed folds, stratified by question type
(seed 42), scores every condition on each fold with the same scorer as score_stages.py, and
reports mean +- std over the folds. If run 2 / run 3 files exist, it also reports mean +- std
over runs.

No API calls. Usage:  python eval/score_folds.py
Writes: eval/data/psx_v2_splits.json, summary.json["psx_v2_folds"] (and ["psx_v2_runs"]).
"""
from __future__ import annotations

import json
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_stages import score_file, load_psx_v2, RESULTS, DATA  # noqa: E402

SEED = 42
N_FOLDS = 3
CONDITIONS = {
    "rag_direct|hybridx": "qa_psx_v2_rag_direct_run{r}.jsonl",
    "rag_calc|hybridx": "qa_psx_v2_rag_calc_run{r}.jsonl",
    "agent|hybridx": "qa_psx_v2_agent_run{r}.jsonl",
    "agent|bm25": "qa_psx_v2_bm25_agent_run{r}.jsonl",
}
METRICS = [
    ("overall_accuracy", lambda s: s["stages"]["overall_accuracy"]),
    ("answerable_accuracy", lambda s: s["stages"]["answerable_accuracy"]),
    ("extraction_accuracy", lambda s: s["stages"]["extraction_accuracy"]),
    ("operand_selection_accuracy", lambda s: s["stages"]["operand_selection_accuracy"]),
    ("formula_selection_accuracy", lambda s: s["stages"]["formula_selection_accuracy"]),
    ("arithmetic_accuracy", lambda s: s["stages"]["arithmetic_accuracy"]),
    ("abstention_precision", lambda s: s["abstention"]["precision"]),
    ("abstention_recall", lambda s: s["abstention"]["recall"]),
    ("abstention_f1", lambda s: s["abstention"]["f1"]),
    ("selective_accuracy", lambda s: s["abstention"]["selective_accuracy"]),
]


def make_splits(questions: list[dict]) -> dict[str, int]:
    by_type = defaultdict(list)
    for q in questions:
        by_type[q["type"]].append(q["id"])
    rng = random.Random(SEED)
    fold_of = {}
    for t in sorted(by_type):
        ids = sorted(by_type[t])
        rng.shuffle(ids)
        for i, qid in enumerate(ids):
            fold_of[qid] = i % N_FOLDS
    return fold_of


def hallucination_rate(path: Path, ids: set[str]) -> float | None:
    last = {}
    for row in map(json.loads, open(path, encoding="utf-8")):
        if "error" in row and row["id"] in last and "error" not in last[row["id"]]:
            continue
        last[row["id"]] = row
    answered = [r for r in last.values() if r["id"] in ids and "error" not in r and not r.get("refused")]
    if not answered:
        return None
    bad = sum(1 for r in answered if not r.get("correct") and r.get("grounding", 1) < 1)
    return bad / len(answered)


def mean_std(vals: list[float]) -> dict:
    vals = [v for v in vals if v is not None]
    if not vals:
        return {"mean": None, "std": None, "values": []}
    return {
        "mean": round(statistics.mean(vals), 3),
        "std": round(statistics.stdev(vals), 3) if len(vals) > 1 else 0.0,
        "values": [round(v, 3) for v in vals],
    }


def score_subset(path: Path, q_map: dict, ids: set[str]) -> dict:
    sub_map = {k: v for k, v in q_map.items() if k in ids}
    s = score_file(path, sub_map)
    if not s:
        return {}
    out = {name: fn(s) for name, fn in METRICS}
    out["hallucination_rate"] = hallucination_rate(path, ids)
    out["n"] = s["n_total"]
    return out


def main() -> None:
    qs = load_psx_v2()
    q_map = {q["id"]: q for q in qs}
    fold_of = make_splits(qs)
    (DATA / "psx_v2_splits.json").write_text(json.dumps(
        {"seed": SEED, "n_folds": N_FOLDS, "stratified_by": "type", "fold_of": fold_of}, indent=1))

    folds_out = {}
    for key, pattern in CONDITIONS.items():
        path = RESULTS / pattern.format(r=1)
        if not path.exists():
            continue
        per_fold = []
        for f in range(N_FOLDS):
            ids = {qid for qid, fo in fold_of.items() if fo == f}
            per_fold.append(score_subset(path, q_map, ids))
        names = [m for m, _ in METRICS] + ["hallucination_rate"]
        folds_out[key] = {m: mean_std([pf.get(m) for pf in per_fold if pf]) for m in names}
        folds_out[key]["n_per_fold"] = [pf.get("n") for pf in per_fold]

    runs_out = {}
    for key, pattern in CONDITIONS.items():
        paths = [RESULTS / pattern.format(r=r) for r in (1, 2, 3)]
        paths = [p for p in paths if p.exists()]
        if len(paths) < 2:
            continue
        all_ids = set(q_map)
        per_run = [score_subset(p, q_map, all_ids) for p in paths]
        # only report runs that are complete (all 243 graded)
        complete = [pr for pr in per_run if pr and pr["n"] == len(q_map)]
        if len(complete) < 2:
            runs_out[key] = {"note": f"{len(complete)} complete run(s); need 2+",
                             "n_graded_per_run": [pr.get("n") for pr in per_run]}
            continue
        names = [m for m, _ in METRICS] + ["hallucination_rate"]
        runs_out[key] = {m: mean_std([pr.get(m) for pr in complete]) for m in names}
        runs_out[key]["n_runs"] = len(complete)

    summ_path = RESULTS / "summary.json"
    summary = json.loads(summ_path.read_text())
    summary["psx_v2_folds"] = {
        "description": "Mean +- sample std over 3 fixed folds of the 243 PSX v2 questions, stratified "
                       "by question type (seed 42), run 1, gemini-3.5-flash-lite. Measures variation "
                       "across question subsets, not run-to-run model variation.",
        "conditions": folds_out,
    }
    if runs_out:
        summary["psx_v2_runs"] = {"description": "Mean +- std over complete repeated runs.",
                                  "conditions": runs_out}
    summ_path.write_text(json.dumps(summary, indent=2))

    for key, v in folds_out.items():
        print(f"{key:20s} overall {v['overall_accuracy']['mean']:.3f}±{v['overall_accuracy']['std']:.3f}  "
              f"answerable {v['answerable_accuracy']['mean']:.3f}±{v['answerable_accuracy']['std']:.3f}  "
              f"halluc {v['hallucination_rate']['mean']:.3f}±{v['hallucination_rate']['std']:.3f}  "
              f"abstF1 {v['abstention_f1']['mean']:.3f}±{v['abstention_f1']['std']:.3f}")


if __name__ == "__main__":
    main()
