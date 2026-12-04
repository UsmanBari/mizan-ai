"""Alert-summary evaluation: does the alert say only what the numbers say?

Test set: data/alert_pairs.jsonl (build it with eval/build_alert_pairs.py).
For every pair the real production code runs: compute_changes() works out the
changes, then summarise() asks the model for a 3-sentence alert from those numbers.

Systems
  template   no AI: the fixed text summarise() writes when there is no LLM (baseline)
  api        the configured model (gemini-3.5-flash-lite) writing the 3 sentences

Checks (all by code, on the model's sentences only; the facts list that the alert
appends below them is not scored):
  change_correct     the % change from compute_changes equals an independent
                     calculation from the labels (new - old) / |old| x 100
  faithful           every number in the text is one of the given numbers (new value,
                     previous value, % change, or a number in the period/unit text),
                     allowing the rounding shown. A converted number (e.g. thousands
                     written as billions) counts as unsupported: the prompt forbids it
  direction_ok       a sentence about one figure never says "rose" when it fell, or
                     the reverse
  no_advice          no buy/sell/hold or other investment advice
  mentions_period, mentions_unit
  sentences          number of sentences (asked for 3)

  python eval/run_alerts.py                 # template + api
  python eval/run_alerts.py --systems template   # no API calls
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import time

from common import DATA, percentile, save_json, update_summary

from mizan.alerts.watcher import KEY_FIELDS, compute_changes, summarise
from mizan.config import get_settings
from mizan.llm import LLM
from mizan.models import FieldValue, FinancialHighlights

FIELD_WORDS = {
    "Revenue": r"\b(revenue|revenues|sales|turnover)\b",
    "Net profit": r"\b(net profit|profit after tax|net income|net loss|profit|loss)\b(?! before)",
    "EPS": r"\b(eps|earnings per share)\b",
    "Total assets": r"\b(total assets|assets)\b",
}
UP = r"\b(rose|rise|rising|increase|increased|increasing|grew|grow|growth|up|higher|improved|improvement|jumped|surged|climbed|gain|gained)\b"
DOWN = r"\b(fell|fall|falling|decrease|decreased|decreasing|declined|decline|down|lower|dropped|drop|slipped|contracted|shrank|reduced|reduction)\b"
ADVICE = r"\b(buy|sell|hold|should invest|recommend|recommended|undervalued|overvalued|good time to|target price|investment opportunity)\b"
NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


class CountingLLM:
    """Passes calls to the real LLM and keeps the usage of each call."""
    def __init__(self, llm: LLM):
        self.llm, self.last = llm, None

    def chat(self, messages, **kw):
        self.last = self.llm.chat(messages, **kw)
        return self.last


def highlights(vals: dict, unit: str) -> FinancialHighlights:
    fh = FinancialHighlights(company="x", unit=unit)
    for k, v in vals.items():
        setattr(fh, k, FieldValue(value=v))
    return fh


def expected_changes(p: dict) -> dict:
    out = {}
    for f, label in KEY_FIELDS:
        n, o = p["new"][f], p["old"][f]
        out[label] = None if n is None or o in (None, 0) else (n - o) / abs(o) * 100
    return out


def sentences(text: str) -> list[str]:
    t = re.sub(r"(\d)\.(\d)", r"\1<DOT>\2", text)
    parts = [s.replace("<DOT>", ".").strip() for s in re.split(r"(?<=[.!?])\s+", t)]
    return [s for s in parts if s]


def allowed_numbers(p: dict, rows: list[dict]) -> list[float]:
    vals = []
    for r in rows:
        for v in (r["new"], r["old"], r["change_pct"]):
            if v is not None:
                vals += [v, abs(v)]
    for txt in (p["period"], p["unit"]):
        vals += [float(x.replace(",", "")) for x in NUM.findall(txt)]
    return vals + [3.0]


def unsupported(text: str, allowed: list[float]) -> list[str]:
    bad = []
    for m in NUM.findall(text):
        x = float(m.replace(",", ""))
        if 1990 <= x <= 2100 and "." not in m:
            continue                                  # a year
        d = len(m.split(".")[1]) if "." in m else 0
        tol = 0.5 * 10 ** (-d) + 1e-9
        if not any(abs(abs(x) - abs(v)) <= tol for v in allowed):
            bad.append(m)
    return bad


def direction_errors(text: str, rows: list[dict]) -> list[str]:
    chg = {r["field"]: r["change_pct"] for r in rows}
    errs = []
    for s in sentences(text):
        low = s.lower()
        hits = [f for f, rx in FIELD_WORDS.items() if re.search(rx, low)]
        if "EPS" in hits and "Net profit" in hits and not re.search(r"\b(net profit|profit after tax|net income)\b", low):
            hits.remove("Net profit")                 # "earnings per share" alone is EPS
        if len(hits) != 1 or chg.get(hits[0]) is None:
            continue                                  # several figures in one sentence: not scored
        up, down = bool(re.search(UP, low)), bool(re.search(DOWN, low))
        c = chg[hits[0]]
        if (c > 0 and down and not up) or (c < 0 and up and not down):
            errs.append(f"{hits[0]} ({c:+.1f}%): {s}")
    return errs


def score(p: dict, rows: list[dict], text: str) -> dict:
    exp = expected_changes(p)
    change_ok = all((exp[r["field"]] is None and r["change_pct"] is None) or
                    (exp[r["field"]] is not None and r["change_pct"] is not None and
                     abs(exp[r["field"]] - r["change_pct"]) < 1e-6) for r in rows)
    bad = unsupported(text, allowed_numbers(p, rows))
    dirs = direction_errors(text, rows)
    low = text.lower()
    year = p["period"].split()[-1]
    return {
        "change_correct": change_ok,
        "faithful": not bad, "unsupported_numbers": bad,
        "direction_ok": not dirs, "direction_errors": dirs,
        "no_advice": not re.search(ADVICE, low),
        "mentions_period": year in text,
        "mentions_unit": bool(re.search(r"'000|thousand|million|billion|rupee|\brs\b|pkr|\bunits\b", low)),
        "sentences": len(sentences(text)),
    }


def run_one(p: dict, system: str, llm) -> dict:
    rows = compute_changes(highlights(p["new"], p["unit"]), highlights(p["old"], p["unit"]))
    t0 = time.perf_counter()
    full = summarise(llm, p["company"], p["period"], p["unit"], rows)
    secs = time.perf_counter() - t0
    facts_block = full.rfind("\n\n- ")
    # template: the whole alert is the facts list; api: score only the model's sentences
    text = full if llm is None else (full[:facts_block] if facts_block >= 0 else full)
    out = {"id": p["id"], "kind": p["kind"], "system": system, "text": text, "seconds": round(secs, 3),
           **score(p, rows, text)}
    if llm is not None and llm.last is not None:
        u = llm.last.usage
        out.update(tokens_in=u.tokens_in, tokens_out=u.tokens_out)
    return out


def call_with_retry(fn, tries=6):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:                       # 429 / 503 from the free tier: wait and retry
            msg = str(e)
            if i == tries - 1 or not any(k in msg for k in ("429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE", "overloaded")):
                raise
            time.sleep(min(60, 5 * 2 ** i))


def rate(rs: list[dict], key: str) -> float:
    return round(sum(bool(r[key]) for r in rs) / len(rs), 3) if rs else 0.0


def main(systems: list[str]) -> dict:
    pairs = [json.loads(l) for l in open(DATA / "alert_pairs.jsonl", encoding="utf-8")]
    s = get_settings()
    results, summary = [], {"n_pairs": len(pairs), "n_real": sum(p["kind"] == "real" for p in pairs),
                            "n_synthetic": sum(p["kind"] == "synthetic" for p in pairs)}
    for system in systems:
        llm = CountingLLM(LLM()) if system == "api" else None
        rs = []
        for i, p in enumerate(pairs, 1):
            r = call_with_retry(lambda: run_one(p, system, llm)) if llm else run_one(p, system, None)
            rs.append(r)
            flag = "" if r["faithful"] and r["direction_ok"] and r["no_advice"] else "  <-- check"
            print(f"[{system}] {i}/{len(pairs)} {p['id']}: faithful={r['faithful']} "
                  f"direction_ok={r['direction_ok']} advice={not r['no_advice']}{flag}")
            if llm:
                time.sleep(4.5)                       # stay under ~15 requests per minute
        results += rs
        name = f"api:{s.llm_model}" if system == "api" else "template"
        block = {k: rate(rs, k) for k in ("change_correct", "faithful", "direction_ok", "no_advice",
                                         "mentions_period", "mentions_unit")}
        block["faithful_real"] = rate([r for r in rs if r["kind"] == "real"], "faithful")
        block["faithful_synthetic"] = rate([r for r in rs if r["kind"] == "synthetic"], "faithful")
        block["three_sentences"] = rate([{"x": r["sentences"] == 3} for r in rs], "x") if llm else None
        block["n_unsupported_numbers"] = sum(len(r["unsupported_numbers"]) for r in rs)
        block["n_direction_errors"] = sum(len(r["direction_errors"]) for r in rs)
        if llm:
            secs = [r["seconds"] for r in rs]
            tin, tout = sum(r.get("tokens_in", 0) for r in rs), sum(r.get("tokens_out", 0) for r in rs)
            block.update(latency_p50_s=round(statistics.median(secs), 2),
                         latency_p95_s=round(percentile(secs, 95), 2),
                         tokens_in=tin, tokens_out=tout,
                         cost_usd=round(tin / 1e6 * s.price_in_per_m + tout / 1e6 * s.price_out_per_m, 5))
        summary[name] = block
        print(name, json.dumps(block))
    save_json(results, "alert_outputs.json")
    update_summary("alerts", summary)
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--systems", nargs="+", default=["template", "api"], choices=["template", "api"])
    main(ap.parse_args().systems)
