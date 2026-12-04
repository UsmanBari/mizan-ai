"""Lightweight Langfuse free-cloud tracing (no-op when keys are missing)."""
from __future__ import annotations

import contextvars
import logging
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from .config import get_settings

log = logging.getLogger("mizan.telemetry")

_trace_ctx: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "mizan_langfuse_trace", default=None
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _langfuse_creds() -> tuple[str, str, str]:
    s = get_settings()
    pk = (os.environ.get("LANGFUSE_PUBLIC_KEY") or s.langfuse_public_key or "").strip()
    sk = (os.environ.get("LANGFUSE_SECRET_KEY") or s.langfuse_secret_key or "").strip()
    host = (
        os.environ.get("LANGFUSE_HOST")
        or os.environ.get("LANGFUSE_BASE_URL")
        or s.langfuse_host
        or "https://cloud.langfuse.com"
    ).rstrip("/")
    return pk, sk, host


def is_enabled() -> bool:
    pk, sk, _ = _langfuse_creds()
    return bool(pk and sk)


def _post_batch(events: list[dict[str, Any]]) -> None:
    if not events:
        return
    pk, sk, host = _langfuse_creds()
    if not (pk and sk):
        return
    try:
        httpx.post(
            f"{host}/api/public/ingestion",
            auth=(pk, sk),
            json={"batch": events},
            timeout=5.0,
        )
    except Exception as e:
        log.debug("Langfuse ingestion skipped: %s", e)


def _emit(events: list[dict[str, Any]], async_send: bool = True) -> None:
    if not events or not is_enabled():
        return
    if async_send:
        t = threading.Thread(target=_post_batch, args=(list(events),), daemon=True)
        t.start()
    else:
        _post_batch(events)


def current_context() -> dict[str, Any]:
    return dict(_trace_ctx.get() or {})


@contextmanager
def trace_context(mode: str, prompt_version: str, question: str = ""):
    """Open a trace context for one QA request; flushes trace metadata on exit."""
    ctx: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "mode": mode,
        "prompt_version": prompt_version,
        "question": question[:500],
        "start_iso": _now_iso(),
        "events": [],
        "model": None,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd": 0.0,
        "latency_s": 0.0,
        "error": None,
        "fallback": False,
        "fallback_model": None,
    }
    token = _trace_ctx.set(ctx)
    try:
        yield ctx
    finally:
        _trace_ctx.reset(token)
        if is_enabled():
            meta = {
                "prompt_version": ctx["prompt_version"],
                "mode": ctx["mode"],
                "model": ctx["model"],
                "latency_s": ctx["latency_s"],
                "tokens_in": ctx["tokens_in"],
                "tokens_out": ctx["tokens_out"],
                "cost_usd": ctx["cost_usd"],
                "error": ctx["error"],
                "fallback": ctx["fallback"],
                "fallback_model": ctx["fallback_model"],
            }
            trace_event = {
                "id": str(uuid.uuid4()),
                "timestamp": _now_iso(),
                "type": "trace-create",
                "body": {
                    "id": ctx["trace_id"],
                    "name": f"mizan.{ctx['mode']}",
                    "input": ctx["question"],
                    "metadata": meta,
                    "tags": [ctx["mode"], ctx["prompt_version"]]
                    + (["fallback"] if ctx["fallback"] else []),
                },
            }
            _emit([trace_event] + ctx["events"])


def log_llm_call(
    *,
    model: str,
    prompt_version: str,
    mode: str | None = None,
    latency_s: float = 0.0,
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: float = 0.0,
    error: str | None = None,
    fallback: bool = False,
) -> None:
    if not is_enabled():
        return
    ctx = _trace_ctx.get()
    tid = ctx["trace_id"] if ctx else str(uuid.uuid4())
    eff_mode = mode or (ctx["mode"] if ctx else "direct")
    eff_pv = prompt_version or (ctx["prompt_version"] if ctx else "unknown")
    ev = {
        "id": str(uuid.uuid4()),
        "timestamp": _now_iso(),
        "type": "generation-create",
        "body": {
            "id": str(uuid.uuid4()),
            "traceId": tid,
            "name": "llm.chat",
            "model": model,
            "usage": {
                "input": tokens_in,
                "output": tokens_out,
                "total": tokens_in + tokens_out,
                "unit": "TOKENS",
            },
            "level": "ERROR" if error else "DEFAULT",
            "statusMessage": error[:500] if error else None,
            "metadata": {
                "prompt_version": eff_pv,
                "mode": eff_mode,
                "latency_s": round(latency_s, 3),
                "cost_usd": round(cost_usd, 6),
                "error": error,
                "fallback": fallback,
            },
        },
    }
    if ctx is not None:
        ctx["events"].append(ev)
        ctx["model"] = model
        if fallback:
            ctx["fallback"] = True
            ctx["fallback_model"] = model
    else:
        trace_ev = {
            "id": str(uuid.uuid4()),
            "timestamp": _now_iso(),
            "type": "trace-create",
            "body": {"id": tid, "name": f"mizan.{eff_mode}", "metadata": ev["body"]["metadata"]},
        }
        _emit([trace_ev, ev])


def log_tool_call(
    *,
    name: str,
    step: int,
    ok: bool,
    latency_s: float = 0.0,
    error: str | None = None,
    prompt_version: str | None = None,
    mode: str | None = None,
    model: str | None = None,
) -> None:
    if not is_enabled():
        return
    ctx = _trace_ctx.get()
    tid = ctx["trace_id"] if ctx else str(uuid.uuid4())
    ev = {
        "id": str(uuid.uuid4()),
        "timestamp": _now_iso(),
        "type": "span-create",
        "body": {
            "id": str(uuid.uuid4()),
            "traceId": tid,
            "name": f"tool.{name}",
            "level": "DEFAULT" if ok else "ERROR",
            "statusMessage": error[:500] if error else None,
            "metadata": {
                "tool": name,
                "step": step,
                "ok": ok,
                "latency_s": round(latency_s, 3),
                "prompt_version": prompt_version or (ctx["prompt_version"] if ctx else "unknown"),
                "mode": mode or (ctx["mode"] if ctx else "agent"),
                "model": model or (ctx["model"] if ctx else None),
                "error": error,
                "fallback": bool(ctx["fallback"]) if ctx else False,
            },
        },
    }
    if ctx is not None:
        ctx["events"].append(ev)
    else:
        _emit([ev])
