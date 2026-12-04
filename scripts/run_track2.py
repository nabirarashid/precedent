"""M2: run benchmark track 2 (SWE, primary) and write docs/results/track2-v0.md.

Design of record: docs/design/benchmark-design.md (v2). Streams the probe's
10,000 rows of nebius/SWE-agent-trajectories, keeps signatures + metadata +
capped raw text, and evaluates: structural (as shipped, sparse-verified),
BM25, MiniLM, length-only, and random (the chance row). Numbers only; the
one permitted line names the system that ranked first on Metric 1 at k=10.

Run from the repo root (inside the venv):
    python scripts/run_track2.py
"""

from __future__ import annotations

import os
import re
import sys
from collections import Counter
from itertools import islice
from pathlib import Path

import numpy as np
from datasets import load_dataset
from sklearn.metrics import roc_auc_score

from precedent.benchmark_swe import (
    VectorBM25,
    boot_ci,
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
from precedent.sweagent import to_trace_record

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit_nebius_dataset import md_table  # noqa: E402

DATASET = "nebius/SWE-agent-trajectories"
N = 10_000
KS = (5, 10)
K_EXIT = 10
K_PULL = 10
SEED = 0
TEXT_CAP = 20_000  # chars per run kept for BM25/MiniLM
WORD = re.compile(r"\w+")
OUT = Path(__file__).resolve().parent.parent / "docs" / "results" / "track2-v0.md"


def batched_topk(matmul, n, inst, k_max, batch=500, label=""):
    out = []
    for start in range(0, n, batch):
        sims = matmul(start, min(start + batch, n))
        for r in range(sims.shape[0]):
            out.append(topk_from_sims(sims[r], start + r, inst, k_max))
        if label and (start + batch) % 2000 == 0:
            print(f"  {label}: {min(start + batch, n):,}/{n:,}", flush=True)
    return out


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
    y = np.array(target)
    exit_order = [s for s, _ in Counter(exit_status).most_common()]
    capped = sum(len(t) == TEXT_CAP for t in texts)

    print("Structural: sparse motif matrix ...")
    store = make_store(sigs)
    x = motif_matrix(store)
    dev = verify_matrix(x, store, seed=SEED)
    print(f"  verified against motif_similarity on 50 random pairs (max |delta| = {dev:.2e})")
    nb_struct = batched_topk(lambda a, b: (x[a:b] @ x.T).toarray(), N, inst, max(KS),
                             label="structural")

    print("BM25: vectorized Okapi ...")
    tokens = [WORD.findall(t.lower()) for t in texts]
    bm25 = VectorBM25(tokens)
    nb_bm25 = batched_topk(
        lambda a, b: (bm25.query_matrix(range(a, b)) @ bm25.w.T).toarray(),
        N, inst, max(KS), batch=250, label="bm25")

    print("MiniLM: encoding ...")
    minilm_note = None
    nb_minilm = None
    try:
        from sentence_transformers import SentenceTransformer
        model = SentenceTransformer("all-MiniLM-L6-v2")
        seq = model.max_seq_length
        emb = model.encode(texts, normalize_embeddings=True, show_progress_bar=False,
                           batch_size=64)
        emb = np.asarray(emb)
        minilm_note = (f"MiniLM truncates input to {seq} wordpiece tokens: of each run's "
                       f"capped text it saw roughly the first {seq} wordpieces "
                       "(the issue statement and the first few steps), not the full trajectory.")
        nb_minilm = batched_topk(lambda a, b: emb[a:b] @ emb.T, N, inst, max(KS),
                                 label="minilm")
    except Exception as e:
        minilm_note = f"minilm unavailable ({type(e).__name__}: {e}); other systems reported."
        print(f"NOTE: {minilm_note}")

    print("Length-only + random ...")
    nb_len = topk_by_length(counts, inst, max(KS))
    nb_rand = topk_random(N, inst, max(KS), seed=SEED)

    systems = {"structural": nb_struct, "bm25": nb_bm25}
    if nb_minilm is not None:
        systems["minilm"] = nb_minilm
    systems["length-only"] = nb_len
    systems["random (chance)"] = nb_rand

    def auc_cell(nb, k):
        scores = success_fraction(nb, target, k)
        auc = roc_auc_score(y, scores)

        def stat(idx):
            yy = y[idx]
            return None if yy.min() == yy.max() else roc_auc_score(yy, scores[idx])
        lo, hi = boot_ci(stat, N, seed=SEED)
        return f"{auc:.3f} [{lo:.3f}, {hi:.3f}]"

    def acc_cell(nb):
        pred = majority_label(nb, exit_status, K_EXIT, exit_order)
        hit = np.array([p == t for p, t in zip(pred, exit_status)], dtype=float)
        lo, hi = boot_ci(lambda idx: float(hit[idx].mean()), N, seed=SEED)
        return f"{hit.mean():.3f} [{lo:.3f}, {hi:.3f}]"

    def pull_cell(nb):
        pull = same_repo_fraction(nb, repos, repos, K_PULL)
        lo, hi = boot_ci(lambda idx: float(pull[idx].mean()), N, seed=SEED)
        return f"{pull.mean():.3f} [{lo:.3f}, {hi:.3f}]"

    print("Metrics ...")
    m1_rows = [[name] + [auc_cell(nb, k) for k in KS] for name, nb in systems.items()]
    maj_acc = Counter(exit_status).most_common(1)[0][1] / N
    m2_rows = [[name, acc_cell(nb)] for name, nb in systems.items()]
    m2_rows.append(["majority class", f"{maj_acc:.3f}"])
    m3_rows = [[name, pull_cell(nb)] for name, nb in systems.items()]

    auc10 = {name: roc_auc_score(y, success_fraction(nb, target, 10))
             for name, nb in systems.items()}
    winner = max(auc10, key=lambda n: auc10[n])

    L: list = [
        "# Track 2 (SWE, primary) — v0 results",
        "",
        f"*Generated by scripts/run_track2.py per docs/design/benchmark-design.md (v2). "
        f"First {N:,} rows of `{DATASET}` (streaming), {len(set(inst)):,} instances, "
        f"{len(set(repos)):,} repos; every run is a query; candidates exclude the query's "
        f"instance_id. Success base rate {y.mean():.1%}. Bootstrap: 1,000 resamples over "
        f"queries, seed {SEED}, percentile 95% CIs. Raw text capped at {TEXT_CAP:,} chars per "
        f"run for the text systems ({capped:,} runs hit the cap). The structural scorer is the "
        "shipped weighted n-gram motif cosine, computed as a sparse matrix and verified against "
        f"motif_similarity on 50 random pairs (max deviation {dev:.1e}); BM25 is a vectorized "
        "Okapi implementation tested for exact agreement with rank_bm25. Values rounded to 3 "
        "decimals.*",
        "",
        *([f"*{minilm_note}*", ""] if minilm_note else []),
        "## Metric 1: outcome AUC of the top-k success fraction",
        "",
        md_table(["system", "AUC (k=5)", "AUC (k=10)"], m1_rows),
        "",
        f"## Metric 2: exit-status accuracy (top-{K_EXIT} majority)",
        "",
        md_table(["system", "accuracy"], m2_rows),
        "",
        f"## Metric 3: same-repo pull (fraction of top-{K_PULL} from the query's repo)",
        "",
        md_table(["system", "pull"], m3_rows),
        "",
        f"On Metric 1 at k=10, `{winner}` ranked first.",
        "",
    ]
    lines: list[str] = []
    for item in L:
        lines.extend(item if isinstance(item, list) else [item])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
    sys.stdout.flush()  # os._exit skips buffer flushing when stdout is piped
    os._exit(0)  # datasets streaming can hang on connection cleanup
