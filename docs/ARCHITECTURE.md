# Mizan AI: architecture

Mizan answers questions about Pakistan Stock Exchange (PSX) company reports, compares companies, shows trends and share prices, and sends alerts when a watched company publishes results. One rule shapes every part: **AI proposes, code decides.** The language model reads text, picks tools and writes sentences. Code does every calculation, every check and every decision that can be made without judgement.

## Components

```
 Browser (Next.js 15, frontend/)
   Ask · Compare · Trends (+ Share price) · Reports · Watchlist · Evaluation
        │  JSON over HTTP
        ▼
 FastAPI (backend/mizan/api/main.py)
   /ask  /sessions  /facts  /ratios  /compare  /trends  /market
   /documents  /financials  /watchlist  /alerts  /metrics  /eval/summary
        │
        ├── QAEngine (agent/engine.py) ── LangGraph loop, max 8 steps
        │      tools: compute_ratio · search_filings · read_page · get_financials
        │             calculate · final_answer · get_market_data (web app only)
        │      LLM: gemini-3.5-flash-lite through an OpenAI-compatible client (llm.py)
        │
        ├── Retrieval (retrieval/): BM25 + BGE-small dense → reciprocal-rank fusion,
        │      glossary expansion, company/year routing; reranker off by default
        ├── Facts store + ratios (store.py, ratios.py): verified figures with page,
        │      period, basis and unit; 11 fixed ratio definitions
        ├── Calculator (calculator.py): safe AST evaluator, no eval()
        ├── Sessions (sessions.py): last 3 turns per session for follow-up questions
        ├── Ingestion (ingest/): PSX portal client, PDF parser, de-duplication
        ├── Extraction (extraction/): statement-page locator → LLM JSON → Pydantic
        │      → column re-check → consistency checks
        ├── Market data (market.py): PSX daily prices via headless Playwright,
        │      EMA/RSI/P-E/price reaction in code, cached once a day
        └── Alerts (alerts/): watcher → compute changes → LLM summary → Telegram / email
              Scheduler: Celery + Redis beat (worker.py)

 Storage: in-memory store with a disk snapshot (local), or Postgres + pgvector (deployed)
          backend/data/: PDFs, parsed pages, market price cache
```

## Who does what

| Step | Language model | Code |
|---|---|---|
| Getting reports | — | PSX portal parsing, download, SHA-256 and PSX-id de-duplication |
| Reading a PDF | — | PyMuPDF text, rows rebuilt from word positions, columns by x-position, OCR fallback |
| Tagging pages | — | statement type (income, balance, cash flow…) and basis (consolidated / unconsolidated) from page titles |
| Extracting figures | maps statement lines to the schema (JSON) | Pydantic validation, value re-read from the current-year column, assets = liabilities + equity check, EPS sign check |
| Finding evidence | dense embeddings | BM25, glossary expansion, company/year routing, fusion |
| Answering | chooses tools, picks operands, writes the sentence | every number: ratios, growth, sums (calculator / compute_ratio); period and basis compatibility; conflict detection |
| Refusing | — | refuses when a tool reported a conflict, a period mismatch or missing operands (deterministic abstention) |
| Checking the answer | — | every number in the answer is matched to a cited page or a calculation (grounding) |
| Follow-up questions | resolves "it", "that" using the summary | the summary of earlier turns (company, period, basis, figures) is written by code; "why" questions may only quote the report |
| Market data | — | price download, EMA 20/50, RSI 14, P/E, 1/3/5-day reaction |
| Alerts | 3-sentence summary from given numbers | polling, comparing, % change, holding alerts that fail checks, sending |

## What happens on `/ask`

1. **Validate** the question: empty, over 1,000 characters, or not a question → HTTP 400 with a plain message.
2. **Session:** if the request has a `session_id`, code writes a short block of the last 3 turns (question, company, period, basis, figures) and puts it before the new question. Sessions expire after 2 hours.
3. **Agent loop** (LangGraph): the model calls tools until it calls `final_answer` or reaches 8 steps.
   - `compute_ratio` applies a fixed formula to verified facts and returns an error, not a number, if an operand is missing, periods or bases differ, or a growth base is not positive.
   - `calculate` evaluates any other arithmetic exactly.
4. **Deterministic abstention:** code refuses if a tool reported a conflict, a period mismatch or missing operands with no figure found.
5. **Answer in three parts:** figures printed in the report (with page), values computed by code (with formula and operands), and an explanation that may only quote the report or say "The report does not state a reason."
6. **Errors:** the model call is retried twice (after 2 s and 5 s), then the user sees "The AI service is busy…". At the step limit, the user sees the figures already verified instead of nothing. Unexpected errors return a plain message without a stack trace.

## Alerts

`poll_watchlist` runs on a schedule. For each watched symbol it downloads unseen reports, extracts figures, and compares them with the previous report of the same type. If any consistency check fails, the alert is stored with **Needs review** and is **not sent**. Otherwise the model writes three sentences from the already-computed numbers and the alert goes to Telegram and/or email. The alert-summary test set (`eval/run_alerts.py`) checks that those sentences contain only given numbers, the right direction words and no investment advice.

## Market data

The PSX portal serves its price chart from `/timeseries/eod/<SYMBOL>` and only answers its own page, which sends a per-session `X-Req-Id` header. `market.py` opens the company page once a day in headless Chromium, keeps the series the page loads (or asks again from inside the page with the page's own header), and caches it in `backend/data/market/`. Everything after the download is code. P/E uses basic EPS from the latest **checked** annual report and shows which basis it used. The agent tool `get_market_data` is enabled only in the web app; the evaluation scripts build the engine without it, so the QA runs keep the same tool list.

## Evaluation

`eval/` holds every experiment. Each script writes its results into `eval/results/summary.json` (one section per experiment), and `make results` rebuilds all paper tables from the logged runs without API calls. Every number in the paper, slides and docs comes from that file.

## Deployment

Docker images for the backend and frontend, Postgres with pgvector, Redis for Celery. Secrets come only from environment variables (`MIZAN_*`); `.env` is never committed. The backend image installs headless Chromium (`playwright install --with-deps chromium`) for market data; on a local WSL machine run `python -m playwright install chromium` and, if it fails to start, `sudo python -m playwright install-deps chromium`.
