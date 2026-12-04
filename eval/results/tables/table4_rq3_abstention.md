### Table 4. RQ3 abstention (54 unanswerable, 189 answerable)

| Condition | TP | FP | FN | TN | Precision | Recall | F1 | F1 (3 folds) | Selective acc | Answerable answered |
|---|---|---|---|---|---|---|---|---|---|---|
| rag_direct|hybridx | 41 | 56 | 13 | 133 | 0.423 | 0.759 | 0.543 | 0.545 ± 0.060 | 0.719 | 0.704 |
| rag_calc|hybridx | 41 | 79 | 13 | 110 | 0.342 | 0.759 | 0.471 | 0.472 ± 0.048 | 0.715 | 0.582 |
| agent|hybridx | 34 | 0 | 20 | 189 | 1.000 | 0.630 | 0.773 | 0.767 ± 0.104 | 0.861 | 1.000 |
| agent|bm25 | 41 | 0 | 13 | 189 | 1.000 | 0.759 | 0.863 | 0.862 ± 0.040 | 0.861 | 1.000 |
