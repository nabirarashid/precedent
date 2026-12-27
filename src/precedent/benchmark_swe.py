"""Benchmark harness, track 2 (SWE, primary). Consumes the library as shipped.

Design of record: docs/design/benchmark-design.md (v2). The runner lives in
scripts/run_track2.py. This module holds:

- a SignatureStore builder over prebuilt signatures (the streaming runner
  discards TraceRecords immediately),
- the sparse structural scorer: rows are L2-normalized (count x IDF) n-gram
  vectors, the exact motif_similarity math, with an equality assertion
  against the shipped scorer on random pairs (verify_matrix),
- a vectorized Okapi BM25 (k1=1.5, b=0.75, epsilon=0.25): the same scores
  rank_bm25.BM25Okapi produces, computed as one sparse matrix product per
  query batch instead of a per-term Python loop (tests assert exact
  agreement with rank_bm25 on a synthetic corpus),
- top-k neighbor selection that EXCLUDES candidates from the query's own
  instance_id (no task-identity leakage) or, via exclusion_groups(exclude=
  "repo"), from the query's whole repo (held-out-repo split),
- the track-2 metrics: success-fraction AUC, exit-status majority accuracy,
  same-repo pull, and a numpy bootstrap CI.
"""

from __future__ import annotations

import math
import random
import statistics
from collections import Counter
from typing import Callable, Optional, Sequence

import numpy as np
from scipy.sparse import csr_matrix

from .canonicalize import Signature
from .similarity import SignatureStore, motif_similarity, ngram_counts

TOP_POOL = 256  # > max trajectories per instance (98): survives the exclusion


def repo_of(instance_id: str) -> str:
    """SWE-bench convention: `<owner>__<repo>-<number>`."""
    return instance_id.rsplit("-", 1)[0]


# ---------------------------------------------------------------- structural

def make_store(sigs: Sequence[Signature]) -> SignatureStore:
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
    data: list[float] = []
    indices: list[int] = []
    indptr = [0]
    for s in store.signatures:
        for g, c in ngram_counts(s, store.n_max).items():
            indices.append(cols[g])
            data.append(c * idf[g])
        indptr.append(len(data))
    x = csr_matrix((np.array(data), np.array(indices), np.array(indptr)),
                   shape=(len(store.signatures), len(cols)))
    norms = np.sqrt(x.multiply(x).sum(axis=1)).A1
    norms[norms == 0] = 1.0
    return csr_matrix(x.multiply(1.0 / norms[:, None]))


def verify_matrix(x: csr_matrix, store: SignatureStore, n_pairs: int = 50,
                  seed: int = 0) -> float:
    """Assert the matrix cosine equals the shipped scorer on random pairs."""
    rng = random.Random(seed)
    idf = store.idf_weights()
    worst = 0.0
    n = len(store.signatures)
    for _ in range(n_pairs):
        i, j = rng.randrange(n), rng.randrange(n)
        fast = float((x[i] @ x[j].T).toarray()[0, 0])
        slow = motif_similarity(store.signatures[i], store.signatures[j], idf, store.n_max)
        worst = max(worst, abs(fast - slow))
    assert worst < 1e-9, f"fast cosine deviates from motif_similarity by {worst}"
    return worst


# ---------------------------------------------------------------- BM25 (vectorized Okapi)

class VectorBM25:
    """Okapi BM25 with rank_bm25.BM25Okapi's exact scoring (k1, b, epsilon and
    the negative-IDF floor), vectorized: scores(queries) = Q @ W.T, where
    W[d, t] = idf(t) * f(t,d) * (k1+1) / (f(t,d) + k1*(1 - b + b*len_d/avgdl))
    and Q[q, t] = the query's term count (duplicated query terms add, exactly
    as BM25Okapi.get_scores iterating the query list)."""

    def __init__(self, docs: Sequence[Sequence[str]], k1: float = 1.5,
                 b: float = 0.75, epsilon: float = 0.25):
        n = len(docs)
        self.vocab: dict[str, int] = {}
        counts: list[Counter] = []
        df: Counter = Counter()
        for doc in docs:
            c = Counter(doc)
            counts.append(c)
            df.update(c.keys())
            for t in c:
                self.vocab.setdefault(t, len(self.vocab))
        idf = {t: math.log(n - f + 0.5) - math.log(f + 0.5) for t, f in df.items()}
        avg_idf = sum(idf.values()) / len(idf) if idf else 0.0
        idf = {t: (v if v >= 0 else epsilon * avg_idf) for t, v in idf.items()}
        doc_len = np.array([sum(c.values()) for c in counts], dtype=float)
        avgdl = doc_len.mean() if n else 0.0

        data: list[float] = []
        indices: list[int] = []
        indptr = [0]
        for d, c in enumerate(counts):
            denom_base = k1 * (1 - b + b * doc_len[d] / avgdl)
            for t, f in c.items():
                indices.append(self.vocab[t])
                data.append(idf[t] * f * (k1 + 1) / (f + denom_base))
            indptr.append(len(data))
        self.w = csr_matrix((np.array(data), np.array(indices), np.array(indptr)),
                            shape=(n, len(self.vocab)))
        self._counts = counts  # query vectors reuse the per-doc counts

    def query_matrix(self, query_docs: Optional[Sequence[int]] = None) -> csr_matrix:
        """Q rows = term counts of the given doc indices (default: all docs),
        restricted to the corpus vocabulary (an unseen term scores 0 anyway)."""
        rows = range(len(self._counts)) if query_docs is None else query_docs
        data: list[float] = []
        indices: list[int] = []
        indptr = [0]
        for r in rows:
            for t, f in self._counts[r].items():
                indices.append(self.vocab[t])
                data.append(f)
            indptr.append(len(data))
        return csr_matrix((np.array(data), np.array(indices), np.array(indptr)),
                          shape=(len(indptr) - 1, len(self.vocab)))

    def scores(self, query_tokens: Sequence[str]) -> np.ndarray:
        """Scores of one tokenized query against every doc (rank_bm25 shape)."""
        c = Counter(t for t in query_tokens if t in self.vocab)
        q = csr_matrix((np.array([float(v) for v in c.values()]),
                        np.array([self.vocab[t] for t in c]),
                        np.array([0, len(c)])), shape=(1, len(self.vocab)))
        return (q @ self.w.T).toarray()[0]


# ---------------------------------------------------------------- neighbors

def exclusion_groups(inst: Sequence[str], exclude: str = "instance") -> list[str]:
    """The candidate-exclusion mode. "instance" (the default harness behavior)
    drops candidates from the query's own instance_id; "repo" drops every
    candidate from the query's repo (held-out-repo split). The returned labels
    feed the `inst` argument of the top-k helpers, which exclude label-equal
    candidates; compute them once per corpus, not per query."""
    if exclude == "instance":
        return list(inst)
    if exclude == "repo":
        return [repo_of(i) for i in inst]
    raise ValueError(f'unknown exclude mode {exclude!r}; use "instance" or "repo"')


def filter_topk(order: Sequence[int], query: int, inst: Sequence[str],
                k_max: int) -> list[int]:
    """Keep the first k_max candidates whose group label differs from the
    query's (labels from exclusion_groups; raw instance ids = instance mode)."""
    return [int(c) for c in order
            if c != query and inst[c] != inst[query]][:k_max]


def topk_from_sims(sims_row: np.ndarray, query: int, inst: Sequence[str],
                   k_max: int, pool_size: Optional[int] = None) -> list[int]:
    """pool_size must exceed the largest exclusion group plus k_max (TOP_POOL
    covers instance mode; repo mode passes a larger pool when a repo is big).

    Deterministic across processes: similarities are rounded to 9 decimals
    (summation-order float dust from hash-seed-dependent vocabulary order is
    smaller) and ties are broken by lowest row index, as in
    scripts/find_visual_pairs.py."""
    p = pool_size or TOP_POOL
    row = np.round(sims_row, 9)
    row[query] = -np.inf
    pool = np.lexsort((np.arange(len(row)), -row))[:p]
    return filter_topk(pool, query, inst, k_max)


def topk_by_length(counts: Sequence[int], inst: Sequence[str], k_max: int,
                   exclude: str = "instance",
                   pool_size: Optional[int] = None) -> list[list[int]]:
    """Per query: nearest tool-call counts (ties by row index, deterministic)."""
    groups = exclusion_groups(inst, exclude)
    p = pool_size or TOP_POOL
    arr = np.asarray(counts)
    n = len(arr)
    out = []
    for q in range(n):
        diffs = np.abs(arr - arr[q])
        diffs[q] = np.iinfo(np.int64).max
        pool = np.lexsort((np.arange(n), diffs))[:p]
        out.append(filter_topk(pool, q, groups, k_max))
    return out


def topk_random(n: int, inst: Sequence[str], k_max: int,
                seed: int = 0, exclude: str = "instance") -> list[list[int]]:
    """The chance row: a fresh uniformly random ranking per query."""
    groups = exclusion_groups(inst, exclude)
    rng = np.random.default_rng(seed)
    out = []
    for q in range(n):
        order = rng.permutation(n)
        out.append(filter_topk(order, q, groups, k_max))
    return out


# ---------------------------------------------------------------- metrics

def success_fraction(neigh: Sequence[Sequence[int]], target: Sequence[bool],
                     k: int) -> np.ndarray:
    return np.array([statistics.mean(float(target[c]) for c in nb[:k]) if nb else 0.0
                     for nb in neigh])


def majority_label(neigh: Sequence[Sequence[int]], labels: Sequence[str], k: int,
                   global_order: Sequence[str]) -> list[str]:
    """Top-k majority vote; ties break by global frequency, then name."""
    rank = {s: r for r, s in enumerate(global_order)}
    out = []
    for nb in neigh:
        votes = Counter(labels[c] for c in nb[:k])
        out.append(min(votes, key=lambda s: (-votes[s], rank.get(s, len(rank)), s))
                   if votes else global_order[0])
    return out


def same_repo_fraction(neigh: Sequence[Sequence[int]], repos: Sequence[str],
                       query_repos: Sequence[str], k: int) -> np.ndarray:
    """Per query: fraction of the top k from the query's repo."""
    out = []
    for q, nb in enumerate(neigh):
        top = nb[:k]
        out.append(sum(repos[c] == query_repos[q] for c in top) / len(top) if top else 0.0)
    return np.array(out)


def boot_ci(stat_fn: Callable[[np.ndarray], Optional[float]], n_queries: int,
            n_resamples: int = 1000, seed: int = 0) -> tuple[float, float]:
    """Percentile bootstrap over queries; stat_fn may return None to skip a
    degenerate resample (e.g. one-class AUC)."""
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n_resamples):
        idx = rng.integers(0, n_queries, n_queries)
        v = stat_fn(idx)
        if v is not None:
            vals.append(v)
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[min(int(0.975 * len(vals)), len(vals) - 1)]
