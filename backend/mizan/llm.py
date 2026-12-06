"""Thin wrapper over any OpenAI-compatible chat endpoint.

Works with Gemini (OpenAI-compatible endpoint), Groq, OpenAI and a local Ollama
server, so "API model vs local model" is just a config change. Adds retries,
token/cost accounting and robust JSON parsing.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from .agent.prompts import PROMPT_VERSION
from .config import MODEL_PRICES, get_settings
from .telemetry import current_context, log_llm_call

log = logging.getLogger("mizan.llm")

T = TypeVar("T", bound=BaseModel)


@dataclass
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0
    calls: int = 0
    seconds: float = 0.0
    cost_usd: float = 0.0
    fallback: bool = False
    fallback_model: Optional[str] = None

    def add(self, other: "Usage") -> None:
        self.tokens_in += other.tokens_in
        self.tokens_out += other.tokens_out
        self.calls += other.calls
        self.seconds += other.seconds
        self.cost_usd += other.cost_usd
        if other.fallback:
            self.fallback = True
            self.fallback_model = other.fallback_model or self.fallback_model

    def cost(self, price_in: float, price_out: float) -> float:
        if self.cost_usd > 0:
            return self.cost_usd
        return self.tokens_in / 1e6 * price_in + self.tokens_out / 1e6 * price_out


@dataclass
class LLMReply:
    content: str
    tool_calls: list[dict] = field(default_factory=list)   # [{"id","name","arguments"(dict)}]
    usage: Usage = field(default_factory=Usage)
    raw_message: Optional[dict] = None
    fallback: bool = False
    model: str = ""


def _error_detail(exc: Exception, limit: int = 300) -> str:
    """Include raw HTTP error body when the OpenAI SDK omits JSON-list responses."""
    msg = str(exc)
    body = getattr(getattr(exc, "response", None), "text", None)
    if isinstance(body, str) and body.strip() and body.strip() not in msg:
        msg = f"{msg} | {' '.join(body.split())}"
    return msg[:limit]


class LLM:
    def __init__(self, base_url: str | None = None, api_key: str | None = None,
                 model: str | None = None, price_in: float | None = None,
                 price_out: float | None = None) -> None:
        from openai import OpenAI
        s = get_settings()
        self.base_url = base_url or s.llm_base_url
        self.model = model or s.llm_model
        default_prices = MODEL_PRICES.get(self.model)
        if price_in is not None:
            self.price_in = price_in
        elif default_prices and (s.price_in_per_m, s.price_out_per_m) == MODEL_PRICES["gemini-3.5-flash-lite"]:
            self.price_in = default_prices[0]
        else:
            self.price_in = s.price_in_per_m
        if price_out is not None:
            self.price_out = price_out
        elif default_prices and (s.price_in_per_m, s.price_out_per_m) == MODEL_PRICES["gemini-3.5-flash-lite"]:
            self.price_out = default_prices[1]
        else:
            self.price_out = s.price_out_per_m
        self.client = OpenAI(base_url=self.base_url,
                             api_key=api_key or s.llm_api_key or "not-needed",
                             timeout=s.llm_timeout_s, max_retries=s.llm_max_retries)
        self.total = Usage()
        self._fallback_llm: Optional["LLM"] = None

    def _get_groq_fallback(self) -> Optional["LLM"]:
        s = get_settings()
        groq_key = (os.environ.get("GROQ_API_KEY") or s.groq_api_key or "").strip()
        if not groq_key or "api.groq.com" in (self.base_url or ""):
            return None
        if self._fallback_llm is None:
            self._fallback_llm = LLM(
                base_url=s.groq_base_url,
                api_key=groq_key,
                model=s.groq_model,
            )
        return self._fallback_llm

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             temperature: float = 0.0, max_tokens: int = 1500, json_mode: bool = False,
             _allow_fallback: bool = True) -> LLMReply:
        kwargs: dict[str, Any] = dict(model=self.model, messages=messages,
                                      temperature=temperature, max_tokens=max_tokens)
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        t0 = time.perf_counter()
        tctx = current_context()
        pv = tctx.get("prompt_version") or PROMPT_VERSION
        mode = tctx.get("mode")
        try:
            resp = self.client.chat.completions.create(**kwargs)
        except Exception as e:
            el = str(e).lower()
            if tools and "tool" in el and ("400" in el or "parse" in el or "tool_use_failed" in el):
                fallback_kw = {k: v for k, v in kwargs.items() if k not in ("tools", "tool_choice")}
                resp = self.client.chat.completions.create(**fallback_kw)
            elif json_mode and "json" in el and ("400" in el or "json_validate_failed" in el):
                fallback_kw = {k: v for k, v in kwargs.items() if k != "response_format"}
                resp = self.client.chat.completions.create(**fallback_kw)
            else:
                dt_err = time.perf_counter() - t0
                fb = self._get_groq_fallback() if _allow_fallback else None
                err_detail = _error_detail(e)
                log_llm_call(
                    model=self.model, prompt_version=pv, mode=mode, latency_s=dt_err,
                    error=err_detail, fallback=bool(fb),
                )
                if fb is not None:
                    log.warning("Primary LLM (%s) failed (%s); retrying once with Groq fallback (%s)",
                                self.model, err_detail[:220], fb.model)
                    rep = fb.chat(messages, tools=tools, temperature=temperature,
                                  max_tokens=max_tokens, json_mode=json_mode, _allow_fallback=False)
                    rep.fallback = True
                    rep.model = fb.model
                    rep.usage.fallback = True
                    rep.usage.fallback_model = fb.model
                    self.total.add(rep.usage)
                    return rep
                raise
        dt = time.perf_counter() - t0
        msg = resp.choices[0].message
        if tools and not (msg.content or "").strip() and not msg.tool_calls:
            # Reasoning models on OpenAI-compatible endpoints (e.g. Groq gpt-oss) can
            # emit an empty content/tool response when attempting final_answer; re-run without tools.
            fallback_kw = {k: v for k, v in kwargs.items() if k not in ("tools", "tool_choice")}
            fallback_kw["max_tokens"] = max(fallback_kw.get("max_tokens", 1500), 3000)
            fallback_kw["messages"] = list(messages) + [
                {"role": "user", "content": "State the final answer concisely from the tool results above, with values and units."}
            ]
            resp2 = self.client.chat.completions.create(**fallback_kw)
            msg = resp2.choices[0].message
            u_extra_in = getattr(resp.usage, "prompt_tokens", 0) or 0
            u_extra_out = getattr(resp.usage, "completion_tokens", 0) or 0
            t_in = (getattr(resp2.usage, "prompt_tokens", 0) or 0) + u_extra_in
            t_out = (getattr(resp2.usage, "completion_tokens", 0) or 0) + u_extra_out
            c_usd = t_in / 1e6 * self.price_in + t_out / 1e6 * self.price_out
            u = Usage(tokens_in=t_in, tokens_out=t_out, calls=2, seconds=time.perf_counter() - t0, cost_usd=c_usd)
            self.total.add(u)
            log_llm_call(
                model=self.model, prompt_version=pv, mode=mode, latency_s=u.seconds,
                tokens_in=t_in, tokens_out=t_out, cost_usd=c_usd, fallback=not _allow_fallback,
            )
            return LLMReply(content=msg.content or "", tool_calls=[], usage=u,
                            raw_message={"role": "assistant", "content": msg.content or ""},
                            fallback=not _allow_fallback, model=self.model)
        t_in = getattr(resp.usage, "prompt_tokens", 0) or 0
        t_out = getattr(resp.usage, "completion_tokens", 0) or 0
        c_usd = t_in / 1e6 * self.price_in + t_out / 1e6 * self.price_out
        u = Usage(tokens_in=t_in, tokens_out=t_out, calls=1, seconds=dt, cost_usd=c_usd)
        self.total.add(u)
        log_llm_call(
            model=self.model, prompt_version=pv, mode=mode, latency_s=dt,
            tokens_in=t_in, tokens_out=t_out, cost_usd=c_usd, fallback=not _allow_fallback,
        )
        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_raw": tc.function.arguments}
            calls.append({"id": tc.id, "name": tc.function.name, "arguments": args})
        raw = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            # Keep every field the provider returned, not just id/name/arguments.
            # Gemini 3.x attaches a "thought signature" (extra_content) to each tool
            # call and rejects the next request with HTTP 400 if it is not sent back.
            raw["tool_calls"] = [tc.model_dump(exclude_none=True) for tc in msg.tool_calls]
            for tc in raw["tool_calls"]:
                tc.setdefault("type", "function")
        return LLMReply(content=msg.content or "", tool_calls=calls, usage=u, raw_message=raw,
                        fallback=not _allow_fallback, model=self.model)

    def structured(self, messages: list[dict], schema: Type[T], retries: int = 2,
                   max_tokens: int = 2000) -> tuple[Optional[T], Usage, Optional[str]]:
        """Ask for JSON matching `schema`; validate with Pydantic; on failure send the
        validation error back and retry. Returns (object|None, usage, error)."""
        usage = Usage()
        msgs = list(messages)
        err = None
        for _ in range(retries + 1):
            reply = self.chat(msgs, json_mode=True, max_tokens=max_tokens)
            usage.add(reply.usage)
            try:
                return schema.model_validate(extract_json(reply.content)), usage, None
            except (ValidationError, ValueError) as e:
                err = str(e)[:800]
                msgs = msgs + [{"role": "assistant", "content": reply.content},
                               {"role": "user", "content": f"That JSON was invalid: {err}\n"
                                                           "Return ONLY corrected JSON."}]
        return None, usage, err


def extract_json(text: str) -> Any:
    """Parse JSON even if the model wrapped it in ```json fences or added prose."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = min([i for i in (text.find("{"), text.find("[")) if i != -1], default=-1)
        end = max(text.rfind("}"), text.rfind("]"))
        if start == -1 or end <= start:
            raise ValueError("no JSON object found in model output")
        return json.loads(text[start:end + 1])
