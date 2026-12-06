# Mizan AI — Agentic Financial Analyst for Pakistan Stock Exchange Filings

An end-to-end production-ready financial analyst and market-monitoring platform for listed companies on the Pakistan Stock Exchange (PSX). Ask questions about annual or quarterly filings to receive **three-part grounded answers with exact page citations**, where every number is **verified and calculated deterministically by Python code rather than the LLM**, compare companies, track share prices and technicals, and receive **Telegram or email alerts** on newly published filings.

Built by Usman Bari & Syed Burhan Ahmad · [Live Web App](https://mmizan-ai.netlify.app/) · [Live API (`/health`)](https://mizan-ai-w73m.onrender.com/health) · [Research Paper (`paper/mizan_paper.pdf`)](paper/mizan_paper.pdf) · [Architecture](docs/ARCHITECTURE.md) · [Deploy](docs/DEPLOY.md) · [AI Card](docs/AI_CARD.md) · [AI Tools Declaration](docs/AI_TOOLS_DECLARATION.md) · [Error Analysis](docs/ERROR_ANALYSIS.md)

## Production Architecture & Live Deployment

- **Frontend (Netlify static export):** Deployed at https://mmizan-ai.netlify.app/ across 6 routes (`/`, `/compare`, `/documents`, `/eval`, `/trends`, `/watchlist`).
- **Backend (Render Docker — Oregon, US West):** Deployed at https://mizan-ai-w73m.onrender.com (`backend/Dockerfile.render`), serving 9 preloaded PSX filings via `bm25x` within the 512 MB memory footprint, with automatic fallback from `gemini-3.5-flash-lite` to Groq (`openai/gpt-oss-120b`) and OpenTelemetry traces exported to Langfuse Cloud v4.
  - Offline retrieval/QA ablation confirmed no statistically significant difference in end-to-end agent accuracy between `bm25` and `hybridx` (McNemar $p = 1.0$ across all 243 questions, `eval/results/summary.json`).
- **Automated Daily Market Data:** A scheduled GitHub Actions workflow (`.github/workflows/market-data.yml`, Mon–Fri at 16:30 PKT after PSX close) refreshes closing prices for 14 PSX tickers via Playwright and updates `backend/market_cache/`, allowing Render to serve daily PSX price charts, EMA/RSI, and reaction windows without running headless Chromium in the API container.
- **Live End-to-End Reliability (`eval/results/deployed_metrics.json`):** Verified 30/30 (`100%`) HTTP `200` responses across stratified `lookup`, `ratio`, `cross_company`, and `unanswerable` queries (`p50 = 4.62s`, `p95 = 26.12s`, `10%` Groq fallback, `$0.00767/request`).

## Key Capabilities

| Area | Capabilities | Status |
|---|---|---|
| **Document Ingestion & Parsing** | Upload PDFs or fetch latest reports directly from `dps.psx.com.pk`; row-preserving extraction with OCR fallback and chunking | Complete |
| **Agentic Q&A & Verification** | 4 modes (`closed_book`, `rag_direct`, `rag_calc`, tool-calling `agent`) with three-part answers, evidence trail, inline page-citation & grounding checks, multi-turn sessions, and deterministic unanswerable refusals | Complete |
| **Deterministic Ratios & AST Calculator** | Safe AST math engine (`mizan/calculator.py`) + ratio library (`mizan/ratios.py`) with period, basis, missing-operand, and zero-base safeguards | Complete |
| **Compare & Market Trends** | Cross-company 2–4 ticker financial comparison (`/compare`), PSX share price charts, EMA/RSI indicators, P/E, and earnings-date price reaction (`/trends`) | Complete |
| **Structured Extraction & Watchlist Alerts** | Schema-validated financial highlight extraction (`gemini-3.5-flash-lite` + rule/column fallback), Celery + Redis polling, diff computation in code, and Telegram/email notifications (held for review on failed validation) | Complete |
| **Evaluation & Observability** | Full benchmark suite (`eval/`), 3 repeated runs per condition (`n=729` per mode), retriever ablations, cross-model comparison, 2-rater human evaluation, Langfuse tracing, and 128 automated backend tests + CI | Complete |

## Reproduce Evaluation Results (No API Calls)
```bash
make results          # runs score_stages.py, score_folds.py, agent_metrics.py, and make_results.py (tables + figures)
```
All tables (`eval/results/tables/`) and figures (`eval/results/figures/`) are generated deterministically from the logged runs in `eval/results/*.jsonl` and `eval/results/summary.json`.

To re-run live experiments from scratch (requires `MIZAN_LLM_API_KEY`; all runners are resumable):
```bash
python -u eval/run_qa.py --dataset psx_v2 --modes rag_direct rag_calc agent --retriever hybridx --runs 3
python eval/build_robustness.py && python -u eval/run_robustness.py
python -u eval/run_alerts.py
python -u eval/run_deployed.py --api-url https://mizan-ai-w73m.onrender.com
python eval/human_eval.py sample && python eval/human_eval.py score
```

## Architecture

```
Next.js web app ──► FastAPI ──► QAEngine (LangGraph agent) ──► tools: compute_ratio · search_filings · read_page · get_financials · calculate
                     │              │                                  │
                     │              └─► LLM: gemini-3.5-flash-lite (Groq / Ollama also work, OpenAI-compatible)
                     │                                                 ▼
                     ├─► Retrieval: BM25 + BGE dense → RRF, glossary expansion, company/year routing (reranker off by default)
                     ├─► Deterministic Ratios & Facts Store: mizan/ratios.py + verified PSX facts (data/store.pkl / Postgres)
                     ├─► Extraction: statement-page locator → LLM JSON → Pydantic → deterministic checks
                     ├─► Endpoints: /ask (3-part answer + abstention) · /facts/{symbol} · /compare · /trends/{symbol}
                     └─► Celery + Redis beat ──► PSX poller ──► Telegram Bot API / SMTP email
```

**Rule we follow: AI proposes, code decides.**

| Job | AI | Deterministic code |
|---|---|---|
| Reading reports | LLM maps statement pages to the schema | PDF text, row rebuild, finding the statement pages |
| Finding evidence | dense embeddings, cross-encoder reranker | BM25, glossary expansion, company/year routing, RRF fusion |
| Answering | LLM chooses tools, picks numbers, writes the sentence | **all arithmetic** (AST calculator), grounding check, citation check |
| Alerts | 3-line summary written from already computed numbers | polling, diffing, % change, deciding to alert, sending |

## Run it

### Option A: quick local run (no Docker, in-memory store)
```bash
cd backend
pip install -r requirements.txt
cp ../.env.example .env      # put your free Gemini key in MIZAN_LLM_API_KEY
uvicorn mizan.api.main:app --reload --port 8000        # API docs: http://localhost:8000/docs

cd ../frontend
npm install && npm run dev                             # http://localhost:3000
```
Then open **Reports** and upload a PDF, or type a PSX symbol (e.g. `LUCK`) and press *Fetch latest reports*.

### Option B: full stack with Docker (Postgres + pgvector, Redis, Celery worker)
```bash
cp .env.example .env    # fill in the key
docker compose up --build
```

### Tests
```bash
cd backend && pytest -q          # 128 unit + functional tests, no network needed
```

## Evaluation

Everything is in `eval/`.

| Script / Notebook | Component | Test set | Alternatives compared |
|---|---|---|---|
| `01_retrieval_experiment` | Retrieval | FinanceBench: 140 test questions, 84 filings, gold pages | bm25 · +glossary · +routing · dense · hybrid · hybridx · +rerank |
| `02_qa_experiment` | Answers (RQ1) | FinanceBench: 60 test questions (`gemini-3.5-flash-lite`) | rag_direct · rag_calc · agent |
| `03_extraction_and_psx` | Extraction | PSX: 9 FY2026 annual reports × 6 fields = 54 (verified labels) | rules · API LLM (`gemini-3.5-flash-lite`) |
| `build_psx_qa_v2.py` + `score_stages.py` | Stage attribution, RQ2 transfer, RQ3 abstention | PSX v2: 243 questions (189 answerable + 54 unanswerable) | rag_direct · rag_calc · agent across bm25 / dense / hybridx |

Dev/test hygiene: 10 FinanceBench questions (`eval/data/financebench_split.json`) are the **only** ones used while writing prompts. The other 140 are the test set.

### Measured Results (`eval/results/summary.json`, `gemini-3.5-flash-lite`)

#### Retrieval (FinanceBench, n=140)

| Retriever | Scoped R@5 | Scoped MRR@10 | Open R@5 | Open MRR@10 | p50 Latency |
|---|---|---|---|---|---|
| `bm25` (baseline) | 0.3631 | 0.2487 | 0.1238 | 0.0956 | 33.7 ms / 272.2 ms |
| `bm25:expand` (+ glossary) | 0.5095 | 0.3576 | 0.1345 | 0.0836 | 43.0 ms / 405.6 ms |
| `bm25:route` (+ routing) | 0.3631 | 0.2487 | 0.2845 | 0.1916 | 38.6 ms / 6.9 ms |
| `bm25x` (glossary + routing) | 0.5095 | 0.3576 | 0.4095 | 0.2805 | 47.1 ms / 10.2 ms |
| `dense` (`bge-small-en-v1.5`) | 0.5381 | 0.4581 | 0.4143 | 0.2945 | 13.1 ms / 48.5 ms |
| `hybrid` (BM25 + Dense RRF) | 0.5107 | 0.3874 | 0.3321 | 0.2218 | 23.9 ms / 190.6 ms |
| **`hybridx` (default)** | **0.6464** | **0.4732** | **0.5321** | **0.4024** | 26.7 ms / 17.1 ms |
| `hybridx+rerank` | 0.5631 | 0.3541 | 0.5238 | 0.3009 | 817.8 ms / 807.8 ms |

#### QA & Extraction (`gemini-3.5-flash-lite`)

- **FinanceBench QA (`bm25x`, n=60)**: `rag_direct` **0.483** (halluc 0.028) · `rag_calc` **0.433** (halluc **0.000**, grounding **0.988**) · `agent` **0.750** ($n=36$, $p=0.0042$ vs `rag_direct`, $p=0.0013$ vs `rag_calc`).
- **PSX v2 Open Retrieval R@5 (`9 filings`)**: `bm25` **0.053** · `dense` **0.507** · `hybridx` **0.629**.
- **PSX v2 QA (`hybridx`, n=243, 3 runs each, mean ± std)**: `rag_direct` **0.575 ± 0.023** (halluc 0.140) · `rag_calc` **0.530 ± 0.006** (halluc 0.046) · **`agent`** **0.877 ± 0.015** overall / **0.952 ± 0.011** answerable (halluc **0.030**, formula/arithmetic **1.000**, abstention precision **0.97**, McNemar $p<10^{-4}$ vs both RAG baselines). `agent | bm25`: **0.885** (p = 1.0 vs hybridx) · `agent | dense`: **0.881**.
- **Human evaluation (75 answers, 2 raters)**: quadratic Cohen's κ correctness **0.72**, groundedness **0.67**, clarity **0.49**; automatic grader vs human consensus 0.747 agreement.
- **Deployed Render API (`https://mizan-ai-w73m.onrender.com`, n=30)**: **30/30 (`100%`)** HTTP `200`, `p50 = 4.62s`, `10%` Groq fallback, `$0.00767/request`.
- **PSX Structured Extraction (`n=120`, 20 reports)**: `rules` **0.342** → `rules+columns` **0.683** (\$0.00) · `gemini-3.5-flash-lite` **0.908** (held-out **0.939**, \$0.00405/report).

⚠ The FinanceBench glossary was written after reading 8 BM25 failures from the test split, so its FinanceBench gain is re-checked independently on the unseen PSX corpus.

## Repository map
```
backend/mizan/
  api/main.py            REST API (/ask, /facts, /compare, /trends, /documents, /watchlist, /alerts)
  agent/engine.py        4 answering modes + LangGraph agent + compute_ratio + 3-part answer + abstention
  agent/prompts.py       versioned prompts (v2.0) + tool schemas
  ratios.py              deterministic financial ratios + period/basis/missing/base<=0 refusals
  calculator.py          safe AST calculator (the LLM never does maths)
  retrieval/             BM25, dense, hybrid RRF, reranker, glossary + routing
  extraction/            statement locator, LLM + rule extractors, validation
  ingest/                PDF parser, PSX portal client, pipeline
  alerts/                watcher (diff + summary) and notifiers (Telegram, email)
  store.py               MemoryStore (disk persistence + facts table + conflict detection) / PgStore
  worker.py              Celery worker + 30-min beat schedule
backend/tests/           128 unit + functional tests (scripted fake LLM)
eval/                    experiment scripts, data, results, figures, notebooks; `make results` rebuilds tables & plots
paper/                   IEEE research paper (LaTeX source + PDF)
frontend/                Next.js app (Ask · Compare · Trends · Watchlist · Documents · Eval)
.github/workflows/       CI test runner + daily automated PSX market-cache sync
docs/                    architecture, deploy guide, error analysis, AI card, demo walkthrough, AI tool declaration
```

## Responsible use
* Research tool, **not investment advice**. Every answer links to the page it came from.
* Answers whose numbers are not found on a cited page or in a calculation are flagged in the UI (grounding < 1).
* Document text is passed to the model as data inside the user message, never as instructions. A test covers this.
* Alerts go only to channels the user registers. No personal data beyond the watchlist contact is stored.
