"""M2: track 2 under a held-out-repo split (exclude="repo").

Same 10,000 rows, same seed, same metrics as v1/v2, but no candidate may come
from the query's repo (parsed from instance_id exactly as repo_of does).
Systems: structural, bm25, minilm_chunked, bge_chunked (chunk embeddings
cached under data/cache/ and reused when present), openai_small (from the
data/cache npz ONLY; if absent it is skipped and said so — zero API spend),
length-only, random. Same-repo pull is 0 by construction; reported anyway as
a sanity row.

Writes docs/results/track2-heldout-repo.md: the full table plus a two-row
comparison of each system's AUC (k=10) under exclude="instance" (v2 numbers)
vs exclude="repo".

Run from the repo root (inside the venv):
    python scripts/run_track2_heldout_repo.py
"""

from __future__ import annotations

import os
import re
import sys
import time
from collections import Counter
from itertools import islice
from pathlib import Path

import numpy as np
from datasets import load_dataset
from sklearn.metrics import roc_auc_score

from precedent.benchmark_swe import (
    VectorBM25,
    boot_ci,
    exclusion_groups,
    majority_label,
    make_store,
    motif_matrix,
    repo_of,
    same_repo_fraction,
    success_fraction,
    topk_by_length,
    topk_from_sims,
    topk_random,
    verify_matrix,
)
from precedent.canonicalize import build_signature
from precedent.embedders import embed_corpus_chunked
from precedent.sweagent import to_trace_record

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit_nebius_dataset import md_table  # noqa: E402

DATASET = "nebius/SWE-agent-trajectories"
N = 10_000
KS = (5, 10)
K_EXIT = 10
K_PULL = 10
SEED = 0
TEXT_CAP = 20_000
WORD = re.compile(r"\w+")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "results" / "track2-heldout-repo.md"
CACHE = ROOT / "data" / "cache"

# AUC (k=10) under exclude="instance", copied from docs/results/track2-v2.md
# (as regenerated under deterministic tie-breaking; only structural moved).
V2_AUC10 = {
    "structural": 0.686, "bm25": 0.542, "minilm_chunked": 0.518,
    "bge_chunked": 0.501, "openai_small": 0.558, "length-only": 0.465,
    "random (chance)": 0.489,
}


def main() -> None:
    print(f"Streaming first {N:,} rows of {DATASET} ...")
    stream = load_dataset(DATASET, split="train", streaming=True)
    sigs, inst, target, exit_status, counts, texts = [], [], [], [], [], []
    for i, row in enumerate(islice(stream, N)):
        rec = to_trace_record(row, i)
        sig = build_signature(rec)
        sigs.append(sig)
        inst.append(rec.task_id)
        target.append(bool(row["target"]))
        exit_status.append(str(row["exit_status"]))
        counts.append(sig.tool_call_count)
        texts.append("\n".join(m.get("text") or "" for m in row["trajectory"])[:TEXT_CAP])
        if (i + 1) % 2000 == 0:
            print(f"  {i + 1:,} rows ...", flush=True)
    repos = [repo_of(x) for x in inst]
    groups = exclusion_groups(inst, "repo")
    y = np.array(target)
    exit_order = [s for s, _ in Counter(exit_status).most_common()]
    notes: list[str] = []
    timings: dict[str, float] = {}

    # the candidate pool must survive excluding the query's whole repo
    max_repo = max(Counter(groups).values())
    pool = max_repo + 64
    print(f"largest repo group: {max_repo:,} runs -> pool_size {pool:,}")

    def batched_topk(matmul, label=""):
        out = []
        for start in range(0, N, 500):
            sims = matmul(start, min(start + 500, N))
            for r in range(sims.shape[0]):
                out.append(topk_from_sims(sims[r], start + r, groups, max(KS),
                                          pool_size=pool))
            if label and (start + 500) % 2000 == 0:
                print(f"  {label}: {min(start + 500, N):,}/{N:,}", flush=True)
        return out

    store = make_store(sigs)
    x = motif_matrix(store)
    dev = verify_matrix(x, store, seed=SEED)
    nb: dict[str, list[list[int]]] = {}
    nb["structural"] = batched_topk(lambda a, b: (x[a:b] @ x.T).toarray(),
                                    label="structural")
    tokens = [WORD.findall(t.lower()) for t in texts]
    bm25 = VectorBM25(tokens)
    nb["bm25"] = batched_topk(
        lambda a, b: (bm25.query_matrix(range(a, b)) @ bm25.w.T).toarray(),
        label="bm25")

    def cached_chunked(name: str, model_name: str, chunk_tokens: int):
        cache = CACHE / f"{name}_track2.npz"
        if cache.exists():
            emb = np.load(cache)["emb"]
            print(f"  {name}: loaded {emb.shape[0]:,} cached embeddings")
            return emb
        from sentence_transformers import SentenceTransformer
        t0 = time.time()
        m = SentenceTransformer(model_name)
        emb = np.asarray(embed_corpus_chunked(texts, m, chunk_tokens, batch_size=32))
        timings[name] = time.time() - t0
        print(f"  {name}: embedded {N:,} texts in {timings[name]:.0f}s", flush=True)
        cache.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(cache, emb=emb)
        return emb

    def add_dense(name, fn):
        try:
            emb = fn()
        except Exception as e:  # a model download failure skips the system
            notes.append(f"{name} skipped ({type(e).__name__}: {e}).")
            print(f"NOTE: {notes[-1]}")
            return
        nb[name] = batched_topk(lambda a, b: emb[a:b] @ emb.T, label=name)

    add_dense("minilm_chunked",
              lambda: cached_chunked("minilm_chunked256", "all-MiniLM-L6-v2", 256))
    add_dense("bge_chunked",
              lambda: cached_chunked("bge_chunked512", "BAAI/bge-base-en-v1.5", 512))

    openai_cache = CACHE / "openai_track2.npz"
    if openai_cache.exists():
        add_dense("openai_small", lambda: np.load(openai_cache)["emb"])
        notes.append("openai_small read from data/cache/openai_track2.npz; no API call.")
    else:
        notes.append("openai_small skipped (no cached embeddings; zero-spend rule).")
        print(f"NOTE: {notes[-1]}")

    nb["length-only"] = topk_by_length(counts, inst, max(KS), exclude="repo",
                                       pool_size=pool)
    nb["random (chance)"] = topk_random(N, inst, max(KS), seed=SEED, exclude="repo")

    # sanity: the split rule held for every system
    for name, neigh in nb.items():
        assert all(repos[c] != repos[q] for q, cand in enumerate(neigh) for c in cand), name
    short = min(len(cand) for neigh in nb.values() for cand in neigh)
    print(f"split rule verified on every returned candidate; "
          f"smallest returned list: {short}")

    def cells(neigh):
        row = []
        for k in KS:
            scores = success_fraction(neigh, target, k)
            auc = roc_auc_score(y, scores)

            def stat(idx, s=scores):
                yy = y[idx]
                return None if yy.min() == yy.max() else roc_auc_score(yy, s[idx])
            lo, hi = boot_ci(stat, N, seed=SEED)
            row.append(f"{auc:.3f} [{lo:.3f}, {hi:.3f}]")
        pred = majority_label(neigh, exit_status, K_EXIT, exit_order)
        hit = np.array([p == t for p, t in zip(pred, exit_status)], dtype=float)
        lo, hi = boot_ci(lambda idx: float(hit[idx].mean()), N, seed=SEED)
        row.append(f"{hit.mean():.3f} [{lo:.3f}, {hi:.3f}]")
        pull = same_repo_fraction(neigh, repos, repos, K_PULL)
        lo, hi = boot_ci(lambda idx: float(pull[idx].mean()), N, seed=SEED)
        row.append(f"{pull.mean():.3f} [{lo:.3f}, {hi:.3f}]")
        return row

    print("Metrics ...")
    header = ["system", "AUC (k=5)", "AUC (k=10)",
              f"exit acc (k={K_EXIT})", f"repo pull (k={K_PULL}, sanity: 0 by construction)"]
    full_rows = [[n] + cells(v) for n, v in nb.items()]
    maj_acc = Counter(exit_status).most_common(1)[0][1] / N

    auc10 = {n: roc_auc_score(y, success_fraction(v, target, 10)) for n, v in nb.items()}
    winner = max(auc10, key=lambda n: auc10[n])

    comp_systems = [n for n in nb if n in V2_AUC10]
    comp = md_table(
        ["AUC (k=10)"] + comp_systems,
        [['exclude="instance" (v2)'] + [f"{V2_AUC10[n]:.3f}" for n in comp_systems],
         ['exclude="repo"'] + [f"{auc10[n]:.3f}" for n in comp_systems]])

    L: list = [
        "# Track 2 (SWE, primary) — held-out-repo split",
        "",
        f"*Generated by scripts/run_track2_heldout_repo.py. First {N:,} rows of "
        f"`{DATASET}` (streaming), {len(set(inst)):,} instances, {len(set(repos)):,} "
        "repos; split rule: NO candidate may come from the query's repo (instance_id "
        "parsed `<owner>__<repo>-<number>`), a strict superset of the v2 exclusion "
        f"(same instance_id). Largest repo group {max_repo:,} runs (candidate pool "
        f"{pool:,}). Success base rate {y.mean():.1%}; seed {SEED}; bootstrap 1,000 "
        f"resamples, percentile 95% CIs. Text systems read the trajectory text capped "
        f"at {TEXT_CAP:,} chars. Chunked systems as in v1 (minilm_chunked: "
        "all-MiniLM-L6-v2, 256-token chunks; bge_chunked: BAAI/bge-base-en-v1.5, "
        "512-token chunks; mean-pooled, L2-normalized). openai_small: "
        "text-embedding-3-small vectors from the v2 cache. Structural scorer verified "
        f"against motif_similarity (max deviation {dev:.1e}).*",
        "",
        "*Numbers regenerated under deterministic tie-breaking (commit 41c98a1); "
        "prior values differed by at most 0.01 and are in git history.*",
        "",
        *[f"*{n}*" for n in notes],
        "",
        f"## Full set (N = {N:,} queries, exclude=\"repo\")",
        "",
        md_table(header, full_rows + [["majority class", "", "", f"{maj_acc:.3f}", ""]]),
        "",
        "## Effect of removing repo lookalikes (AUC at k=10, per system)",
        "",
        comp,
        "",
        f"On AUC at k=10 under the held-out-repo split, `{winner}` ranked first.",
        "",
    ]
    lines: list[str] = []
    for item in L:
        lines.extend(item if isinstance(item, list) else [item])
    OUT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        import traceback
        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)
    sys.stdout.flush()
    os._exit(0)
