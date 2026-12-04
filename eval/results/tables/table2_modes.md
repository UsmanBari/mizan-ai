### Table 2. Answer modes on PSX v2 (243 questions, hybridx, gemini-3.5-flash-lite)

| Mode | Overall acc (all 243) | Overall acc (3 folds) | Answerable acc (3 folds) | Hallucination (3 folds) | Citation correct | Refusal rate | Latency p50/p95 s | Cost/req USD |
|---|---|---|---|---|---|---|---|---|
| rag_direct | 0.580 | 0.601 ± 0.031 | 0.555 ± 0.027 | 0.150 ± 0.026 | 0.569 | 0.401 | 1.62 / 8.71 | 0.00163 |
| rag_calc | 0.527 | 0.531 ± 0.069 | 0.466 ± 0.072 | 0.057 ± 0.036 | 0.452 | 0.494 | 1.56 / 12.63 | 0.00160 |
| agent | 0.870 | 0.881 ± 0.043 | 0.952 ± 0.016 | 0.024 ± 0.008 | 0.955 | 0.138 | 5.93 / 25.42 | 0.00758 |
