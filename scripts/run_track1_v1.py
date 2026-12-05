"""M2: track 1 v1 — full-text embedding baselines added (ALFWorld).

The v0 systems recomputed plus: minilm_chunked (256-token chunks, mean-pooled),
bge_chunked (BAAI/bge-base-en-v1.5, 512-token chunks, mean-pooled), nomic_long
(nomic-ai/nomic-embed-text-v1.5, 8192-token window, full text in one pass),
and openai_small only if OPENAI_API_KEY is set. All systems run on the full
336-trajectory store (no subsample needed at this size). Writes
docs/results/track1-v1.md; docs/results/track1-v0.md stays untouched.

Run from the repo root (inside the venv):
    python scripts/run_track1_v1.py
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path

import numpy as np

from precedent.alfworld import load_corpus
from precedent.benchmark import (
    build_track1_items,
    make_bm25,
    make_minilm,
    make_rerank,
    make_structural,
    mean_word_overlap,
    pull_rate,
    recall_at_k,
    reciprocal_rank,
    trajectory_text,
)
from precedent.embedders import embed_corpus_chunked
from precedent.similarity import SignatureStore

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit_nebius_dataset import md_table  # noqa: E402
from run_track1 import CORPUS, ITEMS_OUT, K_VALUES, LABELS, N_BUCKETS, SEED, cell, dist  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "docs" / "results" / "track1-v1.md"


def make_dense(ids: list[str], emb: np.ndarray):
    by_id = {i: e for i, e in zip(ids, emb)}

    def rank(query_id: str) -> list[str]:
        q = by_id[query_id]
        scored = [(float(q @ by_id[c]), c) for c in ids if c != query_id]
        scored.sort(key=lambda s: (-s[0], s[1]))
        return [c for _, c in scored]
    return rank


def main() -> None:
    records = load_corpus(CORPUS, LABELS)
    trajs = json.loads(Path(CORPUS).read_text())["trajectories"]
    texts = {str(t["task_instance_id"]): trajectory_text(t) for t in trajs}
    ids = [r.run_id for r in records]
    store = SignatureStore(records)
    items = build_track1_items(CORPUS, LABELS, ITEMS_OUT)
    queries = [i for i in items if i.eligible]
    print(f"{len(items)} items, {len(queries)} eligible queries")
    print(f"  gold-set sizes: {dist([len(q.gold) for q in queries])}")

    from sentence_transformers import SentenceTransformer
    notes: list[str] = []
    timings: dict[str, float] = {}

    systems: dict[str, object] = {"structural": make_structural(records, store)}
    systems["bm25"] = make_bm25(ids, texts)
    systems["minilm (truncated, v0)"] = make_minilm(ids, texts)
    systems["structural+bm25 rerank"] = make_rerank(systems["structural"], texts)

    text_list = [texts[i] for i in ids]

    def add_dense(name: str, fn):
        t0 = time.time()
        try:
            emb = fn()
        except Exception as e:  # model download/run failed: skip and say so
            notes.append(f"{name} skipped ({type(e).__name__}: {e}).")
            print(f"NOTE: {notes[-1]}")
            return
        timings[name] = time.time() - t0
        systems[name] = make_dense(ids, np.asarray(emb))
        print(f"  {name}: embedded {len(ids)} texts in {timings[name]:.0f}s")

    mini = SentenceTransformer("all-MiniLM-L6-v2")
    add_dense("minilm_chunked", lambda: embed_corpus_chunked(text_list, mini, 256))

    def bge():
        m = SentenceTransformer("BAAI/bge-base-en-v1.5")
        return embed_corpus_chunked(text_list, m, 512)
    add_dense("bge_chunked", bge)

    def nomic():
        m = SentenceTransformer("nomic-ai/nomic-embed-text-v1.5", trust_remote_code=True)
        m.max_seq_length = 8192
        emb = m.encode([f"search_document: {t}" for t in text_list],
                       normalize_embeddings=True, show_progress_bar=False, batch_size=8)
        over = sum(len(m.tokenizer(t, add_special_tokens=False)["input_ids"]) > 8192
                   for t in text_list)
        notes.append(f"nomic_long: full text in one 8192-token pass, symmetric "
                     f"`search_document:` prefix on both sides; {over} of {len(text_list)} "
                     "texts exceeded the window and were truncated by the model.")
        return emb
    add_dense("nomic_long", nomic)

    if os.environ.get("OPENAI_API_KEY"):
        notes.append("openai_small: key present but not run in this build.")
    else:
        notes.append("openai_small skipped (OPENAI_API_KEY not set; no API spend).")

    rankings = {name: {q.query_id: fn(q.query_id) for q in queries}
                for name, fn in systems.items()}
    recall = {n: {k: [recall_at_k(rk[q.query_id], q.gold, k) for q in queries]
                  for k in K_VALUES} for n, rk in rankings.items()}
    mrr = {n: [reciprocal_rank(rk[q.query_id], q.gold) for q in queries]
           for n, rk in rankings.items()}
    pull = {n: [pull_rate(rk[q.query_id], q.doppelgangers, k=10) for q in queries]
            for n, rk in rankings.items()}
    chance_recall = {k: statistics.mean(q.chance[f"recall@{k}"] for q in queries)
                     for k in K_VALUES}
    chance_mrr = statistics.mean(q.chance["mrr"] for q in queries)
    chance_pull = statistics.mean(len(q.doppelgangers) / q.n_candidates for q in queries)

    overlap = {q.query_id: mean_word_overlap(texts[q.query_id],
                                             [texts[g] for g in q.gold]) for q in queries}
    ordered = sorted(queries, key=lambda q: (overlap[q.query_id], q.query_id))
    buckets = [ordered[round(b * len(ordered) / N_BUCKETS):
                       round((b + 1) * len(ordered) / N_BUCKETS)] for b in range(N_BUCKETS)]
    bucket_names = ["low overlap", "mid overlap", "high overlap"]

    def bucket_mrr(name, bucket):
        return [reciprocal_rank(rankings[name][q.query_id], q.gold) for q in bucket]

    winner = max(systems, key=lambda n: statistics.mean(bucket_mrr(n, buckets[0])))

    L: list = [
        "# Track 1 (ALFWorld, mechanism evidence) — v1 results",
        "",
        f"*Generated by scripts/run_track1_v1.py. v0 systems recomputed plus full-text "
        f"embedding baselines; N = {len(queries)} queries over a {len(records)}-trajectory "
        f"store; seed {SEED}; bootstrap 1,000 resamples, percentile 95% CIs. Chunked systems: "
        "consecutive chunks of the model's own wordpieces over the FULL trajectory text (no "
        "cap on this track), chunk embeddings mean-pooled then L2-normalized, cosine "
        "retrieval. minilm_chunked: all-MiniLM-L6-v2, 256-token chunks. bge_chunked: "
        "BAAI/bge-base-en-v1.5, 512-token chunks. Wall-clock embedding time: "
        + "; ".join(f"{n} {t:.0f}s" for n, t in timings.items()) + ".*",
        "",
        *[f"*{n}*" for n in notes],
        "",
        "## Recall@k",
        "",
        md_table(["system"] + [f"recall@{k}" for k in K_VALUES],
                 [[n] + [cell(recall[n][k]) for k in K_VALUES] for n in systems]
                 + [["chance"] + [f"{chance_recall[k]:.3f}" for k in K_VALUES]]),
        "",
        "## MRR",
        "",
        md_table(["system", "MRR"], [[n, cell(mrr[n])] for n in systems]
                 + [["chance", f"{chance_mrr:.3f}"]]),
        "",
        "## Doppelganger pull rate (fraction of top-10)",
        "",
        md_table(["system", "pull rate"], [[n, cell(pull[n])] for n in systems]
                 + [["chance", f"{chance_pull:.3f}"]]),
        "",
        "## Lexical-control split (MRR by query bucket)",
        "",
        md_table(["system"] + bucket_names,
                 [[n] + [cell(bucket_mrr(n, b)) for b in buckets] for n in systems]
                 + [["chance"] + [f"{statistics.mean(q.chance['mrr'] for q in b):.3f}"
                                  for b in buckets]]),
        "",
        f"On the low-overlap bucket, `{winner}` ranked first by MRR.",
        "",
    ]
    lines: list[str] = []
    for x in L:
        lines.extend(x if isinstance(x, list) else [x])
    OUT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)
