"""M2: SWE neighbor-predictivity probe over nebius/SWE-agent-trajectories.

Question: do a run's structural neighbors predict its outcome (target) and
exit_status above chance, beyond what run length alone predicts, and beyond
what lexical neighbors predict?

Streams the first 10,000 rows (streaming=True), converts each row to a
Signature immediately via the sweagent adapter, and keeps only: signature,
instance_id, model_name, target, exit_status, tool-call count, and raw
trajectory text for a fixed-seed 2,000-run subsample (the lexical baseline).

Leave-one-out neighbor prediction, k in {5, 10}, excluding neighbors from the
query's own instance_id (same-task runs are near-duplicates; the probe is
about generalization):
  A. structural kNN: the shipped weighted n-gram motif scorer. Computed as a
     sparse cosine matrix (count x IDF vectors, the exact motif_similarity
     math) for speed, and VERIFIED against similarity.motif_similarity on
     random pairs before use.
  B. length-only kNN: nearest tool-call count (the control).
  C. lexical kNN: TF-IDF cosine over raw trajectory text, on the subsample;
     A and B are recomputed on the same subsample for a fair comparison.

Predict target by neighbor success fraction (ROC-AUC; base rate ~16.7%) and
exit_status by neighbor majority at k=10 (accuracy vs the majority class).
Bootstrap 95% CIs over queries (1,000 resamples). Writes
docs/notes/swe-predictivity.md. Measure and report only.

Run from the repo root (inside the venv):
    python scripts/probe_swe_predictivity.py
"""

from __future__ import annotations

import os
import random
import statistics
import sys
from collections import Counter
from itertools import islice
from pathlib import Path

import numpy as np
from datasets import load_dataset
from scipy.sparse import csr_matrix
from sklearn.metrics import roc_auc_score

from precedent.canonicalize import build_signature
from precedent.similarity import SignatureStore, motif_similarity, ngram_counts
from precedent.sweagent import ACI_COMMANDS, to_trace_record

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit_nebius_dataset import md_table  # noqa: E402

DATASET = "nebius/SWE-agent-trajectories"
N = 10_000
SUB = 2_000
KS = (5, 10)
K_EXIT = 10
SEED = 0
TOP_POOL = 256  # > max trajectories per instance (98): enough to survive exclusion
OUT = Path(__file__).resolve().parent.parent / "docs" / "notes" / "swe-predictivity.md"


def make_store(sigs) -> SignatureStore:
    """A SignatureStore over prebuilt signatures (records were discarded)."""
    store = SignatureStore([])
    store.signatures = list(sigs)
    store.doc_freq = Counter()
    for s in store.signatures:
        store.doc_freq.update(set(ngram_counts(s, store.n_max)))
    return store


def motif_matrix(store: SignatureStore) -> csr_matrix:
    """Row i = L2-normalized (count x IDF) vector of signature i: the exact
    motif_similarity vector, so X @ X.T is the pairwise weighted cosine."""
    idf = store.idf_weights()
    cols = {g: j for j, g in enumerate(idf)}
    data, indices, indptr = [], [], [0]
    for s in store.signatures:
        for g, c in ngram_counts(s, store.n_max).items():
            indices.append(cols[g])
            data.append(c * idf[g])
        indptr.append(len(data))
    x = csr_matrix((np.array(data), np.array(indices), np.array(indptr)),
                   shape=(len(store.signatures), len(cols)))
    norms = np.sqrt(x.multiply(x).sum(axis=1)).A1
    norms[norms == 0] = 1.0
    x = csr_matrix(x.multiply(1.0 / norms[:, None]))
    return x


def verify_matrix(x: csr_matrix, store: SignatureStore, n_pairs: int = 50) -> float:
    """Assert the matrix cosine equals the shipped scorer on random pairs."""
    rng = random.Random(SEED)
    idf = store.idf_weights()
    worst = 0.0
    for _ in range(n_pairs):
        i, j = rng.randrange(len(store.signatures)), rng.randrange(len(store.signatures))
        fast = float((x[i] @ x[j].T).toarray()[0, 0])
        slow = motif_similarity(store.signatures[i], store.signatures[j], idf, store.n_max)
        worst = max(worst, abs(fast - slow))
    assert worst < 1e-9, f"fast cosine deviates from motif_similarity by {worst}"
    return worst


def topk_neighbors_struct(x: csr_matrix, inst: list[str], k_max: int) -> list[list[int]]:
    """Per row: indices of the k_max most-similar OTHER-instance rows."""
    n = x.shape[0]
    out: list[list[int]] = []
    batch = 500
    for start in range(0, n, batch):
        sims = (x[start:start + batch] @ x.T).toarray()
        for r in range(sims.shape[0]):
            q = start + r
            row = sims[r]
            row[q] = -np.inf
            pool = np.argpartition(-row, min(TOP_POOL, n - 1))[:TOP_POOL]
            pool = pool[np.argsort(-row[pool], kind="stable")]
            keep = [int(c) for c in pool if inst[c] != inst[q]][:k_max]
            out.append(keep)
        if (start + batch) % 2000 == 0:
            print(f"  structural kNN: {min(start + batch, n):,}/{n:,}", flush=True)
    return out


def topk_neighbors_length(counts: list[int], inst: list[str], k_max: int) -> list[list[int]]:
    """Per row: k_max other-instance rows with the nearest tool-call count
    (ties by row index, deterministic)."""
    arr = np.array(counts)
    order = np.argsort(arr, kind="stable")
    out: list[list[int]] = []
    n = len(counts)
    for q in range(n):
        diffs = np.abs(arr - arr[q])
        diffs[q] = np.iinfo(np.int64).max
        pool = np.lexsort((np.arange(n), diffs))[:TOP_POOL]
        out.append([int(c) for c in pool if inst[c] != inst[q]][:k_max])
    return out


def topk_neighbors_dense(sims: np.ndarray, inst: list[str], k_max: int) -> list[list[int]]:
    out = []
    for q in range(sims.shape[0]):
        row = sims[q].copy()
        row[q] = -np.inf
        pool = np.argsort(-row, kind="stable")[:TOP_POOL]
        out.append([int(c) for c in pool if inst[c] != inst[q]][:k_max])
    return out


def success_fraction(neigh: list[list[int]], target: list[bool], k: int) -> np.ndarray:
    return np.array([statistics.mean(target[c] for c in nb[:k]) if nb else 0.0
                     for nb in neigh])


def majority_exit(neigh: list[list[int]], exit_status: list[str], k: int,
                  global_order: list[str]) -> list[str]:
    rank = {s: r for r, s in enumerate(global_order)}  # tie-break: global frequency
    out = []
    for nb in neigh:
        votes = Counter(exit_status[c] for c in nb[:k])
        out.append(min(votes, key=lambda s: (-votes[s], rank.get(s, 99), s))
                   if votes else global_order[0])
    return out


def boot_ci(stat_fn, n_queries: int, n_resamples: int = 1000) -> tuple[float, float]:
    rng = np.random.default_rng(SEED)
    vals = []
    for _ in range(n_resamples):
        idx = rng.integers(0, n_queries, n_queries)
        v = stat_fn(idx)
        if v is not None:
            vals.append(v)
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[min(int(0.975 * len(vals)), len(vals) - 1)]


def auc_cell(scores: np.ndarray, y: np.ndarray) -> str:
    auc = roc_auc_score(y, scores)

    def stat(idx):
        yy = y[idx]
        if yy.min() == yy.max():
            return None
        return roc_auc_score(yy, scores[idx])
    lo, hi = boot_ci(stat, len(y))
    return f"{auc:.3f} [{lo:.3f}, {hi:.3f}]"


def acc_cell(pred: list[str], truth: list[str]) -> str:
    hit = np.array([p == t for p, t in zip(pred, truth)], dtype=float)
    lo, hi = boot_ci(lambda idx: float(hit[idx].mean()), len(hit))
    return f"{hit.mean():.3f} [{lo:.3f}, {hi:.3f}]"


def main() -> None:
    print(f"Streaming first {N:,} rows of {DATASET} ...")
    stream = load_dataset(DATASET, split="train", streaming=True)
    sub_idx = set(random.Random(SEED).sample(range(N), SUB))

    sigs, inst, models, target, exit_status, counts = [], [], [], [], [], []
    texts: dict[int, str] = {}
    for i, row in enumerate(islice(stream, N)):
        rec = to_trace_record(row, i)
        sig = build_signature(rec)
        sigs.append(sig)
        inst.append(rec.task_id)
        models.append(rec.agent_label)
        target.append(bool(row["target"]))
        exit_status.append(str(row["exit_status"]))
        counts.append(sig.tool_call_count)
        if i in sub_idx:
            texts[i] = "\n".join(m.get("text") or "" for m in row["trajectory"])
        if (i + 1) % 2000 == 0:
            print(f"  {i + 1:,} rows ...", flush=True)

    aci_seen = sorted({t for s in sigs for t in s.canonical_steps if not t.startswith("bash.")})
    bash_seen = Counter(t for s in sigs for t in s.canonical_steps if t.startswith("bash."))
    print(f"ACI tokens seen: {aci_seen}")

    store = make_store(sigs)
    x = motif_matrix(store)
    dev = verify_matrix(x, store)
    print(f"Fast cosine verified against motif_similarity on 50 random pairs "
          f"(max |delta| = {dev:.2e})")

    y = np.array(target)
    exit_order = [s for s, _ in Counter(exit_status).most_common()]

    print("Full store (N=10,000): structural + length kNN ...")
    nb_a = topk_neighbors_struct(x, inst, max(KS))
    nb_b = topk_neighbors_length(counts, inst, max(KS))

    full_rows = []
    for name, nb in (("A. structural kNN", nb_a), ("B. length-only kNN", nb_b)):
        full_rows.append([name]
                         + [auc_cell(success_fraction(nb, target, k), y) for k in KS]
                         + [acc_cell(majority_exit(nb, exit_status, K_EXIT, exit_order),
                                     exit_status)])
    maj_acc_full = Counter(exit_status).most_common(1)[0][1] / len(exit_status)
    full_rows.append(["chance / majority", "0.500", "0.500", f"{maj_acc_full:.3f}"])

    print("Subsample (N=2,000): structural + length + lexical ...")
    sub = sorted(sub_idx)
    s_sigs = [sigs[i] for i in sub]
    s_inst = [inst[i] for i in sub]
    s_target = [target[i] for i in sub]
    s_exit = [exit_status[i] for i in sub]
    s_counts = [counts[i] for i in sub]
    s_store = make_store(s_sigs)
    s_x = motif_matrix(s_store)
    nb_sa = topk_neighbors_struct(s_x, s_inst, max(KS))
    nb_sb = topk_neighbors_length(s_counts, s_inst, max(KS))

    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import linear_kernel
    tfidf = TfidfVectorizer(lowercase=True).fit_transform(texts[i] for i in sub)
    sims_c = linear_kernel(tfidf)  # cosine: TfidfVectorizer L2-normalizes
    nb_sc = topk_neighbors_dense(sims_c, s_inst, max(KS))

    sy = np.array(s_target)
    sub_rows = []
    for name, nb in (("A. structural kNN", nb_sa), ("B. length-only kNN", nb_sb),
                     ("C. lexical kNN (TF-IDF)", nb_sc)):
        sub_rows.append([name]
                        + [auc_cell(success_fraction(nb, s_target, k), sy) for k in KS]
                        + [acc_cell(majority_exit(nb, s_exit, K_EXIT, exit_order), s_exit)])
    maj_acc_sub = Counter(s_exit).most_common(1)[0][1] / len(s_exit)
    sub_rows.append(["chance / majority", "0.500", "0.500", f"{maj_acc_sub:.3f}"])

    # verdict numbers (k=10, subsample for the A-vs-C comparison)
    auc_a10 = roc_auc_score(y, success_fraction(nb_a, target, 10))
    auc_b10 = roc_auc_score(y, success_fraction(nb_b, target, 10))
    auc_sa10 = roc_auc_score(sy, success_fraction(nb_sa, s_target, 10))
    auc_sc10 = roc_auc_score(sy, success_fraction(nb_sc, s_target, 10))

    header = ["system", "AUC (k=5)", "AUC (k=10)", f"exit-status acc (k={K_EXIT})"]
    L: list = [
        "# SWE neighbor-predictivity probe — Dec 4, 2026",
        "",
        f"*Generated by scripts/probe_swe_predictivity.py. First {N:,} rows of `{DATASET}` "
        f"(streaming), seed {SEED}. Leave-one-out kNN excluding same-instance neighbors. "
        "Outcome base rate "
        f"{y.mean():.1%} success. AUC of the neighbor success fraction; exit_status accuracy of "
        f"the k={K_EXIT} neighbor majority vs the majority class. Bootstrap 95% CIs, 1,000 "
        "resamples over queries. The structural scorer is the shipped weighted n-gram motif "
        "cosine, computed as a sparse matrix and verified against motif_similarity on 50 random "
        f"pairs (max deviation {dev:.1e}). Measurements only.*",
        "",
        f"Distinct ACI command tokens found ({len(aci_seen)}): "
        + ", ".join(f"`{t}`" for t in aci_seen) + ".",
        "",
        f"Shell commands routed through bash canonicalization: {sum(bash_seen.values()):,} calls, "
        f"{len(bash_seen)} distinct programs; top 10: "
        + ", ".join(f"`{t}` ({c:,})" for t, c in bash_seen.most_common(10)) + ".",
        "",
        f"## Full store (N = {N:,} runs, {len(set(inst)):,} instances)",
        "",
        md_table(header, full_rows),
        "",
        f"## Subsample (N = {SUB:,} runs, fixed-seed; all three systems on the same store)",
        "",
        md_table(header, sub_rows),
        "",
        "## Verdict",
        "",
        f"**Does structure beat chance?** AUC(A, k=10) = {auc_a10:.3f} vs 0.500 on the full "
        f"store: {'yes' if auc_a10 > 0.5 else 'no'}. "
        f"**Does structure beat the length-only control?** AUC(A, k=10) = {auc_a10:.3f} vs "
        f"AUC(B, k=10) = {auc_b10:.3f}: {'yes' if auc_a10 > auc_b10 else 'no'}. "
        f"**Does structure beat lexical neighbors?** On the {SUB:,}-run subsample, "
        f"AUC(A, k=10) = {auc_sa10:.3f} vs AUC(C, k=10) = {auc_sc10:.3f}: "
        f"{'yes' if auc_sa10 > auc_sc10 else 'no'}.",
        "",
    ]
    lines: list[str] = []
    for item in L:
        lines.extend(item if isinstance(item, list) else [item])
    OUT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
    sys.stdout.flush()  # os._exit skips buffer flushing when stdout is piped
    os._exit(0)  # datasets streaming can hang on connection cleanup
