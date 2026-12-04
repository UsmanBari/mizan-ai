"""Agent / tool-calling metrics (assignment Table 2: task success, correct tool selection,
tool-call success rate, steps per task). No API calls.

Usage: python eval/agent_metrics.py
Reads eval/results/qa_psx_v2*_agent_run*.jsonl. Runs made after the tool_trace field was added
(runs 2 and 3) have the exact tool names; for run 1 the tool choice is inferred from the
logged fields (compute_ratio leaves calculated_values; refusals are logged) and marked "inferred".
Writes summary.json["agent_metrics"].
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

RESULTS = Path(__file__).resolve().parent / "results"
RATIO_TYPES = {"ratio", "growth", "cross_company"}
LOOKUP_TOOLS = {"get_financials", "read_page", "search_filings", "compute_ratio"}


def last_rows(path: Path) -> list[dict]:
    last = {}
    for row in map(json.loads, open(path, encoding="utf-8")):
        if "error" in row and row["id"] in last and "error" not in last[row["id"]]:
            continue
        last[row["id"]] = row
    return [r for r in last.values() if "error" not in r]


def tools_of(r: dict) -> tuple[set[str], bool]:
    if "tool_trace" in r:
        return {t["name"] for t in r["tool_trace"]}, False
    used = set()
    if r.get("calculated_values"):
        used.add("compute_ratio")
    if r.get("context_pages"):
        used.add("read_page")
    if r.get("calculations"):
        used.add("calculate")
    return used, True


def correct_selection(r: dict, used: set[str]) -> bool:
    t = r.get("type")
    if t in RATIO_TYPES:
        return "compute_ratio" in used or "calculate" in used
    if t == "lookup":
        return bool(used & LOOKUP_TOOLS)
    if t == "unanswerable":
        return bool(r.get("refused"))
    return True


def metrics(rows: list[dict]) -> dict:
    sel, inferred, ok_calls, all_calls, steps = [], False, 0, 0, []
    for r in rows:
        used, inf = tools_of(r)
        inferred |= inf
        sel.append(correct_selection(r, used))
        for t in r.get("tool_trace", []):
            all_calls += 1
            ok_calls += bool(t.get("ok"))
        steps.append(r.get("steps", 0))
    steps_sorted = sorted(steps)
    return {
        "n": len(rows),
        "task_success": round(sum(bool(r.get("correct")) for r in rows) / len(rows), 3),
        "correct_tool_selection": round(sum(sel) / len(sel), 3),
        "tool_call_success_rate": round(ok_calls / all_calls, 3) if all_calls else None,
        "steps_mean": round(statistics.mean(steps), 2),
        "steps_p95": steps_sorted[int(0.95 * (len(steps_sorted) - 1))],
        "step_limit_hits": sum(1 for s in steps if s >= 8),
        "tool_selection_inferred": inferred,
    }


def main() -> None:
    out = {}
    for path in sorted(RESULTS.glob("qa_psx_v2*_agent_run*.jsonl")):
        rows = last_rows(path)
        if len(rows) < 50:
            continue
        out[path.stem.replace("qa_", "")] = metrics(rows)
    summ = RESULTS / "summary.json"
    data = json.loads(summ.read_text())
    data["agent_metrics"] = out
    summ.write_text(json.dumps(data, indent=2))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
