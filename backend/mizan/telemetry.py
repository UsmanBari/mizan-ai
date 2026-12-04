"""Lightweight Langfuse Cloud v4 OTLP/HTTP JSON tracing (no-op when keys are missing)."""
from __future__ import annotations

import contextvars
import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Optional

import httpx

from .config import get_settings

log = logging.getLogger("mizan.telemetry")

_trace_ctx: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "mizan_langfuse_trace", default=None
)


def _now_ns() -> int:
    return time.time_ns()


def _otel_attr(key: str, val: Any) -> dict[str, Any]:
    if isinstance(val, bool):
        return {"key": key, "value": {"boolValue": val}}
    if isinstance(val, int):
        return {"key": key, "value": {"intValue": str(val)}}
    if isinstance(val, float):
        return {"key": key, "value": {"doubleValue": val}}
    if isinstance(val, list):
        return {"key": key, "value": {"arrayValue": {"values": [{"stringValue": str(x)} for x in val]}}}
    return {"key": key, "value": {"stringValue": str(val)}}


def _attrs_from_dict(d: dict[str, Any]) -> list[dict[str, Any]]:
    return [_otel_attr(k, v) for k, v in d.items() if v is not None]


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


def _post_spans(spans: list[dict[str, Any]]) -> None:
    if not spans:
        return
    pk, sk, host = _langfuse_creds()
    if not (pk and sk):
        return
    payload = {
        "resourceSpans": [{
            "resource": {"attributes": _attrs_from_dict({"service.name": "mizan-ai"})},
            "scopeSpans": [{"scope": {"name": "mizan.telemetry"}, "spans": spans}],
        }]
    }
    try:
        r = httpx.post(
            f"{host}/api/public/otel/v1/traces",
            auth=(pk, sk),
            json=payload,
            timeout=5.0,
        )
        if r.status_code >= 400:
            log.debug("Langfuse OTLP returned %s: %s", r.status_code, r.text[:200])
    except Exception as e:
        log.debug("Langfuse OTLP skipped: %s", e)


def _emit(spans: list[dict[str, Any]], async_send: bool = True) -> None:
    if not spans or not is_enabled():
        return
    if async_send:
        t = threading.Thread(target=_post_spans, args=(list(spans),), daemon=True)
        t.start()
    else:
        _post_spans(spans)


def current_context() -> dict[str, Any]:
    return dict(_trace_ctx.get() or {})


@contextmanager
def trace_context(mode: str, prompt_version: str, question: str = ""):
    """Open an OTel trace context for one QA request; flushes spans on exit."""
    ctx: dict[str, Any] = {
        "trace_id": uuid.uuid4().hex,
        "root_span_id": uuid.uuid4().hex[:16],
        "mode": mode,
        "prompt_version": prompt_version,
        "question": question[:500],
        "start_ns": _now_ns(),
        "spans": [],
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
            end_ns = _now_ns()
            tags = [ctx["mode"], ctx["prompt_version"]] + (["fallback"] if ctx["fallback"] else [])
            root_attrs = _attrs_from_dict({
                "langfuse.trace.name": f"mizan.{ctx['mode']}",
                "langfuse.trace.input": ctx["question"],
                "langfuse.trace.tags": tags,
                "langfuse.observation.type": "agent" if ctx["mode"] == "agent" else "chain",
                "langfuse.observation.level": "ERROR" if ctx["error"] else "DEFAULT",
                "langfuse.observation.status_message": ctx["error"],
                "langfuse.observation.metadata.prompt_version": ctx["prompt_version"],
                "langfuse.observation.metadata.mode": ctx["mode"],
                "langfuse.observation.metadata.model": ctx["model"],
                "langfuse.observation.metadata.latency_s": ctx["latency_s"],
                "langfuse.observation.metadata.tokens_in": ctx["tokens_in"],
                "langfuse.observation.metadata.tokens_out": ctx["tokens_out"],
                "langfuse.observation.metadata.cost_usd": ctx["cost_usd"],
                "langfuse.observation.metadata.error": ctx["error"],
                "langfuse.observation.metadata.fallback": ctx["fallback"],
                "langfuse.observation.metadata.fallback_model": ctx["fallback_model"],
            })
            root_span = {
                "traceId": ctx["trace_id"],
                "spanId": ctx["root_span_id"],
                "name": f"mizan.{ctx['mode']}",
                "kind": 1,
                "startTimeUnixNano": str(ctx["start_ns"]),
                "endTimeUnixNano": str(max(end_ns, ctx["start_ns"])),
                "attributes": root_attrs,
                "status": {"code": 2, "message": ctx["error"]} if ctx["error"] else {"code": 1},
            }
            _emit([root_span] + ctx["spans"])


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
    tid = ctx["trace_id"] if ctx else uuid.uuid4().hex
    parent_id = ctx["root_span_id"] if ctx else None
    eff_mode = mode or (ctx["mode"] if ctx else "direct")
    eff_pv = prompt_version or (ctx["prompt_version"] if ctx else "unknown")
    end_ns = _now_ns()
    start_ns = max(0, end_ns - int(max(latency_s, 0.0) * 1e9))
    attrs = _attrs_from_dict({
        "langfuse.observation.type": "generation",
        "langfuse.observation.model.name": model,
        "gen_ai.request.model": model,
        "gen_ai.usage.input_tokens": tokens_in,
        "gen_ai.usage.output_tokens": tokens_out,
        "langfuse.observation.usage_details": json.dumps({"input": tokens_in, "output": tokens_out}),
        "langfuse.observation.cost_details": json.dumps({"total": round(cost_usd, 6)}),
        "langfuse.observation.level": "ERROR" if error else "DEFAULT",
        "langfuse.observation.status_message": error[:500] if error else None,
        "langfuse.observation.metadata.prompt_version": eff_pv,
        "langfuse.observation.metadata.mode": eff_mode,
        "langfuse.observation.metadata.latency_s": round(latency_s, 3),
        "langfuse.observation.metadata.cost_usd": round(cost_usd, 6),
        "langfuse.observation.metadata.error": error,
        "langfuse.observation.metadata.fallback": fallback,
    })
    span: dict[str, Any] = {
        "traceId": tid,
        "spanId": uuid.uuid4().hex[:16],
        "name": "llm.chat",
        "kind": 3,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(end_ns),
        "attributes": attrs,
        "status": {"code": 2, "message": error[:500]} if error else {"code": 1},
    }
    if parent_id:
        span["parentSpanId"] = parent_id
    if ctx is not None:
        ctx["spans"].append(span)
        ctx["model"] = model
        if fallback:
            ctx["fallback"] = True
            ctx["fallback_model"] = model
    else:
        _emit([span])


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
    tid = ctx["trace_id"] if ctx else uuid.uuid4().hex
    parent_id = ctx["root_span_id"] if ctx else None
    end_ns = _now_ns()
    start_ns = max(0, end_ns - int(max(latency_s, 0.0) * 1e9))
    attrs = _attrs_from_dict({
        "langfuse.observation.type": "tool",
        "langfuse.observation.level": "DEFAULT" if ok else "ERROR",
        "langfuse.observation.status_message": error[:500] if error else None,
        "langfuse.observation.metadata.tool": name,
        "langfuse.observation.metadata.step": step,
        "langfuse.observation.metadata.ok": ok,
        "langfuse.observation.metadata.latency_s": round(latency_s, 3),
        "langfuse.observation.metadata.prompt_version": prompt_version or (ctx["prompt_version"] if ctx else "unknown"),
        "langfuse.observation.metadata.mode": mode or (ctx["mode"] if ctx else "agent"),
        "langfuse.observation.metadata.model": model or (ctx["model"] if ctx else None),
        "langfuse.observation.metadata.error": error,
        "langfuse.observation.metadata.fallback": bool(ctx["fallback"]) if ctx else False,
    })
    span: dict[str, Any] = {
        "traceId": tid,
        "spanId": uuid.uuid4().hex[:16],
        "name": f"tool.{name}",
        "kind": 1,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(end_ns),
        "attributes": attrs,
        "status": {"code": 1} if ok else {"code": 2, "message": (error or "tool failed")[:500]},
    }
    if parent_id:
        span["parentSpanId"] = parent_id
    if ctx is not None:
        ctx["spans"].append(span)
    else:
        _emit([span])
