### Table 2. Answer modes on PSX v2 (243 questions, hybridx, gemini-3.5-flash-lite)

| Mode | Overall acc (all 243) | Overall acc (3 folds) | Answerable acc (3 folds) | Hallucination (3 folds) | Citation correct | Refusal rate | Latency p50/p95 s | Cost/req USD |
|---|---|---|---|---|---|---|---|---|
| rag_direct | 0.575 | 0.601 ± 0.031 | 0.555 ± 0.027 | 0.150 ± 0.026 | 0.571 | 0.405 | 1.92 / 9.95 | 0.00163 |
| rag_calc | 0.529 | 0.531 ± 0.069 | 0.466 ± 0.072 | 0.057 ± 0.036 | 0.457 | 0.495 | 1.71 / 11.16 | 0.00160 |
| agent | 0.877 | 0.881 ± 0.043 | 0.952 ± 0.016 | 0.024 ± 0.008 | 0.958 | 0.140 | 6.89 / 23.01 | 0.00754 |
