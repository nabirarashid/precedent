"""Diagnostic (Jan 2): ALFWorld shallow control — do verb counts alone recover
the track-1 result?

Runs the track-1 harness unchanged (same 299 eligible queries, same gold rule,
same exact hypergeometric chance, same bootstrap seed) with three systems:
  (a) unigram_cosine: plain cosine over per-run verb counts (no n-grams, no IDF);
  (b) shallow_knn: per-run features = step count, count of each verb in the
      13-verb action table, distinct-verb count; z-scored; Euclidean NN;
  (c) structural: as published (weighted 1-3-gram motifs), recomputed here.
Reports recall@1, MRR, low-overlap-bucket MRR and doppelganger pull with 95%
CIs plus the chance row, then a paired bootstrap (1,000 resamples of the same
queries, seed 0) on structural minus (a) and structural minus (b) for recall@1
and for low-overlap MRR. Zero spend. Writes docs/notes/alfworld-shallow-control.md.

Run from the repo root (inside the venv):
    python scripts/run_alfworld_shallow_control.py
"""

from __future__ import annotations

import json
import os
import random
import statistics
import sys
from pathlib import Path

from precedent.alfworld import ACTION_PATTERNS, load_corpus
from precedent.benchmark import (
    build_track1_items,
    make_shallow_knn,
    make_structural,
    make_unigram_cosine,
    mean_word_overlap,
    pull_rate,
    recall_at_k,
    reciprocal_rank,
    trajectory_text,
)
from precedent.similarity import SignatureStore

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit_nebius_dataset import md_table  # noqa: E402
from run_track1 import CORPUS, ITEMS_OUT, LABELS, N_BUCKETS, SEED, cell  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "docs" / "notes" / "alfworld-shallow-control.md"
N_RESAMPLES = 1000
VERBS = [verb for _, verb in ACTION_PATTERNS]  # the 13-verb table, in grammar order


def pct_ci(vals: list[float]) -> tuple[float, float]:
    """Percentile 95% CI, same convention as benchmark.bootstrap_ci."""
    vals = sorted(vals)
    n = len(vals)
    return vals[int(0.025 * n)], vals[min(int(0.975 * n), n - 1)]


def main() -> None:
    records = load_corpus(CORPUS, LABELS)
    trajs = json.loads(Path(CORPUS).read_text())["trajectories"]
    texts = {str(t["task_instance_id"]): trajectory_text(t) for t in trajs}
    store = SignatureStore(records)
    items = build_track1_items(CORPUS, LABELS, ITEMS_OUT)
    queries = [i for i in items if i.eligible]
    print(f"{len(items)} items, {len(queries)} eligible queries; "
          f"{len(VERBS)}-verb table: {VERBS}")

    systems = {
        "structural": make_structural(records, store),
        "unigram_cosine": make_unigram_cosine(store),
        "shallow_knn": make_shallow_knn(store, VERBS),
    }
    rankings = {n: {q.query_id: fn(q.query_id) for q in queries}
                for n, fn in systems.items()}

    r1 = {n: [recall_at_k(rk[q.query_id], q.gold, 1) for q in queries]
          for n, rk in rankings.items()}
    mrr = {n: [reciprocal_rank(rk[q.query_id], q.gold) for q in queries]
           for n, rk in rankings.items()}
    pull = {n: [pull_rate(rk[q.query_id], q.doppelgangers, k=10) for q in queries]
            for n, rk in rankings.items()}

    # lexical-control split, exactly as the published harness builds it
    overlap = {q.query_id: mean_word_overlap(texts[q.query_id],
                                             [texts[g] for g in q.gold]) for q in queries}
    ordered = sorted(queries, key=lambda q: (overlap[q.query_id], q.query_id))
    buckets = [ordered[round(b * len(ordered) / N_BUCKETS):
                       round((b + 1) * len(ordered) / N_BUCKETS)] for b in range(N_BUCKETS)]
    low = buckets[0]
    q_index = {q.query_id: i for i, q in enumerate(queries)}
    low_idx = {q_index[q.query_id] for q in low}

    def low_mrr(name: str) -> list[float]:
        return [reciprocal_rank(rankings[name][q.query_id], q.gold) for q in low]

    chance = {
        "recall@1": statistics.mean(q.chance["recall@1"] for q in queries),
        "mrr": statistics.mean(q.chance["mrr"] for q in queries),
        "low_mrr": statistics.mean(q.chance["mrr"] for q in low),
        "pull": statistics.mean(len(q.doppelgangers) / q.n_candidates for q in queries),
    }

    per_system = md_table(
        ["system", "recall@1", "MRR", "MRR (low overlap)", "doppelganger pull"],
        [[n, cell(r1[n]), cell(mrr[n]), cell(low_mrr(n)), cell(pull[n])]
         for n in systems]
        + [["chance", f"{chance['recall@1']:.3f}", f"{chance['mrr']:.3f}",
            f"{chance['low_mrr']:.3f}", f"{chance['pull']:.3f}"]])

    # paired bootstrap on the differences: one resample of the 299 queries per
    # iteration, both differences and both metrics computed on that resample
    controls = ["unigram_cosine", "shallow_knn"]
    point = {}
    boots = {(c, m): [] for c in controls for m in ("recall@1", "low_mrr")}
    for c in controls:
        point[(c, "recall@1")] = statistics.mean(r1["structural"]) - statistics.mean(r1[c])
        point[(c, "low_mrr")] = (statistics.mean(low_mrr("structural"))
                                 - statistics.mean(low_mrr(c)))
    rng = random.Random(SEED)
    nq = len(queries)
    for _ in range(N_RESAMPLES):
        idx = rng.choices(range(nq), k=nq)
        low_sample = [i for i in idx if i in low_idx]
        for c in controls:
            boots[(c, "recall@1")].append(
                statistics.mean(r1["structural"][i] - r1[c][i] for i in idx))
            boots[(c, "low_mrr")].append(
                statistics.mean(mrr["structural"][i] - mrr[c][i] for i in low_sample)
                if low_sample else 0.0)

    diff_rows, sentences = [], []
    for c in controls:
        for m, label in (("recall@1", "recall@1"), ("low_mrr", "low-overlap MRR")):
            lo, hi = pct_ci(boots[(c, m)])
            p = point[(c, m)]
            diff_rows.append([f"structural - {c}", label,
                              f"{p:+.3f}", f"[{lo:+.3f}, {hi:+.3f}]"])
            verdict = "excludes 0" if (lo > 0 or hi < 0) else "does NOT exclude 0"
            sentences.append(
                f"Structural minus {c} on {label} is {p:+.3f} with 95% CI "
                f"[{lo:+.3f}, {hi:+.3f}]: the CI {verdict}.")

    body = [
        "# ALFWorld shallow control: do verb counts alone recover the track-1 result?",
        "",
        f"*Generated by scripts/run_alfworld_shallow_control.py. Track-1 harness "
        f"unchanged: same {nq} eligible queries, gold rule, exact hypergeometric "
        f"chance and bootstrap seed ({SEED}) as docs/results/track1-v2.md; 1,000 "
        "resamples, percentile 95% CIs. unigram_cosine: plain cosine over per-run "
        "verb counts (the canonical tokens, i.e. parsed action verbs including the "
        "rare unrecognized first-word tokens); no n-grams, no IDF. shallow_knn: "
        "per-run features = step count, count of each of the 13 grammar verbs "
        f"({', '.join(VERBS)}), distinct-verb count; z-scored over the store; "
        "Euclidean nearest neighbors. structural: the shipped weighted 1-3-gram "
        "motif cosine, recomputed in this run. Low-overlap bucket: the same "
        "lexical-control tercile split as the published results. Paired bootstrap: "
        "in each of 1,000 iterations the queries are resampled once (seed "
        f"{SEED}) and both differences are computed on that resample for both "
        "metrics; low-overlap MRR uses the resampled queries that fall in the "
        "(fixed) low-overlap bucket. Values rounded to 3 decimals.*",
        "",
        "## Per-system results",
        "",
        *per_system,
        "",
        "## Paired bootstrap on the differences",
        "",
        *md_table(["difference", "metric", "point", "95% CI"], diff_rows),
        "",
        *sentences,
        "",
    ]
    OUT.write_text("\n".join(body) + "\n")
    print("\n".join(body))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)
