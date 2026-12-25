"""Tests for the track-2 (SWE) harness machinery.

Run: python -m pytest tests/ -q
"""

import numpy as np
import pytest
from sklearn.metrics import roc_auc_score

from precedent.benchmark_swe import (
    VectorBM25,
    boot_ci,
    filter_topk,
    repo_of,
    same_repo_fraction,
    topk_by_length,
    topk_from_sims,
    topk_random,
)


def test_repo_of():
    assert repo_of("AnalogJ__lexicon-336") == "AnalogJ__lexicon"
    assert repo_of("iterative__dvc-1234") == "iterative__dvc"


def test_same_instance_exclusion_holds():
    inst = ["i1", "i1", "i1", "i2", "i3"]
    # similarity row where the query's own instance-mates score highest
    sims = np.array([1.0, 0.99, 0.98, 0.5, 0.4])
    top = topk_from_sims(sims, query=0, inst=inst, k_max=3)
    assert top == [3, 4]  # rows 1 and 2 (same instance) are excluded
    assert all(inst[c] != "i1" for c in top)

    nb = topk_by_length([5, 5, 5, 6, 9], inst, k_max=3)
    assert all(inst[c] != inst[q] for q, cand in enumerate(nb) for c in cand)

    nb = topk_random(5, inst, k_max=4, seed=0)
    assert all(inst[c] != inst[q] for q, cand in enumerate(nb) for c in cand)
    assert all(q not in cand for q, cand in enumerate(nb))


def test_filter_topk_caps_at_k():
    assert filter_topk([4, 3, 2, 1], query=0, inst=list("abcde"), k_max=2) == [4, 3]


def test_random_rows_auc_ci_contains_half():
    """The chance row: random rankings' success-fraction AUC straddles 0.5."""
    rng = np.random.default_rng(0)
    n = 400
    inst = [f"i{j}" for j in range(n)]  # all distinct: nothing excluded
    target = list(rng.random(n) < 0.2)
    nb = topk_random(n, inst, k_max=10, seed=0)
    from precedent.benchmark_swe import success_fraction
    scores = success_fraction(nb, target, 10)
    y = np.array(target)

    def stat(idx):
        yy = y[idx]
        return None if yy.min() == yy.max() else roc_auc_score(yy, scores[idx])

    lo, hi = boot_ci(stat, n)
    assert lo < 0.5 < hi


def test_same_repo_pull_on_tiny_synthetic_store():
    repos = ["r1", "r1", "r2", "r2", "r3"]
    neigh = [[1, 2, 3], [2, 3, 4], [0, 3, 4]]
    query_repos = ["r1", "r1", "r2"]
    pull = same_repo_fraction(neigh, repos, query_repos, k=3)
    assert pull.tolist() == pytest.approx([1 / 3, 0.0, 1 / 3])
    assert ((0.0 <= pull) & (pull <= 1.0)).all()
    assert same_repo_fraction([[0, 1]], repos, ["r1"], k=2)[0] == pytest.approx(1.0)


def test_vector_bm25_matches_rank_bm25_exactly():
    from rank_bm25 import BM25Okapi
    docs = [
        "the quick brown fox jumps".split(),
        "the lazy dog sleeps in the sun".split(),
        "quick quick slow".split(),
        "a fox and a dog and a fox".split(),
        "wholly unrelated terms appear here".split(),
        "the the the fox".split(),
    ]
    ref = BM25Okapi(docs)
    fast = VectorBM25(docs)
    for q in (docs[0], docs[3], "fox dog fox".split(), ["unseen_token"], []):
        np.testing.assert_allclose(fast.scores(q), ref.get_scores(q), atol=1e-9)
    # the batched query matrix gives the same scores as one-at-a-time
    sims = (fast.query_matrix([0, 3]) @ fast.w.T).toarray()
    np.testing.assert_allclose(sims[0], ref.get_scores(docs[0]), atol=1e-9)
    np.testing.assert_allclose(sims[1], ref.get_scores(docs[3]), atol=1e-9)


def test_repo_exclusion_holds():
    """With exclude="repo", no returned candidate shares the query's repo."""
    from precedent.benchmark_swe import exclusion_groups

    inst = ["own__r1-1", "own__r1-2", "own__r1-2", "own__r2-9", "own__r3-4"]
    groups = exclusion_groups(inst, "repo")
    assert groups == ["own__r1", "own__r1", "own__r1", "own__r2", "own__r3"]
    assert exclusion_groups(inst) == list(inst)  # default: instance mode
    with pytest.raises(ValueError):
        exclusion_groups(inst, "nope")

    # instance mode would keep row 1 (different instance, same repo); repo
    # mode must drop it even though it scores highest
    sims = np.array([1.0, 0.99, 0.98, 0.5, 0.4])
    top = topk_from_sims(sims, query=0, inst=groups, k_max=3)
    assert top == [3, 4]
    assert all(repo_of(inst[c]) != repo_of(inst[0]) for c in top)

    nb = topk_by_length([5, 5, 5, 6, 9], inst, k_max=3, exclude="repo")
    assert all(repo_of(inst[c]) != repo_of(inst[q])
               for q, cand in enumerate(nb) for c in cand)

    nb = topk_random(5, inst, k_max=4, seed=0, exclude="repo")
    assert all(repo_of(inst[c]) != repo_of(inst[q])
               for q, cand in enumerate(nb) for c in cand)
    assert all(q not in cand for q, cand in enumerate(nb))


def test_small_pool_recovers_with_pool_size():
    """A pool smaller than the exclusion group starves; pool_size fixes it."""
    inst = ["a"] * 6 + ["b", "c"]
    sims = np.linspace(1.0, 0.3, 8)
    import precedent.benchmark_swe as bswe
    old = bswe.TOP_POOL
    bswe.TOP_POOL = 4  # pool entirely swallowed by the query's own group
    try:
        assert topk_from_sims(sims, 0, inst, k_max=2) == []
        assert topk_from_sims(sims, 0, inst, k_max=2, pool_size=8) == [6, 7]
    finally:
        bswe.TOP_POOL = old
