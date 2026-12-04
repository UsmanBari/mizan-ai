"""Run 30 evaluation questions against the live deployed Mizan API (D7).

Usage:
  python -u eval/run_deployed.py
  python -u eval/run_deployed.py --api-url https://mizan-ai-api-wap0.onrender.com --interval 15

Selects a stratified 30-question sample from eval/data/psx_qa_v2.jsonl
(10 lookup, 10 ratio, 5 cross_company, 5 unanswerable), performs a warm-up
health check + warm-up query to separate cold-start time, then sends the
30 questions spaced at --interval seconds (agent mode) and records HTTP status,
latency, refusal, fallback usage, cost, and GET /metrics afterwards.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import time
from datetime import datetime, timezone

import httpx

from common import DATA, RESULTS, percentile, save_json, update_summary

DEFAULT_API = "https://mizan-ai-api-wap0.onrender.com"
COUNTS = {"lookup": 10, "ratio": 10, "cross_company": 5, "unanswerable": 5}


def sample_questions(seed: int = 42) -> tuple[list[dict], dict]:
    qs = [json.loads(l) for l in (DATA / "psx_qa_v2.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    rng = random.Random(seed)
    picked: list[dict] = []
    for qtype, k in COUNTS.items():
        pool = [q for q in qs if q.get("type") == qtype]
        if len(pool) < k:
            raise ValueError(f"Expected >= {k} questions of type {qtype}, got {len(pool)}")
        picked.extend(rng.sample(pool, k))
    picked_ids = {q["id"] for q in picked}
    warmup = next(q for q in qs if q["id"] not in picked_ids and q.get("type") == "growth")
    return picked, warmup


def run(api_url: str, interval: float = 15.0, seed: int = 42, timeout: float = 120.0) -> dict:
    base = api_url.rstrip("/")
    questions, warmup_q = sample_questions(seed)

    with httpx.Client(timeout=timeout) as client:
        # 1) Cold-start / wake-up call (/health) + 1 warm-up /ask
        t0 = time.perf_counter()
        hr = client.get(f"{base}/health")
        cold_start_s = round(time.perf_counter() - t0, 3)
        print(f"health: HTTP {hr.status_code} in {cold_start_s:.2f}s -> {hr.text}", flush=True)
        hr.raise_for_status()

        t0 = time.perf_counter()
        wr = client.post(f"{base}/ask", json={"question": warmup_q["question"], "mode": "agent"})
        warmup_ask_s = round(time.perf_counter() - t0, 3)
        print(f"warmup ask ({warmup_q['id']}): HTTP {wr.status_code} in {warmup_ask_s:.2f}s", flush=True)
        if interval > 0:
            time.sleep(max(0.0, interval - warmup_ask_s))

        # 2) 30 measured warm requests (1 every `interval` seconds)
        records: list[dict] = []
        for idx, q in enumerate(questions, 1):
            start = time.perf_counter()
            rec: dict = {
                "index": idx,
                "id": q["id"],
                "type": q["type"],
                "question": q["question"],
                "http_status": None,
                "ok": False,
                "latency_s": None,
                "server_latency_s": None,
                "refused": False,
                "fallback_used": False,
                "fallback_model": None,
                "cost_usd": 0.0,
                "steps": 0,
                "error": None,
            }
            try:
                resp = client.post(f"{base}/ask", json={"question": q["question"], "mode": "agent"})
                lat = round(time.perf_counter() - start, 3)
                rec["http_status"] = resp.status_code
                rec["latency_s"] = lat
                if resp.status_code == 200:
                    body = resp.json()
                    rec["ok"] = True
                    rec["server_latency_s"] = body.get("latency_s")
                    rec["refused"] = bool(body.get("refused"))
                    rec["fallback_used"] = bool(body.get("fallback"))
                    rec["fallback_model"] = body.get("fallback_model")
                    rec["cost_usd"] = float(body.get("cost_usd") or 0.0)
                    rec["steps"] = int(body.get("steps") or 0)
                else:
                    rec["error"] = resp.text[:300]
            except Exception as e:
                rec["latency_s"] = round(time.perf_counter() - start, 3)
                rec["error"] = f"{type(e).__name__}: {e}"

            records.append(rec)
            print(
                f"[{idx:02d}/{len(questions)}] {q['type']:13s} HTTP {rec['http_status']} "
                f"lat={rec['latency_s']:.2f}s refused={rec['refused']} fallback={rec['fallback_used']} "
                f"cost=${rec['cost_usd']:.5f}" + (f" err={rec['error']}" if rec["error"] else ""),
                flush=True,
            )
            if idx < len(questions) and interval > 0:
                elapsed = time.perf_counter() - start
                if elapsed < interval:
                    time.sleep(interval - elapsed)

        # 3) Fetch GET /metrics from the deployed server
        mr = client.get(f"{base}/metrics")
        api_metrics = mr.json() if mr.status_code == 200 else {"http_status": mr.status_code, "error": mr.text[:200]}

    n = len(records)
    ok_rows = [r for r in records if r["ok"]]
    warm_lats = [r["latency_s"] for r in ok_rows if r["latency_s"] is not None]
    all_lats = [r["latency_s"] for r in records if r["latency_s"] is not None]
    costs = [r["cost_usd"] for r in ok_rows]

    summary = {
        "api_url": base,
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "n": n,
        "breakdown": COUNTS,
        "success_count": len(ok_rows),
        "failure_count": n - len(ok_rows),
        "success_rate": round(len(ok_rows) / n, 3) if n else 0.0,
        "failure_rate": round((n - len(ok_rows)) / n, 3) if n else 0.0,
        "fallback_count": sum(1 for r in records if r["fallback_used"]),
        "fallback_rate": round(sum(1 for r in records if r["fallback_used"]) / len(ok_rows), 3) if ok_rows else 0.0,
        "refusal_count": sum(1 for r in ok_rows if r["refused"]),
        "refusal_rate": round(sum(1 for r in ok_rows if r["refused"]) / len(ok_rows), 3) if ok_rows else 0.0,
        "cold_start_s": cold_start_s,
        "warmup_ask_s": warmup_ask_s,
        "latency_p50_s": round(percentile(warm_lats or all_lats, 0.50), 3),
        "latency_p95_s": round(percentile(warm_lats or all_lats, 0.95), 3),
        "mean_cost_per_request_usd": round(statistics.mean(costs), 6) if costs else 0.0,
        "api_metrics": api_metrics,
    }
    payload = {"summary": summary, "requests": records}
    out_path = save_json(payload, "deployed_metrics.json")
    update_summary("deployed", summary)
    print(f"\nSaved {out_path} and updated summary.json['deployed']:\n{json.dumps(summary, indent=2)}", flush=True)
    return payload


def main() -> None:
    ap = argparse.ArgumentParser(description="Measure deployed Mizan API latency, reliability, fallback, and cost")
    ap.add_argument("--api-url", default=DEFAULT_API)
    ap.add_argument("--interval", type=float, default=15.0)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--timeout", type=float, default=120.0)
    a = ap.parse_args()
    run(a.api_url, interval=a.interval, seed=a.seed, timeout=a.timeout)


if __name__ == "__main__":
    main()
