"""M2: visual example pairs under the held-out-repo split.

For each of the same 10,000 track-2 runs, S = structural top-1 neighbor and
E = embedding top-1 neighbor (openai_small from the data/cache npz if present,
else minilm_chunked from its cache; which one is stated in the output), both
under exclude="repo".

WIN:  S comes from a different repo (guaranteed by the split), shares the
      query's outcome AND exit_status, and E does not share the outcome.
LOSS: E shares the query's outcome and exit_status, and S does not share the
      outcome (the honest case).

The top 3 WINs are ranked by (structural similarity high, raw-text Jaccard
low); the LOSS shown is the one with the highest embedding similarity. The
selection is deterministic (seed 0; every tie breaks by query index). Writes
docs/notes/visual-pairs.md with the WIN/LOSS counts as the denominator.
Snippets are raw command lines only (first 80 chars): no model text, no file
contents (an edit's body is never read, only the command's first line).

Run from the repo root (inside the venv):
    python scripts/find_visual_pairs.py
"""

from __future__ import annotations

import os
import re
import sys
from itertools import islice
from pathlib import Path

import numpy as np
from datasets import load_dataset

from precedent.benchmark_swe import (
    exclusion_groups,
    make_store,
    motif_matrix,
    repo_of,
    verify_matrix,
)
from precedent.canonicalize import build_signature
from precedent.sweagent import FENCE, to_trace_record

DATASET = "nebius/SWE-agent-trajectories"
N = 10_000
SEED = 0
TEXT_CAP = 20_000
SNIP = 80
WORD = re.compile(r"\w+")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "notes" / "visual-pairs.md"
CACHE = ROOT / "data" / "cache"


def lcs(a: list[str], b: list[str]) -> list[str]:
    """Longest common subsequence of two token lists (classic DP)."""
    la, lb = len(a), len(b)
    dp = np.zeros((la + 1, lb + 1), dtype=np.int32)
    for i in range(la - 1, -1, -1):
        for j in range(lb - 1, -1, -1):
            dp[i, j] = (dp[i + 1, j + 1] + 1 if a[i] == b[j]
                        else max(dp[i + 1, j], dp[i, j + 1]))
    out, i, j = [], 0, 0
    while i < la and j < lb:
        if a[i] == b[j]:
            out.append(a[i])
            i += 1
            j += 1
        elif dp[i + 1, j] >= dp[i, j + 1]:
            i += 1
        else:
            j += 1
    return out


def jaccard(t1: str, t2: str) -> float:
    s1, s2 = set(WORD.findall(t1.lower())), set(WORD.findall(t2.lower()))
    return len(s1 & s2) / len(s1 | s2) if s1 | s2 else 0.0


def phase_snippets(cmds: list[str], other_cmds: list[str]) -> list[str]:
    """Up to 3 raw command lines from different phases (early, middle, late).
    Each phase anchor slides to the nearest command absent from the other run,
    so the snippets show the wording differs; falls back to the anchor when
    every command also appears verbatim in the other run."""
    if not cmds:
        return []
    other = set(other_cmds)
    picks = set()
    for p in (0.1, 0.5, 0.9):
        base = round(p * (len(cmds) - 1))
        order = sorted(range(len(cmds)), key=lambda i: (abs(i - base), i))
        picks.add(next((i for i in order if cmds[i].strip() and cmds[i] not in other),
                       base))
    return [f"step {i + 1}/{len(cmds)}: `{cmds[i][:SNIP]}`" for i in sorted(picks)]


def main() -> None:
    print(f"Streaming first {N:,} rows of {DATASET} ...")
    stream = load_dataset(DATASET, split="train", streaming=True)
    sigs, inst, target, exit_status, texts, cmds = [], [], [], [], [], []
    for i, row in enumerate(islice(stream, N)):
        rec = to_trace_record(row, i)
        sigs.append(build_signature(rec))
        inst.append(rec.task_id)
        target.append(bool(row["target"]))
        exit_status.append(str(row["exit_status"]))
        texts.append("\n".join(m.get("text") or "" for m in row["trajectory"])[:TEXT_CAP])
        lines = []
        for msg in row["trajectory"]:
            if msg.get("role") == "ai":
                blocks = FENCE.findall(msg.get("text") or "")
                if blocks:
                    lines.append(blocks[0].strip().splitlines()[0]
                                 if blocks[0].strip() else "")
        cmds.append(lines)
        if (i + 1) % 2000 == 0:
            print(f"  {i + 1:,} rows ...", flush=True)
    repos = [repo_of(x) for x in inst]
    groups = exclusion_groups(inst, "repo")

    # embedding system: openai cache first, else minilm_chunked cache
    if (CACHE / "openai_track2.npz").exists():
        emb_name, emb = "openai_small (text-embedding-3-small, v2 cache)", np.load(
            CACHE / "openai_track2.npz")["emb"]
    elif (CACHE / "minilm_chunked256_track2.npz").exists():
        emb_name, emb = "minilm_chunked (256-token chunks, cached)", np.load(
            CACHE / "minilm_chunked256_track2.npz")["emb"]
    else:
        sys.exit("No cached embeddings found (zero-spend rule); run the "
                 "held-out runner first to cache minilm_chunked.")
    print(f"E = top-1 by {emb_name}")

    store = make_store(sigs)
    x = motif_matrix(store)
    verify_matrix(x, store, seed=SEED)

    # Top-1 with FULLY deterministic tie-breaks: scores rounded to 9 decimals
    # (the sparse matrix's column order follows string-hash order, so raw float
    # dust differs between processes and would flip ties among equal scores),
    # then the lowest row index wins (np.argmax takes the first maximum).
    _, gcodes = np.unique(np.asarray(groups), return_inverse=True)
    s_top = np.full(N, -1)
    s_score = np.zeros(N)
    e_top = np.full(N, -1)
    e_score = np.zeros(N)
    for start in range(0, N, 500):
        end = min(start + 500, N)
        xs = np.round((x[start:end] @ x.T).toarray(), 9)
        es = np.round(emb[start:end] @ emb.T, 9)
        for r in range(end - start):
            q = start + r
            allowed = gcodes != gcodes[q]  # excludes q itself too
            srow = np.where(allowed, xs[r], -np.inf)
            erow = np.where(allowed, es[r], -np.inf)
            s_top[q], s_score[q] = int(np.argmax(srow)), srow.max()
            e_top[q], e_score[q] = int(np.argmax(erow)), erow.max()
        if end % 2000 == 0:
            print(f"  top-1: {end:,}/{N:,}", flush=True)

    wins, losses = [], []
    for q in range(N):
        s, e = int(s_top[q]), int(e_top[q])
        if s < 0 or e < 0:
            continue
        s_out, e_out = target[s] == target[q], target[e] == target[q]
        s_exit, e_exit = exit_status[s] == exit_status[q], exit_status[e] == exit_status[q]
        if s_out and s_exit and not e_out:
            wins.append(q)
        if e_out and e_exit and not s_out:
            losses.append(q)
    print(f"WIN queries: {len(wins):,} / {N:,}; LOSS queries: {len(losses):,} / {N:,}")

    jac = {q: jaccard(texts[q], texts[int(s_top[q])]) for q in wins + losses}
    picks, seen = [], set()
    for q in sorted(wins, key=lambda q: (-s_score[q], jac[q], q)):
        pair = frozenset((inst[q], inst[int(s_top[q])]))
        if pair not in seen:  # one block per unordered INSTANCE pair: mirrors
            seen.add(pair)    # and re-runs of the same instances collapse
            picks.append(q)
        if len(picks) == 3:
            break
    loss_pick = sorted(losses, key=lambda q: (-e_score[q], q))[:1]

    def pair_block(kind: str, q: int) -> list[str]:
        s = int(s_top[q])
        e = int(e_top[q])
        a, b = sigs[q].canonical_steps, sigs[s].canonical_steps
        common = lcs(a, b)
        other = (f"(embedding top-1 for the same query: `{inst[e]}` "
                 f"[{repos[e]}], outcome {'success' if target[e] else 'failure'}, "
                 f"exit `{exit_status[e]}`, cosine {e_score[q]:.3f})")
        return [
            f"### {kind}: query `{inst[q]}` ({repos[q]}) -> structural top-1 "
            f"`{inst[s]}` ({repos[s]})",
            "",
            f"- query: outcome {'success' if target[q] else 'failure'}, "
            f"exit `{exit_status[q]}`; neighbor: outcome "
            f"{'success' if target[s] else 'failure'}, exit `{exit_status[s]}`",
            f"- structural score {s_score[q]:.3f}; raw-text Jaccard {jac[q]:.3f}",
            f"- {other}",
            "",
            f"query signature ({len(a)} tokens):",
            "",
            f"    {' '.join(a)}",
            "",
            f"neighbor signature ({len(b)} tokens):",
            "",
            f"    {' '.join(b)}",
            "",
            f"shared skeleton (LCS, {len(common)} tokens = "
            f"{len(common) / max(len(a), 1):.0%} of query, "
            f"{len(common) / max(len(b), 1):.0%} of neighbor):",
            "",
            f"    {' '.join(common)}",
            "",
            "query commands (raw, first 80 chars, three phases):",
            "",
            *[f"    {sn}" for sn in phase_snippets(cmds[q], cmds[s])],
            "",
            "neighbor commands (raw, first 80 chars, three phases):",
            "",
            *[f"    {sn}" for sn in phase_snippets(cmds[s], cmds[q])],
            "",
        ]

    L: list[str] = [
        "# Visual pairs: structural neighbor vs embedding neighbor (held-out repo)",
        "",
        f"*Generated by scripts/find_visual_pairs.py over the first {N:,} rows of "
        f"`{DATASET}`, exclude=\"repo\" for both systems, seed {SEED}, deterministic "
        "selection (similarities rounded to 9 decimals, every tie broken by lowest "
        f"row index). S = structural top-1; E = {emb_name} top-1. WIN: S shares the "
        "query's outcome and exit_status from a different repo while E misses the "
        "outcome. LOSS: E shares outcome and exit_status while S misses the outcome. "
        f"**{len(wins):,} of {N:,} queries qualified as WIN; {len(losses):,} of "
        f"{N:,} as LOSS** — the honest denominator. Top 3 WINs ranked by (structural "
        "similarity high, raw-text Jaccard low), mirror duplicates of the same "
        "unordered pair collapsed; the LOSS shown has the highest embedding "
        "similarity. Snippets are raw command lines only (first 80 chars), each phase "
        "anchor slid to the nearest command absent from the other run; no model text, "
        "no file contents.*",
        "",
    ]
    for q in picks:
        L += pair_block("WIN", q)
    for q in loss_pick:
        L += pair_block("LOSS (honest case)", q)
    OUT.write_text("\n".join(L) + "\n")
    print("\n".join(L[:40]))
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
