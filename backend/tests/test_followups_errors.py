"""Follow-up questions in a session (supervisor point 12) and error handling in use (rubric B4)."""
import time

import pytest

from mizan.models import Answer, Citation, FieldValue, FinancialHighlights
from mizan.sessions import SessionStore, Turn, context_block, turn_from_answer
from mizan.store import MemoryStore


# ---------- sessions ---------------------------------------------------------
def test_session_keeps_last_three_turns_and_expires(monkeypatch):
    s = SessionStore(ttl_s=60)
    for i in range(5):
        s.add("sid-12345678", Turn(question=f"q{i}", answer=f"a{i}"))
    assert [t.question for t in s.turns("sid-12345678")] == ["q2", "q3", "q4"]
    assert s.turns(None) == [] and s.turns("other-12345678") == []
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 120)          # past the TTL
    assert s.turns("sid-12345678") == []


def _hubc_answer():
    return Answer(question="What was HUBC's net margin in FY2026?",
                  answer="HUBC's consolidated net margin for FY2026 was 69.78%.",
                  citations=[Citation(doc_id="HUBC_FY2026", page=275)], basis="consolidated",
                  reported_figures=[{"field": "net_profit", "value": 49630724.0, "period": "2026-06-30", "page": 275},
                                    {"field": "revenue", "value": 71126352.0, "period": "2026-06-30", "page": 275}],
                  calculated_values=[{"name": "net_margin", "formula": "net_profit / revenue * 100", "result": 69.7783,
                                      "operands": [{"field": "net_profit", "period": "2026-06-30", "doc_id": "HUBC_FY2026"}]}])


def test_turn_summary_carries_company_period_basis_and_figures():
    t = turn_from_answer("What was HUBC's net margin in FY2026?", _hubc_answer())
    assert t.symbols == ["HUBC"] and t.periods == ["2026-06-30"] and t.basis == "consolidated"
    assert any("49,630,724" in f and "p. 275" in f for f in t.figures)
    assert any(f.startswith("net_margin") and "69.78" in f for f in t.figures)
    ctx = context_block([t], "Why did it go up?")
    assert "HUBC" in ctx and "2026-06-30" in ctx and "consolidated" in ctx
    assert "Never guess a cause" in ctx                       # 'why' questions: quoted reasons only
    assert "Never guess a cause" not in context_block([t], "And total assets?")
    assert context_block([], "What was LUCK's revenue?") == ""   # a first question is sent as typed


# ---------- /ask: follow-ups, validation, retries, step limit ------------------
class StubEngine:
    def __init__(self, replies):
        self.replies, self.questions = list(replies), []

    def answer(self, question, mode="agent", doc_ids=None):
        self.questions.append(question)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r.model_copy(deep=True)


@pytest.fixture
def api(monkeypatch):
    from fastapi.testclient import TestClient

    from mizan import sessions
    from mizan.api import main
    from mizan.store import set_store
    set_store(MemoryStore())
    monkeypatch.setattr(sessions, "_STORE", SessionStore())
    monkeypatch.setattr(main, "_RETRY_WAITS", (0.0, 0.0))

    def make(replies):
        eng = StubEngine(replies)
        monkeypatch.setattr(main, "get_engine", lambda: eng)
        return TestClient(main.app, raise_server_exceptions=False), eng
    return make


def test_follow_up_question_gets_the_session_context(api):
    client, eng = api([_hubc_answer(), Answer(question="", answer="The report does not state a reason.")])
    sid = "test-session-001"
    r1 = client.post("/ask", json={"question": "What was HUBC's net margin in FY2026?", "session_id": sid})
    assert r1.status_code == 200 and r1.json()["followup"] is False
    assert eng.questions[0] == "What was HUBC's net margin in FY2026?"
    r2 = client.post("/ask", json={"question": "Why did it go up?", "session_id": sid})
    body = r2.json()
    assert r2.status_code == 200 and body["followup"] is True and body["session_id"] == sid
    assert body["question"] == "Why did it go up?"                 # the user's words, not the context
    sent = eng.questions[1]
    assert "HUBC" in sent and "2026-06-30" in sent and sent.endswith("New question: Why did it go up?")
    # "New analysis" forgets the session
    assert client.delete(f"/sessions/{sid}").status_code == 200


def test_without_session_id_nothing_is_remembered(api):
    client, eng = api([_hubc_answer(), _hubc_answer()])
    client.post("/ask", json={"question": "What was HUBC's net margin in FY2026?"})
    client.post("/ask", json={"question": "And last year?"})
    assert eng.questions[1] == "And last year?"


@pytest.mark.parametrize("q,needle", [("", "Type a question"), ("   ", "Type a question"),
                                      ("x" * 1001, "too long"), ("12345 ?? !!", "does not look like a question")])
def test_invalid_questions_get_a_clear_message(api, q, needle):
    client, eng = api([])
    r = client.post("/ask", json={"question": q})
    assert r.status_code == 400 and needle in r.json()["detail"] and eng.questions == []


def test_api_failure_is_retried_then_explained(api):
    client, eng = api([RuntimeError("503 overloaded"), _hubc_answer()])
    r = client.post("/ask", json={"question": "What was HUBC's net margin in FY2026?"})
    assert r.status_code == 200 and len(eng.questions) == 2        # second attempt succeeded
    client, eng = api([RuntimeError("429 quota")] * 3)
    r = client.post("/ask", json={"question": "What was HUBC's net margin in FY2026?"})
    assert r.status_code == 503 and "busy" in r.json()["detail"] and "Traceback" not in r.text


def test_step_limit_shows_partial_evidence(api):
    partial = _hubc_answer()
    partial.answer = "I could not complete the analysis within the step limit."
    client, _ = api([partial])
    body = client.post("/ask", json={"question": "What was Hub Power's net margin in FY2026?"}).json()
    assert body["incomplete"] is True
    assert "could not finish within its step limit" in body["answer"]
    assert "49,630,724" in body["answer"] and "69.7783" in body["answer"] and "page 275" in body["answer"]


def test_unexpected_server_error_has_no_stack_trace(api, monkeypatch):
    from mizan.api import main
    client, _ = api([_hubc_answer()])
    monkeypatch.setattr(main, "number_evidence", lambda *a: 1 / 0)
    r = client.post("/ask", json={"question": "What was HUBC's net margin in FY2026?"})
    assert r.status_code == 500 and "Something went wrong" in r.json()["detail"]
    assert "ZeroDivisionError" not in r.text


# ---------- alerts with failed checks are held for review ----------------------
def test_alert_with_failed_check_is_held_not_sent(sample_pdf, monkeypatch):
    from mizan.alerts import watcher
    from mizan.extraction.extractor import ExtractionResult
    from mizan.ingest.pipeline import ingest_pdf
    from mizan.llm import Usage

    s = MemoryStore()
    ingest_pdf(s, sample_pdf, "HDB_FY2025", "Habib Demo Bank", "HDB", "annual", "FY2025")
    s.watch("HDB", chat_id="123", email="a@b.c")
    fh = FinancialHighlights(company="Habib Demo Bank", total_assets=FieldValue(value=900, page=3),
                             total_liabilities=FieldValue(value=820, page=3), total_equity=FieldValue(value=10, page=3))

    class Ex:
        def extract(self, pages, company=""):
            return ExtractionResult(fh, [3], Usage(), None, ["total_assets != total_liabilities + total_equity (2% tolerance)"])
    sent = []
    monkeypatch.setattr(watcher, "send_telegram", lambda *a, **k: sent.append("tg") or True)
    monkeypatch.setattr(watcher, "send_email", lambda *a, **k: sent.append("mail") or True)
    alert = watcher.process_new_document(s, "HDB_FY2025", Ex(), None)
    assert alert.needs_review is True and "total_assets" in alert.review_reasons[0]
    assert sent == [] and alert.channels == [] and "needs review" in alert.title
    assert s.alerts()[0].needs_review is True
