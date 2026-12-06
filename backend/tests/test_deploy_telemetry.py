"""Tests for deployment readiness: demo store loading, Langfuse tracing, and Groq fallback."""
from __future__ import annotations

import gzip
import pickle
from pathlib import Path
from types import SimpleNamespace

import pytest

from mizan import telemetry
from mizan.agent.engine import QAEngine
from mizan.agent.prompts import PROMPT_VERSION
from mizan.config import get_settings
from mizan.llm import LLM
from mizan.retrieval.retrievers import build_retriever
from mizan.store import MemoryStore


def test_demo_store_archive_loads():
    gz_path = Path(__file__).resolve().parents[1] / "demo_store.pkl.gz"
    assert gz_path.exists(), "backend/demo_store.pkl.gz must be baked into repo for HF Space deploy"
    with gzip.open(gz_path, "rb") as f:
        s = pickle.load(f)
    assert isinstance(s, MemoryStore)
    assert len(s.list_documents()) == 9
    assert len(s.get_facts()) >= 100
    assert len(s.chunks()) > 4000


def test_langfuse_noop_when_missing(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "")
    monkeypatch.setenv("MIZAN_LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("MIZAN_LANGFUSE_SECRET_KEY", "")
    get_settings.cache_clear()
    called = []
    monkeypatch.setattr(telemetry.httpx, "post", lambda *a, **k: called.append(a))

    assert telemetry.is_enabled() is False
    telemetry.log_llm_call(model="gemini-3.5-flash-lite", prompt_version=PROMPT_VERSION, mode="agent")
    telemetry.log_tool_call(name="compute_ratio", step=1, ok=True)
    with telemetry.trace_context("agent", PROMPT_VERSION, "test"):
        pass
    assert called == []


def test_langfuse_emits_trace_generation_and_tool(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://cloud.langfuse.com")
    get_settings.cache_clear()

    spans_sent = []
    monkeypatch.setattr(telemetry, "_emit", lambda spans, async_send=True: spans_sent.append(spans))
    assert telemetry.is_enabled() is True

    with telemetry.trace_context("agent", PROMPT_VERSION, "revenue?") as tctx:
        telemetry.log_llm_call(
            model="gemini-3.5-flash-lite",
            prompt_version=PROMPT_VERSION,
            mode="agent",
            latency_s=0.42,
            tokens_in=100,
            tokens_out=25,
            cost_usd=0.0001,
            error=None,
            fallback=False,
        )
        telemetry.log_tool_call(
            name="compute_ratio",
            step=1,
            ok=True,
            latency_s=0.01,
            prompt_version=PROMPT_VERSION,
            mode="agent",
            model="gemini-3.5-flash-lite",
        )
        tctx["latency_s"] = 0.45

    assert len(spans_sent) == 1
    names = [s["name"] for s in spans_sent[0]]
    assert "mizan.agent" in names
    assert "llm.chat" in names
    assert "tool.compute_ratio" in names
    gen = next(s for s in spans_sent[0] if s["name"] == "llm.chat")
    attr_map = {a["key"]: a["value"] for a in gen["attributes"]}
    assert attr_map["langfuse.observation.type"]["stringValue"] == "generation"
    assert attr_map["langfuse.observation.metadata.prompt_version"]["stringValue"] == PROMPT_VERSION
    assert attr_map["langfuse.observation.metadata.mode"]["stringValue"] == "agent"


def test_groq_fallback_on_primary_failure(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_dummy")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "")
    monkeypatch.setenv("MIZAN_LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("MIZAN_LANGFUSE_SECRET_KEY", "")
    get_settings.cache_clear()

    primary = LLM(base_url="https://generativelanguage.googleapis.com/v1beta/openai/", api_key="gem", model="gemini-3.5-flash-lite")

    def boom(**kwargs):
        raise RuntimeError("Error code: 429")

    monkeypatch.setattr(primary.client.chat.completions, "create", boom)

    fake_msg = SimpleNamespace(content='{"answer": "Revenue was Rs 100.", "citations": []}', tool_calls=[])
    fake_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=fake_msg)],
        usage=SimpleNamespace(prompt_tokens=200, completion_tokens=30),
    )
    fb = primary._get_groq_fallback()
    assert fb is not None
    monkeypatch.setattr(fb.client.chat.completions, "create", lambda **kw: fake_resp)

    store = MemoryStore()
    eng = QAEngine(store, build_retriever(store, "bm25"), primary)
    ans = eng.answer("What was revenue?", mode="closed_book")
    assert ans.fallback is True
    assert ans.fallback_model == fb.model
    assert "100" in ans.answer
    assert ans.cost_usd > 0


def test_retriever_kind_bm25x_override(monkeypatch):
    from mizan import services
    from mizan.retrieval.query import ExpandedRetriever

    monkeypatch.setenv("MIZAN_RETRIEVER_KIND", "bm25x")
    get_settings.cache_clear()
    monkeypatch.setattr(services, "get_store", lambda: MemoryStore())
    services.reset_retriever()
    retr = services.get_retriever()
    assert isinstance(retr, ExpandedRetriever)
    assert retr.name == "bm25x"
    services.reset_retriever()


def test_error_detail_includes_response_body():
    from mizan.llm import _error_detail

    exc = RuntimeError("Error code: 400")
    exc.response = SimpleNamespace(text='[{"error": {"message": "User location is not supported"}}]')
    detail = _error_detail(exc)
    assert "Error code: 400" in detail
    assert "User location is not supported" in detail
