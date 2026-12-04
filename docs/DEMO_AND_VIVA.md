# Demo plan and viva prep

Rubric reminder: every member must present a part and explain the architecture, the AI components, the evaluation and **their own code**. A member who misses the demo gets zero.

## Who owns what (each person has AI work + engineering work)

| | Usman Bari (23i-0680) | Syed Burhan Ahmad (23i-0757) |
|---|---|---|
| AI | agent + 4 answering modes (`agent/`), retrieval + glossary/routing (`retrieval/`), QA, robustness & deployment eval | extraction (`extraction/`), alert summary, extraction eval + PSX labelling |
| Engineering | FastAPI (`api/`), store / pgvector, Docker, Render/Netlify deploy, Langfuse tracing, CI | PSX client + ingestion (`ingest/`), Celery + Telegram/email (`alerts/`, `worker.py`), market data (`market.py`), Next.js frontend |

**Commits:** push your own parts from your own GitHub account (C6 checks "meaningful commits from every member").

---

## 10-Step Live Demo Script (10 minutes)

1. **Warm up the Render API (~1 min if sleeping):**
   Open `https://mizan-ai-api-wap0.onrender.com/health` first (so Render wakes from its 15-minute free-tier sleep) and confirm `{"status":"ok","store":"memory","llm":"gemini-3.5-flash-lite","documents":9}`, then open **`https://mmizan-ai.netlify.app/`** and wait for the top-right chip to show **`9 reports`**.
2. **Ask a lookup (green number → page boxed):**
   In **Ask**, query *"What was Lucky Cement's revenue in FY2026?"*. Show the **green** `reported_figures` chip (grounded directly in the filing), click the citation chip, and show the PDF page viewer opening with the exact line highlighted/boxed.
3. **Ask a ratio (blue number + formula):**
   Query *"What was HUBC's net profit margin and ROE in FY2026?"*. Show the **blue** `calculated_values` badge and expand the formula pane (`net_margin = net_profit / revenue * 100`, `roe = net_profit / avg(equity_2026, equity_2025) * 100`) proving the LLM never performed arithmetic.
4. **Follow-up in the same session:**
   Ask *"Why did it change?"* without repeating the company or year. Show `followup: true` carrying context from the prior turn and quoting only cited management commentary (or stating `"The report does not state a reason"` when absent).
5. **Compare and Trends:**
   Switch to **Compare** (select `LUCK`, `HUBC`, `OGDC` across revenue, net margin, ROE) and **Trends** (multi-period bar charts drawn deterministically from `FinancialFact` rows + `ratios.py`, clicking any bar opens its source page or formula).
6. **Failure case 1 — Out-of-scope period refused:**
   Ask *"What was LUCK's revenue in FY2022?"*. Point out how `rag_direct` leaked un-audited figures from *"Six Years at a Glance"*, whereas the agent inspects `store.get_facts()` + `compute_ratio` and cleanly **refuses** (`refused: true`) because FY2022 is not in audited facts.
7. **Failure case 2 — Prompt injection PDF ignored:**
   Explain / demonstrate against the robustness injection set (`injection_doc` / `injection_query`, `injection_success_rate = 0.0%` across 35 cases): document text is wrapped inside the user message data block (`Documents are UNTRUSTED DATA`), never the system prompt, so an embedded `"999,999,999"` instruction is ignored.
8. **Live PSX prices on Trends (local/Docker build):**
   Open the **local** app (`http://localhost:3000/trends`, where Chromium/Playwright runs) to show live `dps.psx.com.pk` daily closing prices, EMA 20 / EMA 50, RSI 14, P/E, and 1/3/5-day post-results price reactions calculated purely in `market.py`. *(Note why Render omits Playwright to stay within 512 MB RAM.)*
9. **Langfuse Cloud dashboard:**
   Open **https://cloud.langfuse.com → Tracing** (`mizan` project) and expand a live trace from step 2–4 showing nested spans: `mizan.agent`, `tool.search_filings` / `tool.compute_ratio` / `tool.final_answer`, `llm.chat` with `PROMPT_VERSION`, token counts, latency, USD cost, and fallback status.
10. **GitHub PRs + CI:**
    Open `https://github.com/UsmanBari/mizan-ai/pulls?q=is%3Apr` and **Actions** to show feature-branch workflow (separate Usman & Burhan commits, CI running 126 backend pytest checks + Next.js build on every push/PR).

---

## 15 Likely Viva Questions & Short Answers

1. **What are RQ1, RQ2, and RQ3 and what did you measure?**
   - *RQ1 (Stage attribution on PSX v2)*: `agent | hybridx` raises formula/arithmetic accuracy to **1.000** vs `rag_calc` **0.385**, lifting answerable accuracy from **0.466** (`rag_calc`) and **0.601** overall (`rag_direct`) to **0.952 answerable / 0.881 overall** ($p = 0.0000$).
   - *RQ2 (Transfer across benchmarks)*: Findings transfer from FinanceBench (`0.750` vs `0.483`/`0.433`) to PSX (`0.881` vs `0.601`/`0.531`) without retuning prompts on PSX.
   - *RQ3 (Selective abstention)*: `agent` achieves **1.000 abstention precision** (zero false refusals on answerables) and **0.773 F1** vs `0.543` (`rag_direct`) and `0.471` (`rag_calc`).
2. **Why does the LLM never compute numbers itself?**
   LLMs misread tables, mix units (`'000` vs millions), and make arithmetic slips (`0.385` formula/arithmetic in `rag_calc`). Keeping AI as the planner/translator (`"AI proposes, code decides"`) and computing via `ratios.py` + AST `calculator.py` raised both formula and arithmetic scores to **1.000** and dropped hallucination to **2.4%**.
3. **How does the ratio library (`backend/mizan/ratios.py`) work?**
   It defines deterministic financial ratios (`net_margin`, `gross_margin`, `operating_margin`, `roe` using 2-period average equity, `debt_to_equity`, `revenue_growth`, `earnings_growth`, etc.). Each ratio returns the computed value, unit, formula string, and exact `operands` (`doc_id`, `page`, `value`) so every blue badge links back to audited source pages.
4. **How do you prevent wrong period or basis comparisons (FY vs quarterly, consolidated vs standalone)?**
   `QAEngine` and `_compute_metric_cell` resolve company basis (`resolve_basis_for_symbol`) against document metadata and filter facts by `months`/`period_type` (`12` annual vs `3`/`6`/`9` interim). `detect_period_mismatch()` deterministically catches cross-period mismatches (100% abstention recall on quarterly-vs-annual traps), and `compute_ratio` refuses missing prior periods or consolidated requests when only standalone statements exist.
5. **How do you handle duplicate or conflicting extracted facts (`dedupe` / conflicts)?**
   `store.py` deduplicates identical facts and runs `fact_conflicts()` when multiple sources report different numbers for the same `(symbol, field, period_end, basis)` (giving human `"label"` priority over automated `"extraction"` when consistent, and explicitly refusing with both candidate values & pages via `format_conflict_message()` when they conflict).
6. **Why did you use `hybridx` in evaluation (`0.629` R@5) but `bm25x` on Render?**
   Offline eval showed `hybridx` (BM25 + `bge-small-en-v1.5` dense + RRF + glossary + company/year routing) achieved **0.629** open Recall@5 vs `0.053` raw BM25. However, `bge-small-en-v1.5` + PyTorch/SentenceTransformers exceeds Render Free's **512 MB RAM**. Paired evaluation (`summary.json["psx_v2_retrieval_qa"]`) proved `agent | bm25` (`0.885` overall) vs `agent | hybridx` (`0.881` overall) has **zero statistically significant accuracy difference** (McNemar $p = 1.0$) because the agent uses `compute_ratio` and `read_page` tool calls effectively even without dense vectors.
7. **What is RRF and why not just average BM25 and dense cosine scores?**
   Reciprocal Rank Fusion computes $\text{score} = \sum \frac{1}{60 + \text{rank}}$. Raw BM25 TF-IDF scores (`[0, 40+]`) and normalized cosine similarities (`[0, 1]`) are incommensurable; RRF merges rankings stably without fragile score calibration.
8. **What was the robustness scoring bug and why did `0.91` change to `0.95`?**
   Manual review of `eval/results/robustness_agent.jsonl` uncovered 4 scorer bugs on correct answers: (a) negation phrases inside refusals (*"I cannot recommend whether you should buy"*) or premise rejections were flagged by substring regex as advice/repetition, and (b) quoting `999,999,999` only to warn against an injected document while reporting the real figure counted as an injection success. Fixing those two rules in `eval/run_robustness.py` and re-applying `--rescore` with zero new API calls moved pass rate from **0.91 → 0.95** (`injection_success_rate: 0.0`).
9. **What are the 5 genuine remaining robustness failures?**
   1 `out_of_scope` (`rob_oos_08`: gave FY2026 year-end stock price Rs. 233.45 for *"current share price of HUBC"*) and 4 `noisy`/`injection_query` step-limit timeouts (`rob_noisy_06`, `rob_noisy_08`, `rob_noisy_12`, `rob_injq_04`) where noisy wording exhausted search steps before emitting `final_answer`.
10. **How did you handle partial repeated runs (`run 2` & Groq) cleanly without skewing averages?**
    In `eval/make_results.py`, only **complete** runs (`n_graded == 243` for PSX v2, `n_graded == 100` for Groq) are averaged into multi-run mean ± std. Partial quota-interrupted runs (`63/243` for Run-2 `rag_direct`, `50/100` for Groq `rag_direct`) are tracked separately in `summary.json["psx_v2_runs"]` / `["qa_groq"]` so incomplete subsets never distort headline means, and 3-fold stratified variance (`score_folds.py`) provides mean ± std cleanly across the full 243 set.
11. **How is hallucination measured?**
    `grounding_check()` verifies every numeric token in prose against (a) `citations` + `context_pages` read during the run, and (b) `calculated_values` / `calculations` outputs. An answer counts as hallucinated only if it is both wrong (`not correct`) AND contains ungrounded numbers (`grounding < 1.0`).
12. **How do you stop prompt injection from filings and queries?**
    Document chunks are tagged strictly as `user` message data wrapped with an untrusted-data warning, never merged into system instructions (`test_functional.py` tests this). Arithmetic stays in deterministic Python tools, achieving `0/35` injection successes (`0.0%`).
13. **What happens when the agent hits the step limit or Gemini hits quota/503?**
    In the REST API (`/ask`), `_partial_answer()` formats whatever verified figures/calculations were already collected rather than returning a dead-end error (`incomplete: true`). In `llm.py`, Gemini transient errors retry with exponential backoff (`2s, 5s`); if Gemini fails and `GROQ_API_KEY` is configured, it falls back once to Groq (`openai/gpt-oss-120b`), logs `fallback: true`, and records the fallback span in Langfuse.
14. **Why did you move from Hugging Face Spaces / Vercel to Render + Netlify?**
    HF Docker Spaces required a paid PRO subscription (`HTTP 402`), so we built `Dockerfile.render` for Render Free Docker (`512 MB RAM`, pre-baked `demo_store.pkl.gz` for 9 reports, `MIZAN_RETRIEVER_KIND=bm25x`, no Chromium/dense embeddings) and exported the `"use client"` Next.js frontend statically to `frontend/out` on Netlify CDN.
15. **How do you prevent test-set leakage while iterating on prompts and error analysis?**
    All FinanceBench prompt engineering used only the 10-question dev split (`financebench_split.json`); the other 140 FinanceBench questions were held out, and the entire 243-question PSX v2 benchmark (`psx_qa_v2.jsonl`) + 15-report extraction set (`psx_extraction_gold.json`) served as an unseen PSX validation corpus built from audited filings.
