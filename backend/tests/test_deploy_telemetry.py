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
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("MIZAN_LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("MIZAN_LANGFUSE_SECRET_KEY", raising=False)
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

    batches = []
    monkeypatch.setattr(telemetry, "_emit", lambda events, async_send=True: batches.append(events))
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

    assert len(batches) == 1
    types = [e["type"] for e in batches[0]]
    assert "trace-create" in types
    assert "generation-create" in types
    assert "span-create" in types
    gen = next(e for e in batches[0] if e["type"] == "generation-create")
    assert gen["body"]["metadata"]["prompt_version"] == PROMPT_VERSION
    assert gen["body"]["metadata"]["mode"] == "agent"


def test_groq_fallback_on_primary_failure(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_dummy")
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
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
