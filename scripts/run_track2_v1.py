"""M2: track 2 v1 — full-text embedding baselines added (SWE, primary).

Full-set (10,000 runs): the v0 systems recomputed plus minilm_chunked
(256-token chunks, mean-pooled) and bge_chunked (BAAI/bge-base-en-v1.5,
512-token chunks, mean-pooled) over the capped trajectory text.

Subsample (fixed seed): nomic_long (nomic-ai/nomic-embed-text-v1.5,
8192-token window, one pass) is costly, so it runs on a fixed 2,000-run
subsample — and per the fairness rule, structural, bm25 and random are
RECOMPUTED on that same subsample (same query ids, same candidate set) in a
separate table. The nomic runtime is estimated on 50 texts first; if the
estimate exceeds 60 minutes the subsample shrinks and the size used is
stated. openai_small runs only if OPENAI_API_KEY is set.

Writes docs/results/track2-v1.md; the v0 file stays untouched.

Run from the repo root (inside the venv):
    python scripts/run_track2_v1.py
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
from precedent.embedders import embed_corpus_chunked, fixed_subsample
from precedent.sweagent import to_trace_record

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit_nebius_dataset import md_table  # noqa: E402

DATASET = "nebius/SWE-agent-trajectories"
N = 10_000
SUB = 2_000
KS = (5, 10)
K_EXIT = 10
K_PULL = 10
SEED = 0
TEXT_CAP = 20_000
NOMIC_BUDGET_S = 3600
WORD = re.compile(r"\w+")
OUT = Path(__file__).resolve().parent.parent / "docs" / "results" / "track2-v1.md"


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
    notes: list[str] = []
    timings: dict[str, float] = {}

    # ---- full-set systems (v0 recomputed + chunked embedders)
    store = make_store(sigs)
    x = motif_matrix(store)
    dev = verify_matrix(x, store, seed=SEED)
    nb: dict[str, list[list[int]]] = {}
    nb["structural"] = batched_topk(lambda a, b: (x[a:b] @ x.T).toarray(), N, inst,
                                    max(KS), label="structural")
    tokens = [WORD.findall(t.lower()) for t in texts]
    bm25 = VectorBM25(tokens)
    nb["bm25"] = batched_topk(
        lambda a, b: (bm25.query_matrix(range(a, b)) @ bm25.w.T).toarray(),
        N, inst, max(KS), batch=250, label="bm25")

    from sentence_transformers import SentenceTransformer
    mini = SentenceTransformer("all-MiniLM-L6-v2")

    t0 = time.time()
    emb_trunc = np.asarray(mini.encode(texts, normalize_embeddings=True,
                                       show_progress_bar=False, batch_size=64))
    timings["minilm (truncated, v0)"] = time.time() - t0
    nb["minilm (truncated, v0)"] = batched_topk(lambda a, b: emb_trunc[a:b] @ emb_trunc.T,
                                                N, inst, max(KS), label="minilm")

    def add_dense_full(name, fn):
        t0 = time.time()
        try:
            emb = np.asarray(fn())
        except Exception as e:
            notes.append(f"{name} skipped ({type(e).__name__}: {e}).")
            print(f"NOTE: {notes[-1]}")
            return
        timings[name] = time.time() - t0
        print(f"  {name}: embedded {N:,} texts in {timings[name]:.0f}s", flush=True)
        nb[name] = batched_topk(lambda a, b: emb[a:b] @ emb.T, N, inst, max(KS), label=name)

    add_dense_full("minilm_chunked", lambda: embed_corpus_chunked(texts, mini, 256))

    def bge():
        m = SentenceTransformer("BAAI/bge-base-en-v1.5")
        return embed_corpus_chunked(texts, m, 512, batch_size=32)
    add_dense_full("bge_chunked", bge)

    nb["length-only"] = topk_by_length(counts, inst, max(KS))
    nb["random (chance)"] = topk_random(N, inst, max(KS), seed=SEED)

    if not os.environ.get("OPENAI_API_KEY"):
        notes.append("openai_small skipped (OPENAI_API_KEY not set; no API spend).")

    # ---- subsample: nomic_long + fairness recomputation
    sub = fixed_subsample(N, SUB, seed=SEED)
    sub_notes = []
    nomic_emb = None
    try:
        nomic = SentenceTransformer("nomic-ai/nomic-embed-text-v1.5", trust_remote_code=True)
        nomic.max_seq_length = 8192
        probe_n = 50
        t0 = time.time()
        nomic.encode([f"search_document: {texts[i]}" for i in sub[:probe_n]],
                     normalize_embeddings=True, show_progress_bar=False, batch_size=4)
        per_doc = (time.time() - t0) / probe_n
        est = per_doc * SUB
        size = SUB
        if est > NOMIC_BUDGET_S:
            size = max(200, int(NOMIC_BUDGET_S / per_doc))
            sub_notes.append(f"nomic_long estimate {est / 60:.0f} min for {SUB:,} runs exceeded "
                             f"the 60-minute budget; subsample shrunk to {size:,} runs.")
            sub = fixed_subsample(N, size, seed=SEED)
        print(f"  nomic_long: ~{per_doc:.2f}s/doc, running {len(sub):,} docs "
              f"(~{per_doc * len(sub) / 60:.0f} min)", flush=True)
        t0 = time.time()
        nomic_emb = np.asarray(nomic.encode(
            [f"search_document: {texts[i]}" for i in sub],
            normalize_embeddings=True, show_progress_bar=False, batch_size=4))
        timings["nomic_long"] = time.time() - t0
        over = sum(len(nomic.tokenizer(texts[i], add_special_tokens=False)["input_ids"]) > 8192
                   for i in sub)
        sub_notes.append(f"nomic_long: one 8192-token pass, symmetric `search_document:` "
                         f"prefix; {over:,} of {len(sub):,} subsample texts exceeded the "
                         "window and were truncated by the model.")
    except Exception as e:
        sub_notes.append(f"nomic_long skipped ({type(e).__name__}: {e}).")
        print(f"NOTE: {sub_notes[-1]}")

    # metrics helpers (shared by both tables)
    def cells(neigh, tgt, yv, exits, reps, n_q):
        row = []
        for k in KS:
            scores = success_fraction(neigh, tgt, k)
            auc = roc_auc_score(yv, scores)

            def stat(idx, s=scores):
                yy = yv[idx]
                return None if yy.min() == yy.max() else roc_auc_score(yy, s[idx])
            lo, hi = boot_ci(stat, n_q, seed=SEED)
            row.append(f"{auc:.3f} [{lo:.3f}, {hi:.3f}]")
        pred = majority_label(neigh, exits, K_EXIT, exit_order)
        hit = np.array([p == t for p, t in zip(pred, exits)], dtype=float)
        lo, hi = boot_ci(lambda idx: float(hit[idx].mean()), n_q, seed=SEED)
        row.append(f"{hit.mean():.3f} [{lo:.3f}, {hi:.3f}]")
        pull = same_repo_fraction(neigh, reps, reps, K_PULL)
        lo, hi = boot_ci(lambda idx: float(pull[idx].mean()), n_q, seed=SEED)
        row.append(f"{pull.mean():.3f} [{lo:.3f}, {hi:.3f}]")
        return row

    header = ["system", "AUC (k=5)", "AUC (k=10)",
              f"exit acc (k={K_EXIT})", f"repo pull (k={K_PULL})"]
    print("Full-set metrics ...")
    full_rows = [[n] + cells(v, target, y, exit_status, repos, N) for n, v in nb.items()]
    maj_acc = Counter(exit_status).most_common(1)[0][1] / N

    # subsample table: identical query ids for every system
    sub_rows = []
    if nomic_emb is not None:
        s_sigs = [sigs[i] for i in sub]
        s_inst = [inst[i] for i in sub]
        s_target = [target[i] for i in sub]
        s_exit = [exit_status[i] for i in sub]
        s_repos = [repos[i] for i in sub]
        sy = np.array(s_target)
        ns = len(sub)
        s_store = make_store(s_sigs)
        s_x = motif_matrix(s_store)
        s_nb = {"structural": batched_topk(lambda a, b: (s_x[a:b] @ s_x.T).toarray(),
                                           ns, s_inst, max(KS))}
        s_bm25 = VectorBM25([tokens[i] for i in sub])
        s_nb["bm25"] = batched_topk(
            lambda a, b: (s_bm25.query_matrix(range(a, b)) @ s_bm25.w.T).toarray(),
            ns, s_inst, max(KS), batch=250)
        s_nb["nomic_long"] = batched_topk(lambda a, b: nomic_emb[a:b] @ nomic_emb.T,
                                          ns, s_inst, max(KS))
        s_nb["random (chance)"] = topk_random(ns, s_inst, max(KS), seed=SEED)
        print("Subsample metrics ...")
        sub_rows = [[n] + cells(v, s_target, sy, s_exit, s_repos, ns)
                    for n, v in s_nb.items()]
        s_maj = Counter(s_exit).most_common(1)[0][1] / ns

    auc10 = {}
    for n, v in nb.items():
        auc10[n] = roc_auc_score(y, success_fraction(v, target, 10))
    winner = max(auc10, key=lambda n: auc10[n])

    L: list = [
        "# Track 2 (SWE, primary) — v1 results",
        "",
        f"*Generated by scripts/run_track2_v1.py. First {N:,} rows of `{DATASET}` "
        f"(streaming), {len(set(inst)):,} instances, {len(set(repos)):,} repos; candidates "
        f"exclude the query's instance_id; success base rate {y.mean():.1%}; seed {SEED}; "
        "bootstrap 1,000 resamples, percentile 95% CIs. Text systems read the trajectory text "
        f"capped at {TEXT_CAP:,} chars per run. Chunked systems: consecutive chunks of the "
        "model's own wordpieces, chunk embeddings mean-pooled then L2-normalized, cosine "
        "retrieval. minilm_chunked: all-MiniLM-L6-v2, 256-token chunks. bge_chunked: "
        "BAAI/bge-base-en-v1.5, 512-token chunks. The structural scorer is verified against "
        f"motif_similarity on 50 random pairs (max deviation {dev:.1e}). Wall-clock embedding "
        "time: " + "; ".join(f"{n} {t:.0f}s" for n, t in timings.items()) + ".*",
        "",
        *[f"*{n}*" for n in notes],
        "",
        "## Full set (N = 10,000 queries)",
        "",
        md_table(header, full_rows + [["majority class", "", "", f"{maj_acc:.3f}", ""]]),
        "",
        f"## Subsample (N = {len(sub):,} queries, fixed seed {SEED}; every system below on "
        "the SAME query ids and candidate set)",
        "",
        *[f"*{n}*" for n in sub_notes],
        "",
    ]
    if sub_rows:
        L += [md_table(header, sub_rows + [["majority class", "", "", f"{s_maj:.3f}", ""]]), ""]
    L += [f"On the headline metric (AUC at k=10, full set), `{winner}` ranked first.", ""]
    lines: list[str] = []
    for item in L:
        lines.extend(item if isinstance(item, list) else [item])
    OUT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)
