"""Follow-up questions in one analysis session (supervisor feedback point 12).

A session keeps the last 3 question/answer turns for 2 hours. Before the next
question is answered, code (not the LLM) writes a short summary of those turns:
which company, period and basis they were about, and which figures were
reported or calculated. That summary is sent with the new question, so "it",
"that" and "why did it go up?" resolve to the right company and year.

Deterministic and in memory: a restart forgets sessions, which only means the
next question starts a fresh analysis.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field

MAX_TURNS = 3
TTL_S = 2 * 60 * 60
MAX_SESSIONS = 2000


@dataclass
class Turn:
    question: str
    answer: str
    symbols: list[str] = field(default_factory=list)
    periods: list[str] = field(default_factory=list)
    basis: str | None = None
    figures: list[str] = field(default_factory=list)     # "net_profit 2026-06-30 = 49,630,724 (p. 275)"


@dataclass
class Session:
    turns: list[Turn] = field(default_factory=list)
    touched: float = field(default_factory=time.time)


class SessionStore:
    def __init__(self, ttl_s: float = TTL_S, max_turns: int = MAX_TURNS) -> None:
        self.ttl_s, self.max_turns = ttl_s, max_turns
        self._s: dict[str, Session] = {}
        self._lock = threading.Lock()

    def _expire(self, now: float) -> None:
        for k in [k for k, v in self._s.items() if now - v.touched > self.ttl_s]:
            del self._s[k]
        if len(self._s) > MAX_SESSIONS:          # drop the oldest if someone floods us
            for k, _ in sorted(self._s.items(), key=lambda kv: kv[1].touched)[: len(self._s) - MAX_SESSIONS]:
                del self._s[k]

    def turns(self, sid: str | None) -> list[Turn]:
        if not sid:
            return []
        with self._lock:
            now = time.time()
            self._expire(now)
            s = self._s.get(sid)
            return list(s.turns) if s else []

    def add(self, sid: str | None, turn: Turn) -> None:
        if not sid:
            return
        with self._lock:
            now = time.time()
            self._expire(now)
            s = self._s.setdefault(sid, Session())
            s.turns = (s.turns + [turn])[-self.max_turns:]
            s.touched = now

    def clear(self, sid: str) -> None:
        with self._lock:
            self._s.pop(sid, None)


_STORE: SessionStore | None = None


def get_sessions() -> SessionStore:
    global _STORE
    if _STORE is None:
        _STORE = SessionStore()
    return _STORE


def _num(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{f:,.2f}" if abs(f) < 1000 and not f.is_integer() else f"{f:,.0f}"


def turn_from_answer(question: str, ans) -> Turn:
    """What the next question needs to know about this answer, read from its
    structured parts (citations, reported figures, calculated values)."""
    symbols, periods, figures = [], [], []

    def add(lst, v):
        if v and v not in lst:
            lst.append(v)
    for c in (getattr(ans, "citations", None) or []):
        add(symbols, str(getattr(c, "doc_id", "")).split("_")[0])
    for r in (getattr(ans, "reported_figures", None) or []):
        if not isinstance(r, dict):
            continue
        add(periods, str(r.get("period") or ""))
        if r.get("doc_id"):
            add(symbols, str(r["doc_id"]).split("_")[0])
        page = f" (p. {r['page']})" if r.get("page") else ""
        figures.append(f"{r.get('field', 'value')} {r.get('period', '')} = {_num(r.get('value'))}{page}".strip())
    for c in (getattr(ans, "calculated_values", None) or []):
        if not isinstance(c, dict):
            continue
        for o in c.get("operands") or []:
            if isinstance(o, dict):
                add(periods, str(o.get("period") or ""))
                if o.get("doc_id"):
                    add(symbols, str(o["doc_id"]).split("_")[0])
        figures.append(f"{c.get('name', 'calculation')} = {c.get('formula', '')} = {_num(c.get('result'))}")
    short = re.sub(r"\s+", " ", getattr(ans, "answer", "") or "")[:300]
    return Turn(question=question.strip()[:300], answer=short, symbols=[s for s in symbols if s],
                periods=[p for p in periods if p], basis=getattr(ans, "basis", None), figures=figures[:8])


WHY_RE = re.compile(r"^\s*(why|what (caused|drove|led to|explains)|reason|how come)\b|\b(reason|cause[sd]?|driver[s]?)\b", re.I)


def context_block(turns: list[Turn], question: str) -> str:
    """The text sent ahead of a follow-up question. Empty for a first question."""
    if not turns:
        return ""
    lines = ["Earlier in this analysis session (most recent last):"]
    for i, t in enumerate(turns, 1):
        meta = ", ".join(x for x in [
            f"company {'/'.join(t.symbols)}" if t.symbols else "",
            f"period {'/'.join(t.periods)}" if t.periods else "",
            f"basis {t.basis}" if t.basis else ""] if x)
        lines.append(f"{i}. Q: {t.question}" + (f" [{meta}]" if meta else ""))
        lines.append(f"   A: {t.answer}")
        for f in t.figures[:5]:
            lines.append(f"   - {f}")
    lines.append("Resolve words like 'it', 'that', 'the company' or 'that year' using the session above, "
                 "unless the new question names another company or period.")
    if WHY_RE.search(question):
        lines.append("This is a question about reasons. Answer it ONLY with text quoted from the report "
                     "(directors' report, chairman's review, MD&A or notes) and cite the page. If the report "
                     "gives no reason, say: 'The report does not state a reason.' Never guess a cause.")
    return "\n".join(lines)
