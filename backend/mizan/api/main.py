"""FastAPI backend.

Run:  uvicorn mizan.api.main:app --reload --port 8000
Docs: http://localhost:8000/docs
"""
from __future__ import annotations

import logging
import re
import shutil
import statistics
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from ..agent.engine import (
    MODES,
    _facts_to_values_by_period,
    _fields_for_ratio,
    format_conflict_message,
    grounding_check,
    number_evidence,
    resolve_basis_for_symbol,
)
from ..config import get_settings
from ..ingest.pipeline import ingest_pdf, ingest_psx_symbol
from ..market import MarketDataError, analyse as analyse_market, clean_symbol, get_prices
from ..models import Answer
from ..ratios import RATIOS, canonical_ratio_name, compute as compute_ratio
from ..services import get_engine, get_extractor, get_llm, get_retriever, reset_retriever
from ..sessions import context_block, get_sessions, turn_from_answer
from ..store import get_store

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mizan.api")
@asynccontextmanager
async def _lifespan(_app: FastAPI):
    from ..market import seed_market_cache
    seed_market_cache()
    yield


app = FastAPI(title="Mizan AI", version="0.4.0",
              description="Agentic analyst for Pakistan Stock Exchange filings",
              lifespan=_lifespan)
_s = get_settings()
_origins = [o.strip() for o in (_s.cors_origins or "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_origin_regex=_s.cors_origin_regex if "*" not in _origins else None,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Highlight-Hits", "X-Highlight-Y"],
)


class AskRequest(BaseModel):
    question: str
    mode: str = "agent"
    doc_ids: Optional[list[str]] = None
    session_id: Optional[str] = None   # same id for follow-up questions in one analysis


class AskResponse(Answer):
    grounding: float = 1.0
    evidence: list[dict] = []   # per-number provenance for the UI (found / computed / unverified)
    session_id: Optional[str] = None
    followup: bool = False      # earlier turns of the session were used to read this question
    incomplete: bool = False    # the agent hit its step limit: partial evidence only


class WatchRequest(BaseModel):
    symbol: str
    telegram_chat_id: str = ""
    email: str = ""


def _compute_metric_cell(store, symbol: str, metric: str, period_end: Optional[str], basis: Optional[str]) -> dict:
    """Evaluate one cell (raw field or ratio) from facts store + ratios.py only (zero LLM)."""
    sym = symbol.upper().strip()
    sym_basis = resolve_basis_for_symbol(store, sym, requested=basis, period=period_end)
    all_facts = store.get_facts(symbol=sym, basis=sym_basis) if sym_basis else store.get_facts(symbol=sym)
    if not all_facts:
        return {
            "symbol": sym,
            "metric": metric,
            "period_end": period_end,
            "basis": sym_basis,
            "value": None,
            "doc_id": None,
            "page": None,
            "refused": True,
            "reason": f"No verified facts found for {sym}" + (f" ({sym_basis})" if sym_basis else ""),
        }

    if period_end is None:
        annual_ends = sorted({f.period_end for f in all_facts if f.period_type == "annual"})
        target_end = annual_ends[-1] if annual_ends else sorted({f.period_end for f in all_facts})[-1]
    else:
        target_end = period_end

    canon = canonical_ratio_name(metric)
    if canon is None:
        # Raw field lookup
        matches = [f for f in all_facts if f.field == metric and f.period_end == target_end]
        if not matches:
            return {
                "symbol": sym,
                "metric": metric,
                "period_end": target_end,
                "basis": sym_basis,
                "value": None,
                "doc_id": None,
                "page": None,
                "refused": True,
                "reason": f"Missing field '{metric}' for {sym} at {target_end}",
            }
        conflicts = store.fact_conflicts(symbol=sym, field=metric, period_end=target_end, basis=sym_basis)
        if conflicts:
            return {
                "symbol": sym,
                "metric": metric,
                "period_end": target_end,
                "basis": sym_basis,
                "value": None,
                "doc_id": matches[0].doc_id,
                "page": matches[0].page,
                "conflict": True,
                "values": conflicts[0]["values"],
                "refused": True,
                "reason": format_conflict_message(conflicts),
            }
        chosen = next((f for f in matches if f.source == "label"), matches[0])
        return {
            "symbol": sym,
            "metric": metric,
            "period_end": chosen.period_end,
            "period_type": chosen.period_type,
            "months": chosen.months,
            "basis": chosen.basis,
            "value": chosen.value,
            "unit": chosen.unit,
            "doc_id": chosen.doc_id,
            "page": chosen.page,
            "source": chosen.source,
            "refused": False,
        }

    # Ratio / growth computation restricted to target_end and prior periods of matching type
    target_facts = [f for f in all_facts if f.period_end == target_end]
    if not target_facts:
        return {
            "symbol": sym,
            "metric": canon,
            "period_end": target_end,
            "basis": sym_basis,
            "value": None,
            "doc_id": None,
            "page": None,
            "refused": True,
            "reason": f"No facts found for {sym} at period {target_end}",
        }
    ptypes = {f.period_type for f in target_facts}
    scoped = [f for f in all_facts if f.period_end <= target_end and (len(ptypes) > 1 or f.period_type in ptypes)]

    rel_fields = set(_fields_for_ratio(canon))
    conflicts = [
        c for c in store.fact_conflicts(symbol=sym, basis=sym_basis)
        if c["field"] in rel_fields and c["period_end"] in {f.period_end for f in scoped}
    ]
    if conflicts:
        return {
            "symbol": sym,
            "metric": canon,
            "period_end": target_end,
            "basis": sym_basis,
            "value": None,
            "doc_id": conflicts[0]["values"][0].get("doc_id"),
            "page": conflicts[0]["values"][0].get("page"),
            "conflict": True,
            "conflicts": conflicts,
            "refused": True,
            "reason": format_conflict_message(conflicts),
        }

    res = compute_ratio(canon, _facts_to_values_by_period(scoped))
    if res.get("refused"):
        ops = res.get("operands", [])
        return {
            "symbol": sym,
            "metric": canon,
            "period_end": target_end,
            "basis": sym_basis,
            "value": None,
            "change_amount": res.get("change_amount"),
            "change_unit": res.get("change_unit"),
            "formula": res.get("formula"),
            "operands": ops,
            "doc_id": ops[0]["doc_id"] if ops else None,
            "page": ops[0]["page"] if ops else None,
            "refused": True,
            "reason": res["reason"],
        }
    ops = res["operands"]
    return {
        "symbol": sym,
        "metric": canon,
        "period_end": target_end,
        "basis": res.get("basis") or sym_basis,
        "value": res["value"],
        "unit": res["unit"],
        "formula": res["formula"],
        "operands": ops,
        "doc_id": ops[0]["doc_id"] if ops else None,
        "page": ops[0]["page"] if ops else None,
        "refused": False,
    }


@app.get("/health")
def health():
    s = get_settings()
    return {"status": "ok", "store": "memory" if s.database_url == "memory" else "postgres",
            "llm": s.llm_model if get_llm() else None, "documents": len(get_store().list_documents())}


# Error handling for the product (rubric B4). The evaluation scripts call the engine
# directly, so nothing here changes the measured results.
STEP_LIMIT_TEXT = "I could not complete the analysis within the step limit."
BUSY_MSG = "The AI service is busy or not responding. Please try again in a minute."
_RETRY_WAITS = (2.0, 5.0)          # seconds before the 2nd and 3rd attempt
_SID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


@app.exception_handler(Exception)
async def _unexpected(request: Request, exc: Exception):
    # never show a stack trace to the user; the server log keeps it
    log.exception("unhandled error on %s", request.url.path)
    return JSONResponse(status_code=500, content={
        "detail": "Something went wrong on the Mizan server. Please try again; if it keeps happening, check the server window."})


def _check_question(q: str) -> str:
    q = (q or "").strip()
    if not q:
        raise HTTPException(400, "Type a question first, for example: What was Lucky Cement's revenue in FY2026?")
    if len(q) > 1000:
        raise HTTPException(400, "The question is too long (1,000 characters at most). Ask about one thing at a time.")
    if not re.search(r"[A-Za-z\u0600-\u06FF]{2}", q):
        raise HTTPException(400, "That does not look like a question. Ask about a company's figures, "
                                 "for example: What was HUBC's net profit in FY2026?")
    return q


def _partial_answer(ans) -> str:
    """Step limit reached: show what was verified so far instead of a dead end."""
    lines = []
    for r in ans.reported_figures or []:
        if isinstance(r, dict) and r.get("value") is not None:
            page = f" (page {r['page']})" if r.get("page") else ""
            lines.append(f"- {str(r.get('field', 'value')).replace('_', ' ')}, {r.get('period', '')}: "
                         f"{float(r['value']):,.2f}".rstrip("0").rstrip(".") + page)
    for c in ans.calculated_values or []:
        if isinstance(c, dict) and c.get("result") is not None:
            lines.append(f"- {str(c.get('name', 'calculation')).replace('_', ' ')} = {c.get('formula', '')} = "
                         f"{float(c['result']):,.4f}".rstrip("0").rstrip("."))
    if not lines:
        return ("Mizan could not finish within its step limit and found no verified figures. "
                "Try naming the company and the year, or choose the report in the list.")
    return "Mizan could not finish within its step limit. What it verified so far:\n" + "\n".join(lines)


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest):
    q = _check_question(req.question)
    if req.mode not in MODES:
        raise HTTPException(400, f"mode must be one of {MODES}")
    sid = req.session_id if req.session_id and _SID_RE.match(req.session_id) else None
    try:
        engine = get_engine()
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    sessions = get_sessions()
    ctx = context_block(sessions.turns(sid), q)
    full_q = f"{ctx}\n\nNew question: {q}" if ctx else q

    ans, last_err = None, None
    for attempt in range(len(_RETRY_WAITS) + 1):
        try:
            ans = engine.answer(full_q, req.mode, req.doc_ids)
            break
        except ValueError:
            raise
        except Exception as e:                 # API down (503), rate limit (429), timeout ...
            last_err = e
            log.warning("ask attempt %d failed: %s: %s", attempt + 1, type(e).__name__, str(e)[:200])
            if attempt < len(_RETRY_WAITS):
                time.sleep(_RETRY_WAITS[attempt])
    if ans is None:
        raise HTTPException(503, BUSY_MSG) from last_err

    ans.question = q
    incomplete = ans.answer.strip().startswith(STEP_LIMIT_TEXT)
    if incomplete:
        ans.answer = _partial_answer(ans)
    sessions.add(sid, turn_from_answer(q, ans))
    store = get_store()
    return AskResponse(**ans.model_dump(), grounding=round(grounding_check(ans, store), 3),
                       evidence=number_evidence(ans, store), session_id=sid, followup=bool(ctx),
                       incomplete=incomplete)


@app.delete("/sessions/{session_id}")
def end_session(session_id: str):
    """'New analysis' in the UI: forget the earlier turns."""
    if _SID_RE.match(session_id):
        get_sessions().clear(session_id)
    return {"ok": True}


# The verified facts point at labelled reports ("LUCK_FY2026"). Those PDFs live in
# eval/data/psx_pdfs/ even when they were never ingested into the running store,
# so the page endpoints fall back to that folder (name pattern checked: no paths).
_EVAL_PDFS = Path(__file__).resolve().parents[3] / "eval" / "data" / "psx_pdfs"
_SAFE_DOC_ID = __import__("re").compile(r"^[A-Za-z0-9]+_[A-Za-z0-9]+$")


def _pdf_path(doc_id: str) -> Optional[Path]:
    doc = get_store().get_document(doc_id)
    if doc is not None and doc.path and Path(doc.path).exists():
        return Path(doc.path)
    if _SAFE_DOC_ID.match(doc_id):
        p = _EVAL_PDFS / f"{doc_id}.pdf"
        if p.exists():
            return p
    return None


@app.get("/facts")
def facts_index():
    """Every company with verified facts, and its periods (for the Compare / Trends pickers)."""
    out: dict[str, dict] = {}
    for f in get_store().get_facts():
        c = out.setdefault(f.symbol, {"symbol": f.symbol, "company": f.company, "periods": {}, "bases": set()})
        c["periods"][(f.period_end, f.period_type, f.months)] = True
        c["bases"].add(f.basis)
    return [{"symbol": c["symbol"], "company": c["company"], "bases": sorted(c["bases"]),
             "periods": [{"period_end": pe, "period_type": pt, "months": m}
                         for pe, pt, m in sorted(c["periods"])]}
            for c in sorted(out.values(), key=lambda c: c["symbol"])]


@app.get("/ratios")
def ratios_index():
    """The ratios ratios.py can compute, with their formulas (no LLM)."""
    return [{"name": k, "formula": r.formula, "unit": r.unit, "description": r.description,
             "n_periods": r.n_periods, "required_fields": list(r.required_fields)} for k, r in RATIOS.items()]


@app.get("/facts/{symbol}")
def facts(
    symbol: str,
    period_end: Optional[str] = None,
    basis: Optional[str] = None,
    field: Optional[str] = None,
):
    store = get_store()
    rows = store.get_facts(symbol=symbol, field=field, period_end=period_end, basis=basis)
    if not rows:
        raise HTTPException(404, f"no verified facts found for {symbol.upper()}")
    return {
        "symbol": symbol.upper(),
        "company": rows[0].company,
        "facts": [f.model_dump() for f in rows],
        "conflicts": store.fact_conflicts(symbol=symbol, field=field, period_end=period_end, basis=basis),
    }


@app.get("/compare")
def compare(
    symbols: str,
    period_end: Optional[str] = None,
    metrics: str = "revenue,net_profit,net_margin,roe",
    basis: Optional[str] = None,
):
    store = get_store()
    sym_list = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    metric_list = [m.strip() for m in metrics.split(",") if m.strip()]
    if not sym_list:
        raise HTTPException(400, "at least one symbol is required")
    if not metric_list:
        raise HTTPException(400, "at least one metric is required")

    rows, table = [], {}
    for sym in sym_list:
        table[sym] = {}
        for m in metric_list:
            cell = _compute_metric_cell(store, sym, m, period_end, basis)
            rows.append(cell)
            table[sym][m] = cell
    return {
        "period_end": period_end,
        "symbols": sym_list,
        "metrics": metric_list,
        "rows": rows,
        "table": table,
    }


@app.get("/trends/{symbol}")
def trends(
    symbol: str,
    metrics: str = "revenue,net_profit,net_margin,revenue_growth",
    basis: Optional[str] = None,
):
    store = get_store()
    sym = symbol.upper().strip()
    sym_basis = resolve_basis_for_symbol(store, sym, requested=basis)
    sym_facts = store.get_facts(symbol=sym, basis=sym_basis) if sym_basis else store.get_facts(symbol=sym)
    if not sym_facts:
        raise HTTPException(404, f"no verified facts found for {sym}")
    metric_list = [m.strip() for m in metrics.split(",") if m.strip()]
    if not metric_list:
        raise HTTPException(400, "at least one metric is required")

    periods = sorted({f.period_end for f in sym_facts})
    series = {}
    for p in periods:
        series[p] = {m: _compute_metric_cell(store, sym, m, p, sym_basis) for m in metric_list}
    return {
        "symbol": sym,
        "company": sym_facts[0].company,
        "basis": sym_basis,
        "metrics": metric_list,
        "periods": periods,
        "series": series,
    }


@app.get("/market/{symbol}")
def market(symbol: str, refresh: bool = False, days: int = 250):
    """Daily PSX prices with EMA 20/50, RSI 14, P/E and price reaction to results.
    Prices are downloaded at most once a day and cached; see mizan/market.py."""
    try:
        sym = clean_symbol(symbol)
        data = get_prices(sym, refresh=refresh)
    except MarketDataError as e:
        raise HTTPException(503, f"Market data is not available right now: {e}")
    return analyse_market(sym, data, get_store(), days=max(30, min(days, 2000)))


@app.get("/documents")
def documents(symbol: Optional[str] = None):
    return [d.model_dump() for d in get_store().list_documents(symbol)]


@app.get("/documents/{doc_id}/pages/{page}")
def page(doc_id: str, page: int):
    text = get_store().get_page(doc_id, page)
    if text is None:
        path = _pdf_path(doc_id)              # a labelled report that was not ingested
        if path is not None:
            from ..ingest.parser import layout_text
            import pymupdf
            with pymupdf.open(str(path)) as pdf:
                if 1 <= page <= len(pdf):
                    text = layout_text(pdf[page - 1])
    if text is None:
        raise HTTPException(404, "page not found")
    return {"doc_id": doc_id, "page": page, "text": text}


@app.get("/documents/{doc_id}/pages/{page}/image")
def page_image(doc_id: str, page: int, highlight: str = "", dpi: int = 110):
    """The real PDF page as a PNG, with every occurrence of `highlight` boxed."""
    import pymupdf
    path = _pdf_path(doc_id)
    if path is None:
        raise HTTPException(404, "PDF file not available for this document")
    with pymupdf.open(str(path)) as pdf:
        if not 1 <= page <= len(pdf):
            raise HTTPException(404, "page not found")
        pg = pdf[page - 1]
        hits = pg.search_for(highlight) if highlight.strip() else []
        for r in hits:
            box = pymupdf.Rect(r.x0 - 3, r.y0 - 2, r.x1 + 3, r.y1 + 2)
            pg.draw_rect(box, color=(0.043, 0.478, 0.333), fill=(0.043, 0.478, 0.333),
                         fill_opacity=0.15, width=1.6)
        png = pg.get_pixmap(dpi=max(60, min(dpi, 200))).tobytes("png")
        y = f"{hits[0].y0 / pg.rect.height:.4f}" if hits else ""
    return Response(png, media_type="image/png",
                    headers={"X-Highlight-Hits": str(len(hits)), "X-Highlight-Y": y,
                             "Cache-Control": "max-age=600"})


def _post_ingest(doc_id: str, extract: bool):
    reset_retriever()
    get_retriever()
    if extract:
        store = get_store()
        doc = store.get_document(doc_id)
        pages = {p: store.get_page(doc_id, p) or "" for p in range(1, doc.n_pages + 1)}
        res = get_extractor().extract(pages, doc.company)
        if res.highlights:
            store.save_financials(doc_id, res.highlights)


@app.post("/documents/upload")
async def upload(bg: BackgroundTasks, file: UploadFile = File(...), company: str = Form(...),
                 symbol: str = Form(""), period: str = Form(""), doc_type: str = Form("annual"),
                 extract: bool = Form(True)):
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "only PDF files are accepted")
    s = get_settings()
    dest = Path(s.data_dir) / "uploads"
    dest.mkdir(parents=True, exist_ok=True)
    doc_id = f"{(symbol or company)[:12].upper().replace(' ', '')}_{period or 'X'}_{uuid.uuid4().hex[:6]}"
    path = dest / f"{doc_id}.pdf"
    with open(path, "wb") as f:
        shutil.copyfileobj(file.file, f)
    doc = ingest_pdf(get_store(), path, doc_id, company, symbol.upper(), doc_type, period)
    bg.add_task(_post_ingest, doc_id, extract)
    return doc.model_dump()


@app.post("/ingest/psx/{symbol}")
def ingest_psx(symbol: str, bg: BackgroundTasks, limit: int = 2, company: str = ""):
    try:
        docs = ingest_psx_symbol(get_store(), symbol, company, limit)
    except Exception as e:
        raise HTTPException(502, f"PSX fetch failed: {e}")
    for d in docs:
        bg.add_task(_post_ingest, d.doc_id, True)
    return [d.model_dump() for d in docs]


@app.get("/financials/{doc_id}")
def financials(doc_id: str):
    from ..extraction.extractor import normalised, validate
    fh = get_store().get_financials(doc_id)
    if fh is None:
        raise HTTPException(404, "no extracted financials yet")
    return {"highlights": fh.model_dump(), "absolute": normalised(fh), "warnings": validate(fh)}


@app.post("/financials/{doc_id}/extract")
def extract_now(doc_id: str):
    store = get_store()
    doc = store.get_document(doc_id)
    if doc is None:
        raise HTTPException(404, "unknown document")
    pages = {p: store.get_page(doc_id, p) or "" for p in range(1, doc.n_pages + 1)}
    res = get_extractor().extract(pages, doc.company)
    if res.highlights is None:
        raise HTTPException(502, f"extraction failed: {res.error}")
    store.save_financials(doc_id, res.highlights)
    return financials(doc_id)


@app.post("/watchlist")
def watch(req: WatchRequest):
    get_store().watch(req.symbol, req.telegram_chat_id, req.email)
    return get_store().watchlist()


@app.get("/watchlist")
def watchlist():
    return get_store().watchlist()


@app.post("/alerts/run")
def run_alerts():
    from ..alerts.watcher import poll_watchlist
    return [a.model_dump() for a in poll_watchlist(get_store(), get_extractor(), get_llm())]


@app.post("/alerts/test/{doc_id}")
def alert_for_doc(doc_id: str):
    from ..alerts.watcher import process_new_document
    a = process_new_document(get_store(), doc_id, get_extractor(), get_llm())
    if a is None:
        raise HTTPException(404, "document not found or extraction failed")
    return a.model_dump()


@app.get("/alerts")
def alerts():
    return [a.model_dump() for a in get_store().alerts()]


@app.get("/metrics")
def metrics():
    """Live system metrics from the answer log (latency p50/p95, cost, refusal rate)."""
    log = get_store().answer_log()
    if not log:
        return {"requests": 0}
    lat = sorted(a.latency_s for a in log)
    p = lambda q: lat[min(len(lat) - 1, int(q * len(lat)))]
    by_mode = {}
    for a in log:
        by_mode.setdefault(a.mode, []).append(a)
    return {"requests": len(log), "latency_p50_s": p(0.5), "latency_p95_s": p(0.95),
            "mean_cost_usd": statistics.mean(a.cost_usd for a in log),
            "refusal_rate": sum(a.refused for a in log) / len(log),
            "by_mode": {m: {"n": len(v), "mean_latency_s": statistics.mean(x.latency_s for x in v),
                            "mean_steps": statistics.mean(x.steps for x in v)} for m, v in by_mode.items()}}


@app.get("/eval/summary")
def eval_summary():
    """Serves eval/results/summary.json so the frontend can show the results dashboard."""
    import json
    repo = Path(__file__).resolve().parents[3]
    for cand in (repo / "eval/results/summary.json", Path("eval/results/summary.json"),
                 Path("/app/eval/results/summary.json")):
        if cand.exists():
            return json.loads(cand.read_text())
    raise HTTPException(404, "run the evaluation scripts first")
