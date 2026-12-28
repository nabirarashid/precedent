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


## Rubric v2 results

*Owner re-graded P01-P30 under rubric v2 (v1 scores retained above) and graded 15 fresh pairs P31-P45 under v2 only (their single score line is the v2 score; P35 recorded as score 1, axes c,d — the owner confirmed the sheet's 'none' was mislabeled). LLM v2 judge: gpt-4o-mini, temperature 0, two runs, axes stated before scoring. LLM comparisons below use run 1; run-1 vs run-2 self-agreement is also given.*

### Owner v1 vs owner v2 (P01-P30)

- owner v1: 0: 0 (0%), 1: 27 (90%), 2: 3 (10%)
- owner v2: 0: 8 (27%), 1: 14 (47%), 2: 8 (27%)
- exact agreement v1 vs v2: 0.57
- pairs that moved (13): P01 1->0; P02 1->0; P04 1->0; P06 1->2; P12 1->2; P13 1->0; P14 1->0; P21 1->2; P22 1->0; P26 1->0; P27 1->2; P28 1->2; P30 1->0

Direction: 5 up (P06, P12, P21, P27, P28), 8 down (P01, P02, P04, P13, P14, P22, P26, P30). The four-axis rubric spreads the v1 near-uniform '1' mass toward both ends.

### Owner v2 vs LLM v2 — regraded P01-P30 (N = 30)

- owner v2: 0: 8 (27%), 1: 14 (47%), 2: 8 (27%)
- LLM run 1: 0: 0 (0%), 1: 16 (53%), 2: 14 (47%)

| comparison | exact agreement | quadratic-weighted kappa | Gwet's AC2 (quadratic) |
|---|---|---|---|
| owner v2 vs LLM run 1 | 0.37 | 0.27 | 0.54 |
| owner v2 vs LLM run 2 | 0.37 | 0.21 | 0.56 |
| LLM run 1 vs run 2 | 0.93 | 0.86 | 0.97 |

| owner v2 \ LLM run 1 | 0 | 1 | 2 |
|---|---|---|---|
| **0** | 0 | 7 | 1 |
| **1** | 0 | 6 | 8 |
| **2** | 0 | 3 | 5 |

### Owner v2 vs LLM v2 — fresh P31-P45 (N = 15)

- owner v2: 0: 5 (33%), 1: 3 (20%), 2: 7 (47%)
- LLM run 1: 0: 1 (7%), 1: 9 (60%), 2: 5 (33%)

| comparison | exact agreement | quadratic-weighted kappa | Gwet's AC2 (quadratic) |
|---|---|---|---|
| owner v2 vs LLM run 1 | 0.33 | 0.06 | 0.26 |
| owner v2 vs LLM run 2 | 0.40 | 0.15 | 0.31 |
| LLM run 1 vs run 2 | 0.93 | 0.90 | 0.96 |

| owner v2 \ LLM run 1 | 0 | 1 | 2 |
|---|---|---|---|
| **0** | 0 | 3 | 2 |
| **1** | 1 | 2 | 0 |
| **2** | 0 | 4 | 3 |

### The owner's v2 twos under the v2 LLM judge

| pair | owner v2 | LLM run 1 | LLM run 2 |
|---|---|---|---|
| P06 | 2 | 2 | 2 |
| P07 | 2 | 1 | 1 |
| P11 | 2 | 2 | 2 |
| P12 | 2 | 2 | 2 |
| P16 | 2 | 1 | 1 |
| P21 | 2 | 2 | 1 |
| P27 | 2 | 1 | 1 |
| P28 | 2 | 2 | 2 |

4 of 8 owner-2 pairs got a 2 from the LLM in both runs.

### Per-axis agreement (owner's stated axes vs LLM run 1's stated matches)

*Owner recorded matched axes on 45 of 45 pairs; the LLM's matched-axes statement parsed on 43 of 45; both available on 43. Agreement = both say the axis matched, or both say it did not.*

| axis | pairs compared | agreement (matched?) |
|---|---|---|
| (a) | 43 | 0.74 |
| (b) | 43 | 0.63 |
| (c) | 43 | 0.47 |
| (d) | 43 | 0.77 |

### Per-system owner-v2 scores (all 45 judged pairs)

*A pair retrieved by two systems counts for both; n per rank cell.*

| system | judged pairs | mean v2 score | fraction scored 2 | rank 1 | rank 2 | rank 3 | rank 4 | rank 5 |
|---|---|---|---|---|---|---|---|---|
| bm25 | 16 | 1.00 | 0.31 | 0.67 (n=3) | 1.00 (n=3) | 1.25 (n=4) | 1.33 (n=3) | 0.67 (n=3) |
| openai_small | 20 | 1.10 | 0.35 | 1.00 (n=6) | 1.00 (n=3) | 1.50 (n=2) | 1.25 (n=4) | 1.00 (n=5) |
| structural | 11 | 1.09 | 0.36 | 1.50 (n=2) | 1.00 (n=2) | 1.33 (n=3) | 0.50 (n=2) | 1.00 (n=2) |

### Known limitation for the full pool

*The sheet and the judge both see only the first 40 commands of each run (80 chars each). Several fresh pairs hit this window: a run can edit or submit after command 40 and still read as 'never edits a repo file' or 'no verification' inside the window (the owner flagged this on P31, P34, P35, P40). Axis judgments on truncated runs are judgments of the window, not the run; the full pool should either raise the window or mark truncated runs explicitly.*

