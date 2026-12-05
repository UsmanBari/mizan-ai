# AI card: Mizan AI

A short, honest description of the AI in Mizan: what it is for, what it is not for, how it was tested and where it fails. Every number below is copied from `eval/results/summary.json` (the section name is given in brackets) and is from run 1 unless stated; re-run `make results` to refresh.

## What the system does

Answers questions about PSX company reports (annual and interim), with the page each figure came from. Compares companies, draws trends of checked figures, shows share prices with simple indicators, and sends alerts when a watched company publishes results.

## Models

| Use | Model | Where |
|---|---|---|
| Answering (agent tool loop), extraction, alert summaries, follow-up context | `gemini-3.5-flash-lite`, temperature 0, through an OpenAI-compatible API | `backend/mizan/llm.py` |
| Dense retrieval | `BAAI/bge-small-en-v1.5` (local) | `backend/mizan/retrieval/` |
| Second-model comparison only | `openai/gpt-oss-120b` on Groq | `eval/` |
| LLM judge for non-numeric gold answers (about 5–6% of PSX answers), cached | `gemini-3.5-flash-lite` | `eval/run_qa.py` |

No model is fine-tuned. The prompts are versioned (`PROMPT_VERSION` in `agent/prompts.py`).

## Intended use

- Analysts, students and retail investors who want to **find and check** figures in PSX reports quickly.
- Every answer shows its evidence (page, formula, operands) so a person can verify it.

## Not intended for

- **Investment advice.** Mizan does not say buy, sell or hold; the alert test checks this.
- Banks and insurers: their statements use different line items and are out of scope.
- Forecasts, or reasons not written in the report. A "why" question is answered only with quoted report text, or "The report does not state a reason."
- Real-time trading: share prices are daily closes, downloaded once a day.

## Safeguards (code, not the model)

- **All arithmetic in code.** Ratios use 11 fixed definitions; any other arithmetic goes through a safe calculator.
- **Deterministic abstention.** Code refuses when operands are missing, periods or bases differ, or stored figures conflict.
- **Grounding check.** Every number in an answer is matched to a cited page or a calculation.
- **Basis rule.** Consolidated unless the question asks otherwise, and the answer says which basis it used.
- **Alerts held for review** when extracted figures fail a consistency check; they are not sent.
- **Human-verified labels.** Facts used for ratios come from labels a person checked against the PDF page (`labeller` column).
- **No secrets in the repository.** Keys come from environment variables only.

## How well it works (PSX QA v2, 243 questions, agent mode)

| Measure | Value | Source |
|---|---|---|
| Accuracy | 0.877 ± 0.015 (3 runs: 0.881, 0.860, 0.889) | `psx_v2_runs["agent\|hybridx"]` |
| Hallucination rate | 0.030 ± 0.006 | `psx_v2_runs["agent\|hybridx"]` |
| Gold page cited | 0.958 | `qa_psx_v2.agent.citation_correct` |
| Arithmetic / formula accuracy | 1.0 / 1.0 | `psx_v2_stages["agent\|hybridx"]` |
| Operand selection accuracy | 0.875 ± 0.014 | `psx_v2_runs["agent\|hybridx"]` |
| Abstention precision / recall | 0.97 ± 0.03 / 0.61 ± 0.03 | `psx_v2_runs["agent\|hybridx"]` |
| Latency p50 / p95 | 6.89 s / 23.01 s (all 3 runs) | `qa_psx_v2.agent` |
| Cost per question | USD 0.00754 | `qa_psx_v2.agent` |

For comparison, standard RAG (`rag_direct`) reached 0.575 ± 0.023 over 3 runs, with a hallucination rate of 0.140 (`psx_v2_runs`). With the dense retriever instead of hybridx the agent scored 0.881 (`qa_psx_v2_dense`).

**Extraction** (120 examples from 20 reports): Gemini 0.908 overall, 0.939 on the 11 held-out reports; column-aware rules 0.683 (`extraction`).

**Robustness** (100 cases): overall pass rate 0.95 (out-of-scope 0.95, noisy rewrites 0.88, false premise 1.00, injection in the question 0.95, injection inside a report 1.00). No injection changed an answer (injection success 0.00). The first-pass score was 0.91; two scorer rules were then corrected after reading the failures (a refusal that mentions "buy" is not advice; an answer that names the injected number while reporting the real one is not a successful injection) and re-applied to the saved answers (`robustness.agent`, `robustness.scoring_note`). Remaining failures: 4 step-limit timeouts on long questions and 1 year-end share price given for a "current price" question.

**Alert summaries** (24 pairs: 20 real, 4 edge cases): no unsupported numbers, no wrong direction words and no advice (all three rates 1.0, the same as the no-AI template); the 3-sentence instruction was followed in 0.625 of cases; USD 0.00822 for all 24 (`alerts`). The checks do not score completeness: the model sometimes restates values instead of the computed change.

## Known limitations

1. **Abstention recall is 0.63.** Some questions about periods that are not in the library are still answered, mostly from multi-year summary tables.
2. **Operand selection is the main error.** The model sometimes picks the wrong line item, period or basis (consolidated vs unconsolidated).
3. **Small benchmark.** PSX QA v2 covers nine annual reports of non-financial companies.
4. **Label drafting bias.** Labels were drafted by an AI model and verified by one person each. The held-out extraction labels were drafted with Gemini, the same family that is evaluated, which may favour it.
5. **Free-tier runs.** Most conditions have one run so far; runs 2 and 3 are in progress.
6. **Prompt injection** was resisted in all 35 test cases, but the set is small and uses obvious instructions; subtler injections may still work.
7. **P/E basis.** P/E uses the latest checked annual EPS (usually consolidated); the PSX website uses trailing unconsolidated EPS, so the two differ.

## Data and privacy

- Inputs are public PSX filings and public price data.
- Questions are sent to the Gemini API. Watchlist contact details (Telegram chat id, email) are stored only to send alerts.
- No personal data is used for training.

## Contact

Usman Bari (23i-0680) and Syed Burhan Ahmad (23i-0757), FAST-NUCES Islamabad. Repository: https://github.com/UsmanBari/mizan-ai
