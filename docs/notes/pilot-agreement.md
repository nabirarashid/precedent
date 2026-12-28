# Pilot agreement: owner vs LLM judge (phase B)

*Generated from docs/notes/pilot-judging-sheet.md (owner scores, 30 of 88 pooled pairs judged: P01-P30), data/pilot/key.json and data/pilot/llm_judgments.json (judge: gpt-4o-mini, 2 runs per pair, blind). Quadratic weights throughout. The owner judged blind: scores were entered before any LLM score or system identity was visible.*

## Score distributions (the 30 judged pairs)

- owner: 0: 0 (0%), 1: 27 (90%), 2: 3 (10%)
- LLM run 1: 0: 8 (27%), 1: 20 (67%), 2: 2 (7%)
- LLM run 2: 0: 9 (30%), 1: 19 (63%), 2: 2 (7%)

## Agreement

| comparison | exact agreement | quadratic-weighted kappa | Gwet's AC2 (quadratic) |
|---|---|---|---|
| owner vs LLM run 1 | 0.67 | 0.08 | 0.83 |
| owner vs LLM run 2 | 0.63 | 0.09 | 0.81 |
| LLM run 1 vs run 2 | 0.97 | 0.95 | 0.98 |

*With a distribution this skewed (almost everything scored 1), chance-corrected statistics are unstable: weighted kappa can sit near or below 0 despite high raw agreement, because the marginal-based chance correction eats nearly all of it (the Feinstein-Cicchetti paradox). Gwet's AC2 is reported alongside as the skew-robust alternative.*

## Confusion matrix (owner rows, LLM run-1 columns)

| owner \ LLM run 1 | 0 | 1 | 2 |
|---|---|---|---|
| **0** | 0 | 0 | 0 |
| **1** | 7 | 19 | 1 |
| **2** | 1 | 1 | 1 |

Pairs where owner and LLM disagree by 2 or more (either run): P07.

## Per-system owner scores (judged pairs only)

*Mean owner score of the judged pairs each system retrieved, by the rank it retrieved them at. Only 30 of 88 pooled pairs are judged, so rank cells are sparse; n is the count behind each mean. A pair retrieved by two systems counts for both.*

| system | judged pairs | rank 1 | rank 2 | rank 3 | rank 4 | rank 5 | fraction scored 2 |
|---|---|---|---|---|---|---|---|
| bm25 | 11 | 1.00 (n=2) | 1.00 (n=3) | 1.33 (n=3) | — (n=0) | 1.00 (n=3) | 0.09 |
| openai_small | 11 | 1.00 (n=3) | 1.00 (n=1) | 1.00 (n=1) | 2.00 (n=1) | 1.00 (n=5) | 0.09 |
| structural | 9 | 1.00 (n=2) | 1.00 (n=2) | 1.33 (n=3) | 1.00 (n=2) | — (n=0) | 0.11 |

