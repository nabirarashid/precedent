"""Full-text embedding baselines: chunk-and-pool helpers and corpus embedding.

The v0 MiniLM baseline saw only its first 256 wordpieces of each trajectory.
These helpers remove that objection: a text is split into consecutive
token-level chunks, each chunk is embedded, and the chunk embeddings are
mean-pooled into one L2-normalized vector for cosine retrieval.

Pure functions take the tokenize/detokenize/encode callables, so the chunking
and pooling math is testable without model downloads; embed_corpus_chunked
wires in a sentence-transformers model. Registers new baseline systems only;
no harness or library logic changes.
"""

from __future__ import annotations

from typing import Callable, Sequence

import numpy as np


def split_tokens(tokens: Sequence, chunk_tokens: int) -> list[list]:
    """Consecutive chunks of at most chunk_tokens; a short text is one chunk."""
    if chunk_tokens <= 0:
        raise ValueError("chunk_tokens must be positive")
    toks = list(tokens)
    if len(toks) <= chunk_tokens:
        return [toks]
    return [toks[i:i + chunk_tokens] for i in range(0, len(toks), chunk_tokens)]


def mean_pool(vectors: np.ndarray) -> np.ndarray:
    """Mean of the chunk vectors, L2-normalized (zero stays zero)."""
    v = np.asarray(vectors, dtype=float).mean(axis=0)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def embed_chunked(
    texts: Sequence[str],
    encode: Callable[[list[str]], np.ndarray],
    to_tokens: Callable[[str], list],
    from_tokens: Callable[[list], str],
    chunk_tokens: int,
) -> np.ndarray:
    """One L2-normalized vector per text: encode each text's chunks, mean-pool.

    `encode` embeds a list of chunk strings (unnormalized is fine: pooling
    normalizes). A text at most chunk_tokens long is embedded in one piece, so
    its pooled vector equals its plain (normalized) embedding."""
    chunks: list[str] = []
    spans: list[tuple[int, int]] = []
    for t in texts:
        parts = [from_tokens(c) for c in split_tokens(to_tokens(t), chunk_tokens)]
        spans.append((len(chunks), len(chunks) + len(parts)))
        chunks.extend(parts)
    mat = np.asarray(encode(chunks), dtype=float)
    return np.stack([mean_pool(mat[a:b]) for a, b in spans])


def embed_corpus_chunked(texts: Sequence[str], model, chunk_tokens: int,
                         batch_size: int = 64) -> np.ndarray:
    """Chunk-and-pool a corpus with a sentence-transformers model. Chunks are
    built from the model's own wordpiece ids (no special tokens) and decoded
    back to text, so each chunk fits the model's window by construction."""
    tok = model.tokenizer
    return embed_chunked(
        texts,
        encode=lambda parts: model.encode(parts, batch_size=batch_size,
                                          normalize_embeddings=False,
                                          show_progress_bar=False),
        to_tokens=lambda t: tok(t, add_special_tokens=False)["input_ids"],
        from_tokens=tok.decode,
        chunk_tokens=chunk_tokens,
    )


def fixed_subsample(n: int, size: int, seed: int = 0) -> list[int]:
    """The fixed-seed subsample used by every system in a subsample table,
    sorted so all systems see identical query ids in identical order."""
    import random
    return sorted(random.Random(seed).sample(range(n), min(size, n)))
