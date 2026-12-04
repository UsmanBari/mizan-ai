"""Human evaluation of generated answers (rubric D6).

Step 1 - make the sample (no API calls):
    python eval/human_eval.py sample
  -> eval/data/human_eval/rater_usman.csv and rater_burhan.csv (same 75 answers, same order)
     60 agent answers from run 1 on PSX v2 (12 per question type) + 15 FinanceBench answers
     that the LLM judge graded, seed 42. 75 rows.

Step 2 - each person fills in THEIR OWN file alone, without discussing:
    correct   1 = wrong or wrong company/period/basis, 2 = partly right (e.g. right number,
              wrong unit or missing part), 3 = fully right (refusal counts as 3 only if the
              question is unanswerable)
    grounded  1 = claims not backed by the cited pages, 2 = mostly backed, 3 = every number
              and claim is on a cited page or computed by code
    clear     1 = confusing or gives invented reasons, 2 = understandable, 3 = clear, gives
              the basis/period, no unsupported reasons
  Open the cited page in the app (Reports -> page) to check grounding.

Step 3 - agreement:
    python eval/human_eval.py score
  -> Cohen's kappa (quadratic weighted) per criterion between the two raters, percentage
     agreement, and agreement of the automatic grader (numeric match / LLM judge) with the
     humans' consensus on correctness. Writes summary.json["human_eval"].
"""
from __future__ import annotations

import csv
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
OUT = ROOT / "data" / "human_eval"
RATERS = ["usman", "burhan"]
CRITERIA = ["correct", "grounded", "clear"]
PER_TYPE = 12
N_JUDGE = 15
SEED = 42


def load_last(path: Path) -> dict[str, dict]:
    last = {}
    for row in map(json.loads, open(path, encoding="utf-8")):
        if "error" in row and row["id"] in last:
            continue
        last[row["id"]] = row
    return {k: v for k, v in last.items() if "error" not in v}


def sample() -> None:
    recs = load_last(RESULTS / "qa_psx_v2_agent_run1.jsonl")
    by_type = defaultdict(list)
    for r in recs.values():
        by_type[r["type"]].append(r)
    rng = random.Random(SEED)
    chosen = []
    for t in sorted(by_type):
        rs = sorted(by_type[t], key=lambda r: r["id"])
        rng.shuffle(rs)
        chosen += rs[:PER_TYPE]
    # + 15 answers that the LLM judge graded (FinanceBench agent run), to check the judge
    fb = [r for r in load_last(RESULTS / "qa_agent_run1.jsonl").values() if r.get("method") == "judge"]
    fb = sorted(fb, key=lambda r: r["id"])
    rng.shuffle(fb)
    for r in fb[:N_JUDGE]:
        r.setdefault("type", "financebench_judge")
    chosen += fb[:N_JUDGE]
    rng.shuffle(chosen)
    OUT.mkdir(parents=True, exist_ok=True)
    key = []
    for rater in RATERS:
        with open(OUT / f"rater_{rater}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["n", "id", "question", "answer", "cited_pages", "gold_answer", *CRITERIA, "notes"])
            for i, r in enumerate(chosen, 1):
                pages = "; ".join(f"{c['doc_id']} p.{c['page']}" for c in r.get("citations", []))
                ans = r["answer"] if not r.get("refused") else f"[REFUSED] {r.get('refusal_reason') or ''} {r['answer']}"
                w.writerow([i, r["id"], r["question"], ans, pages, r["gold"], "", "", "", ""])
    # hidden key for scoring (automatic grade and method) - not shown to raters
    for r in chosen:
        key.append({"id": r["id"], "type": r["type"], "auto_correct": bool(r.get("correct")),
                    "type": r.get("type"),
                    "method": r.get("method"), "answerable": r.get("answerable", True)})
    (OUT / "key.json").write_text(json.dumps(key, indent=1))
    print(f"wrote {len(chosen)} answers to {OUT}/rater_*.csv  types={Counter(r['type'] for r in chosen)}")


def cohen_kappa(a: list[int], b: list[int], labels=(1, 2, 3), weighted: bool = True) -> float:
    n = len(a)
    k = len(labels)
    idx = {l: i for i, l in enumerate(labels)}
    obs = [[0] * k for _ in range(k)]
    for x, y in zip(a, b):
        obs[idx[x]][idx[y]] += 1
    ra = [sum(obs[i]) for i in range(k)]
    rb = [sum(obs[i][j] for i in range(k)) for j in range(k)]
    w = [[((i - j) ** 2) / ((k - 1) ** 2) if weighted else (0 if i == j else 1) for j in range(k)] for i in range(k)]
    num = sum(w[i][j] * obs[i][j] for i in range(k) for j in range(k)) / n
    den = sum(w[i][j] * ra[i] * rb[j] for i in range(k) for j in range(k)) / (n * n)
    return 1.0 if den == 0 else round(1 - num / den, 3)


def read_rater(rater: str) -> dict[str, dict]:
    out = {}
    with open(OUT / f"rater_{rater}.csv", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            vals = {c: row[c].strip() for c in CRITERIA}
            if all(v in ("1", "2", "3") for v in vals.values()):
                out[row["id"]] = {c: int(v) for c, v in vals.items()}
    return out


def score() -> None:
    a, b = (read_rater(r) for r in RATERS)
    ids = sorted(set(a) & set(b))
    if not ids:
        sys.exit("no rows rated by both raters yet")
    key = {k["id"]: k for k in json.loads((OUT / "key.json").read_text())}
    res = {"n_rated_by_both": len(ids), "raters": RATERS, "criteria": {}}
    for c in CRITERIA:
        xa, xb = [a[i][c] for i in ids], [b[i][c] for i in ids]
        res["criteria"][c] = {
            "kappa_quadratic": cohen_kappa(xa, xb),
            "kappa_unweighted": cohen_kappa(xa, xb, weighted=False),
            "exact_agreement": round(sum(x == y for x, y in zip(xa, xb)) / len(ids), 3),
            "mean_usman": round(sum(xa) / len(xa), 2), "mean_burhan": round(sum(xb) / len(xb), 2),
        }
    # automatic grader vs human consensus (correct = both raters gave 3)
    human = [a[i]["correct"] == 3 and b[i]["correct"] == 3 for i in ids]
    auto = [key[i]["auto_correct"] for i in ids]
    agree = sum(h == x for h, x in zip(human, auto))
    res["auto_vs_human"] = {
        "agreement": round(agree / len(ids), 3),
        "kappa": cohen_kappa([2 if h else 1 for h in human], [2 if x else 1 for x in auto], labels=(1, 2),
                             weighted=False),
        "auto_correct_human_wrong": sum(1 for h, x in zip(human, auto) if x and not h),
        "auto_wrong_human_correct": sum(1 for h, x in zip(human, auto) if h and not x),
    }
    judged = [i for i in ids if key[i]["method"] == "judge"]
    if judged:
        res["llm_judge_vs_human"] = {
            "n": len(judged),
            "agreement": round(sum((a[i]["correct"] == 3 and b[i]["correct"] == 3) == key[i]["auto_correct"]
                                   for i in judged) / len(judged), 3)}
    summ = RESULTS / "summary.json"
    data = json.loads(summ.read_text())
    data["human_eval"] = res
    summ.write_text(json.dumps(data, indent=2))
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    {"sample": sample, "score": score}[sys.argv[1] if len(sys.argv) > 1 else "sample"]()
