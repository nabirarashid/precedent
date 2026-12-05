"""Tests for the chunk-and-pool embedding helpers.

Run: python -m pytest tests/ -q
"""

import numpy as np
import pytest

from precedent.embedders import (
    embed_chunked,
    fixed_subsample,
    mean_pool,
    split_tokens,
)

# A fake "model": tokens are words; each word embeds to a fixed vector; a
# chunk's embedding is the sum of its word vectors (deterministic, additive).
VOCAB = {"aa": np.array([1.0, 0.0]), "bb": np.array([0.0, 1.0]),
         "cc": np.array([2.0, 2.0])}


def encode(parts: list[str]) -> np.ndarray:
    return np.stack([sum((VOCAB[w] for w in p.split()), np.zeros(2)) for p in parts])


def embed(texts, chunk_tokens):
    return embed_chunked(texts, encode, str.split, " ".join, chunk_tokens)


def test_split_tokens():
    assert split_tokens([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]
    assert split_tokens([1, 2], 5) == [[1, 2]]
    assert split_tokens([], 4) == [[]]
    with pytest.raises(ValueError):
        split_tokens([1], 0)


def test_short_text_equals_plain_embedding():
    """A text within one chunk pools to exactly its plain normalized embedding."""
    plain = encode(["aa bb"])[0]
    plain = plain / np.linalg.norm(plain)
    np.testing.assert_allclose(embed(["aa bb"], chunk_tokens=10)[0], plain)


def test_two_chunks_average_correctly():
    """4 tokens at chunk size 2 -> two chunks, pooled as their mean."""
    v1 = encode(["aa bb"])[0]   # chunk 1: aa bb
    v2 = encode(["cc cc"])[0]   # chunk 2: cc cc
    expect = (v1 + v2) / 2
    expect = expect / np.linalg.norm(expect)
    np.testing.assert_allclose(embed(["aa bb cc cc"], chunk_tokens=2)[0], expect)


def test_mean_pool_zero_safe():
    assert mean_pool(np.zeros((3, 4))).tolist() == [0.0] * 4
    np.testing.assert_allclose(np.linalg.norm(mean_pool(np.array([[3.0, 4.0]]))), 1.0)


def test_batched_texts_keep_their_own_chunks():
    one = embed(["aa bb cc cc"], chunk_tokens=2)[0]
    both = embed(["aa", "aa bb cc cc"], chunk_tokens=2)
    np.testing.assert_allclose(both[1], one)  # neighbors in the batch don't leak


def test_fixed_subsample_identical_across_systems():
    """Every system in a subsample table gets the same query ids, same order."""
    a = fixed_subsample(10_000, 2_000, seed=0)
    b = fixed_subsample(10_000, 2_000, seed=0)
    assert a == b and a == sorted(a) and len(set(a)) == 2_000
    assert fixed_subsample(5, 10)[-1] == 4  # capped at n
    assert fixed_subsample(10_000, 2_000, seed=1) != a
