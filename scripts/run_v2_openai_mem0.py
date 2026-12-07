"""M2: v2 results — production embedder (both tracks) + Mem0 incumbent.

Stage A: text-embedding-3-small on all 336 track-1 runs and all 10,000
track-2 runs (input capped at 8,191 cl100k tokens per text, the model limit).
Stage B: Mem0 as shipped (OpenAI defaults) on all of track 1 and a fixed
1,000-run track-2 subsample; the fairness rule recomputes structural, bm25,
random and openai_small on that same subsample.

Budget rules: every paid stage prints a token/dollar estimate FIRST and
aborts above $15; paid calls retry at most 3 times with backoff, then the
item is skipped and counted. The API key is read from the environment and
never written anywhere.

Writes docs/results/track1-v2.md and track2-v2.md by copying the v1 tables
and adding rows; v0/v1 files stay untouched.

Run from the repo root (inside the venv, OPENAI_API_KEY set):
    python scripts/run_v2_openai_mem0.py
"""

from __future__ import annotations

import json
import os
import re
import statistics
import sys
import time
from collections import Counter
from itertools import islice
from pathlib import Path

import numpy as np
import tiktoken
from datasets import load_dataset
from sklearn.metrics import roc_auc_score

from precedent.alfworld import load_corpus
from precedent.benchmark import (
    build_track1_items,
    mean_word_overlap,
    pull_rate,
    recall_at_k,
    reciprocal_rank,
    trajectory_text,
)
from precedent.benchmark_swe import (
    VectorBM25,
    boot_ci,
    majority_label,
    make_store,
    motif_matrix,
    repo_of,
    same_repo_fraction,
    success_fraction,
    topk_from_sims,
    topk_random,
    verify_matrix,
)
from precedent.canonicalize import build_signature
from precedent.embedders import fixed_subsample
from precedent.similarity import SignatureStore
from precedent.sweagent import to_trace_record

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit_nebius_dataset import md_table  # noqa: E402
from run_track1 import CORPUS, ITEMS_OUT, K_VALUES, LABELS, N_BUCKETS, cell  # noqa: E402

SEED = 0
DATASET = "nebius/SWE-agent-trajectories"
N2 = 10_000
SUB = 1_000
KS = (5, 10)
K_EXIT = 10
K_PULL = 10
TEXT_CAP = 20_000
EMB_MODEL = "text-embedding-3-small"
EMB_TOK_CAP = 8_191
EMB_PRICE_IN = 0.020 / 1e6          # $/token
LLM_PRICES = {"gpt-5-mini": (0.25 / 1e6, 2.00 / 1e6)}
LLM_PRICE_FALLBACK = (2.50 / 1e6, 10.00 / 1e6)
STAGE_CAP_USD = 15.0
RESULTS = Path(__file__).resolve().parent.parent / "docs" / "results"
import tempfile  # noqa: E402

# Set PRECEDENT_MEM0_SCRATCH to resume a crashed run: runs already in the store
# are skipped (never re-billed). Unset, every run gets a fresh store.
SCRATCH = Path(os.environ.get("PRECEDENT_MEM0_SCRATCH")
               or tempfile.mkdtemp(prefix="precedent_mem0_"))
# mem0's telemetry opens a SECOND qdrant store at a fixed path (~/.mem0/
# migrations_qdrant); local qdrant allows one client per path, so the second
# Memory instance in a process crashes on its file lock. Telemetry off avoids it.
os.environ.setdefault("MEM0_TELEMETRY", "False")

MEM0_LLM_TOK = [0, 0]      # measured (prompt, completion) tokens across all mem0 calls
MEM0_EMB_TOK = [0]         # measured embedding tokens across all mem0 calls
MEM0_REUSED: dict[str, int] = {}  # tag -> runs already in the store at startup

ENC = tiktoken.get_encoding("cl100k_base")
spend: dict[str, float] = {}


def truncate_tokens(text: str, cap: int = EMB_TOK_CAP) -> tuple[str, int]:
    ids = ENC.encode(text, disallowed_special=())
    if len(ids) <= cap:
        return text, len(ids)
    return ENC.decode(ids[:cap]), cap


def with_retries(fn, what: str, skipped: list):
    for attempt in range(3):
        try:
            return fn()
        except Exception as e:
            if attempt == 2:
                skipped.append(f"{what}: {type(e).__name__}")
                print(f"  SKIPPED {what} after 3 attempts ({type(e).__name__}: {e})",
                      flush=True)
                return None
            time.sleep(2 ** attempt * 2)


def embed_openai(texts: list[str], label: str) -> tuple[np.ndarray, int, list]:
    """Embed capped texts; returns (normalized matrix, tokens billed, skips).
    A skipped item gets a zero vector (ranks last everywhere). Results are
    cached under data/cache/ (gitignored) so a restart never re-bills."""
    cache = Path(__file__).resolve().parent.parent / "data" / "cache" / f"openai_{label}.npz"
    if cache.exists():
        z = np.load(cache)
        print(f"  {label}: loaded {z['emb'].shape[0]} cached embeddings (0 tokens billed)")
        return z["emb"], 0, []
    from openai import OpenAI
    client = OpenAI()
    capped, ntok = zip(*(truncate_tokens(t) for t in texts))
    out: list[np.ndarray | None] = [None] * len(texts)
    skipped: list = []
    billed = 0
    batch_idx, batch_tok = [], 0
    batches = []
    for i, nt in enumerate(ntok):
        if batch_idx and (batch_tok + nt > 100_000 or len(batch_idx) >= 512):
            batches.append(batch_idx)
            batch_idx, batch_tok = [], 0
        batch_idx.append(i)
        batch_tok += nt
    if batch_idx:
        batches.append(batch_idx)
    for bn, idxs in enumerate(batches):
        def call(idxs=idxs):
            return client.embeddings.create(model=EMB_MODEL,
                                            input=[capped[i] for i in idxs])
        resp = with_retries(call, f"{label} embed batch {bn}", skipped)
        if resp is None:
            continue
        billed += resp.usage.total_tokens
        for i, d in zip(idxs, resp.data):
            out[i] = np.asarray(d.embedding)
        if (bn + 1) % 10 == 0:
            print(f"  {label}: batch {bn + 1}/{len(batches)}", flush=True)
    dim = next((len(v) for v in out if v is not None), 1536)
    mat = np.stack([v if v is not None else np.zeros(dim) for v in out])
    norms = np.linalg.norm(mat, axis=1)
    norms[norms == 0] = 1.0
    mat = mat / norms[:, None]
    cache.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache, emb=mat)
    return mat, billed, skipped


def insert_rows(md: str, section: str, anchor_prefix: str, rows: list[str]) -> str:
    """Insert table rows before the first line starting with anchor_prefix
    after the section header."""
    lines = md.split("\n")
    start = next(i for i, l in enumerate(lines) if l.startswith(section))
    at = next(i for i in range(start, len(lines)) if lines[i].startswith(anchor_prefix))
    return "\n".join(lines[:at] + rows + lines[at:])


def main() -> None:
    if not os.environ.get("OPENAI_API_KEY"):
        sys.exit("STOP: OPENAI_API_KEY is not set; running nothing.")
    all_skips: list = []

    # ---------------- load track 1
    records1 = load_corpus(CORPUS, LABELS)
    trajs1 = json.loads(Path(CORPUS).read_text())["trajectories"]
    texts1 = {str(t["task_instance_id"]): trajectory_text(t) for t in trajs1}
    ids1 = [r.run_id for r in records1]
    store1 = SignatureStore(records1)
    items1 = build_track1_items(CORPUS, LABELS, ITEMS_OUT)
    queries1 = [i for i in items1 if i.eligible]

    # ---------------- load track 2 (stream)
    print(f"Streaming first {N2:,} rows of {DATASET} ...")
    stream = load_dataset(DATASET, split="train", streaming=True)
    sigs2, inst2, target2, exit2, texts2 = [], [], [], [], []
    for i, row in enumerate(islice(stream, N2)):
        rec = to_trace_record(row, i)
        sigs2.append(build_signature(rec))
        inst2.append(rec.task_id)
        target2.append(bool(row["target"]))
        exit2.append(str(row["exit_status"]))
        texts2.append("\n".join(m.get("text") or "" for m in row["trajectory"])[:TEXT_CAP])
        if (i + 1) % 2000 == 0:
            print(f"  {i + 1:,} rows ...", flush=True)
    repos2 = [repo_of(x) for x in inst2]
    y2 = np.array(target2)
    exit_order = [s for s, _ in Counter(exit2).most_common()]

    # ================ STAGE A: estimate, then embed
    t1_list = [texts1[i] for i in ids1]
    tok1 = sum(truncate_tokens(t)[1] for t in t1_list)
    tok2 = sum(truncate_tokens(t)[1] for t in texts2)
    est_a = (tok1 + tok2) * EMB_PRICE_IN
    print(f"STAGE A estimate: {tok1 + tok2:,} tokens ({tok1:,} t1 + {tok2:,} t2) "
          f"x ${EMB_PRICE_IN * 1e6:.3f}/1M = ${est_a:.2f}")
    if est_a > STAGE_CAP_USD:
        sys.exit(f"STAGE A aborted: estimate ${est_a:.2f} exceeds ${STAGE_CAP_USD}.")
    emb1, billed1, sk = embed_openai(t1_list, "track1")
    all_skips += sk
    emb2, billed2, sk = embed_openai(texts2, "track2")
    all_skips += sk
    spend["stage A embeddings (measured usage)"] = (billed1 + billed2) * EMB_PRICE_IN
    print(f"STAGE A billed tokens: {billed1 + billed2:,} "
          f"(${spend['stage A embeddings (measured usage)']:.2f})")

    # ---------------- track-1 metric machinery (shared by new systems)
    overlap = {q.query_id: mean_word_overlap(texts1[q.query_id],
                                             [texts1[g] for g in q.gold]) for q in queries1}
    ordered = sorted(queries1, key=lambda q: (overlap[q.query_id], q.query_id))
    buckets = [ordered[round(b * len(ordered) / N_BUCKETS):
                       round((b + 1) * len(ordered) / N_BUCKETS)] for b in range(N_BUCKETS)]

    def t1_rows(name: str, rank_fn) -> dict[str, str]:
        rk = {q.query_id: rank_fn(q.query_id) for q in queries1}
        rec_cells = [cell([recall_at_k(rk[q.query_id], q.gold, k) for q in queries1])
                     for k in K_VALUES]
        mrr_all = [reciprocal_rank(rk[q.query_id], q.gold) for q in queries1]
        pull_all = [pull_rate(rk[q.query_id], q.doppelgangers, k=10) for q in queries1]
        bucket_cells = [cell([reciprocal_rank(rk[q.query_id], q.gold) for q in b])
                        for b in buckets]
        low_mrr = statistics.mean(reciprocal_rank(rk[q.query_id], q.gold)
                                  for q in buckets[0])
        return {
            "recall": f"| {name} | " + " | ".join(rec_cells) + " |",
            "mrr": f"| {name} | {cell(mrr_all)} |",
            "pull": f"| {name} | {cell(pull_all)} |",
            "split": f"| {name} | " + " | ".join(bucket_cells) + " |",
            "_low": low_mrr,
        }

    def dense_ranker(ids: list[str], emb: np.ndarray):
        by = {i: e for i, e in zip(ids, emb)}

        def rank(qid: str) -> list[str]:
            q = by[qid]
            scored = sorted(((float(q @ by[c]), c) for c in ids if c != qid),
                            key=lambda s: (-s[0], s[1]))
            return [c for _, c in scored]
        return rank

    print("track-1 openai_small metrics ...")
    t1_openai = t1_rows("openai_small", dense_ranker(ids1, emb1))

    # ---------------- track-2 full-set openai_small row
    def cells2(neigh, tgt, yv, exits, reps, n_q):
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

    def topk_all(sim_rows, inst, k_max, n, batch=500):
        out = []
        for start in range(0, n, batch):
            sims = sim_rows(start, min(start + batch, n))
            for r in range(sims.shape[0]):
                out.append(topk_from_sims(sims[r], start + r, inst, k_max))
        return out

    print("track-2 openai_small kNN + metrics ...")
    nb2_openai = topk_all(lambda a, b: emb2[a:b] @ emb2.T, inst2, max(KS), N2)
    t2_openai_row = "| openai_small | " + " | ".join(
        cells2(nb2_openai, target2, y2, exit2, repos2, N2)) + " |"
    auc10_openai_full = roc_auc_score(y2, success_fraction(nb2_openai, target2, 10))

    # ================ STAGE B: Mem0, estimate first
    import mem0 as mem0_pkg
    from mem0 import Memory
    sub = fixed_subsample(N2, SUB, seed=SEED)
    add_texts_t1 = t1_list
    add_texts_t2 = [texts2[i] for i in sub]
    add_tok = (sum(truncate_tokens(t, 100_000)[1] for t in add_texts_t1)
               + sum(truncate_tokens(t, 100_000)[1] for t in add_texts_t2))
    n_adds = len(add_texts_t1) + len(add_texts_t2)
    in_price, out_price = LLM_PRICES.get("gpt-5-mini", LLM_PRICE_FALLBACK)
    # conservative: extraction + update pass (x2 input), 500 prompt + 400 output per add
    est_llm = (add_tok + n_adds * 500) * 2 * in_price + n_adds * 400 * out_price
    search_tok = tok1 + sum(truncate_tokens(texts2[i])[1] for i in sub)
    est_b = est_llm + (add_tok + search_tok) * EMB_PRICE_IN
    print(f"STAGE B estimate: {n_adds:,} adds, {add_tok:,} add tokens; LLM gpt-5-mini "
          f"~${est_llm:.2f} + embeddings ~${(add_tok + search_tok) * EMB_PRICE_IN:.2f} "
          f"= ${est_b:.2f}")
    if est_b > STAGE_CAP_USD:
        sys.exit(f"STAGE B aborted: estimate ${est_b:.2f} exceeds ${STAGE_CAP_USD}.")

    mem0_cfg_note = (f"Mem0 {getattr(mem0_pkg, '__version__', '?')} as shipped: LLM openai "
                     "`gpt-5-mini`, embedder openai `text-embedding-3-small` (1536 dims), "
                     "vector store qdrant (local path, one store per track). Set explicitly, "
                     "all else default: the qdrant path; llm `is_reasoning_model: true` "
                     "(mem0's GPT-5 parameter filter misses its own default model, so as "
                     "shipped it sends temperature/top_p that gpt-5-mini rejects with 400s); "
                     "run ids in metadata key `trace_id` (mem0 reserves `run_id` as an "
                     "identity field and silently drops it from metadata); search via "
                     "`filters={'user_id': ...}, top_k=50` (the 2.2.1 search API; the "
                     "result cap is `top_k`, and an unknown kwarg like `limit` is "
                     "silently ignored). Optional extras from `pip install mem0ai` are "
                     "absent as shipped (no spaCy, no fastembed), so mem0 logs at init "
                     "that hybrid BM25 keyword scoring is disabled and search is "
                     "semantic-similarity only. Telemetry off (MEM0_TELEMETRY=False; "
                     "its telemetry qdrant store at a fixed path crashes the second "
                     "Memory instance in a process on a file lock).")

    def mem0_track(tag: str, ids: list[str], texts: list[str], limit=50):
        """Add every run not already in the store (so a crashed run resumes
        without re-billing), then return (search_fn, memories-per-run Counter
        from the final store state, skips)."""
        m = Memory.from_config({
            "llm": {"provider": "openai", "config": {"model": "gpt-5-mini",
                                                     "is_reasoning_model": True}},
            "vector_store": {"provider": "qdrant", "config": {
                "collection_name": f"mem0_{tag}", "embedding_model_dims": 1536,
                "path": str(SCRATCH / tag)}}})

        # mem0 does not expose OpenAI usage: meter its clients directly
        inner_llm = m.llm.client.chat.completions.create

        def metered_llm(*a, **k):
            r = inner_llm(*a, **k)
            u = getattr(r, "usage", None)
            if u is not None:
                MEM0_LLM_TOK[0] += u.prompt_tokens
                MEM0_LLM_TOK[1] += u.completion_tokens
            return r
        m.llm.client.chat.completions.create = metered_llm
        inner_emb = m.embedding_model.client.embeddings.create

        def metered_emb(*a, **k):
            r = inner_emb(*a, **k)
            u = getattr(r, "usage", None)
            if u is not None:
                MEM0_EMB_TOK[0] += u.total_tokens
            return r
        m.embedding_model.client.embeddings.create = metered_emb

        def store_counts() -> Counter:
            per: Counter = Counter()
            off = None
            while True:
                pts, off = m.vector_store.client.scroll(
                    m.vector_store.collection_name, limit=1_000,
                    with_payload=True, with_vectors=False, offset=off)
                for p in pts:
                    rid = (p.payload or {}).get("trace_id")
                    if rid is not None:
                        per[rid] += 1
                if off is None:
                    return per

        done = set(store_counts())
        MEM0_REUSED[tag] = sum(rid in done for rid in ids)
        todo = [(rid, text) for rid, text in zip(ids, texts) if rid not in done]
        if done:
            print(f"  mem0 {tag}: {MEM0_REUSED[tag]} runs already in the store; "
                  f"{len(todo)} adds to go", flush=True)
        skips: list = []
        t0 = time.time()
        for j, (rid, text) in enumerate(todo):
            def call(rid=rid, text=text):
                return m.add(text, user_id="store", metadata={"trace_id": rid})
            res = with_retries(call, f"mem0 {tag} add {rid}", skips)
            if j == 0 and res is None:  # probe: a systematic failure aborts the stage
                sys.exit(f"STAGE B aborted: the first mem0 add failed ({skips[-1]}); "
                         "not grinding through the rest.")
            if (j + 1) % 50 == 0:
                rate = (time.time() - t0) / (j + 1)
                print(f"  mem0 {tag}: {j + 1}/{len(todo)} adds "
                      f"(~{rate:.1f}s/add, ~{rate * (len(todo) - j - 1) / 60:.0f} min left)",
                      flush=True)
        per_run = store_counts()
        for rid in ids:
            per_run.setdefault(rid, 0)

        def search(query_text: str):
            def call():
                return m.search(query_text, filters={"user_id": "store"}, top_k=limit)
            res = with_retries(call, f"mem0 {tag} search", skips)
            hits = (res or {}).get("results", res if isinstance(res, list) else [])
            best: dict[str, float] = {}
            for h in hits:
                rid = (h.get("metadata") or {}).get("trace_id")
                if rid is not None:
                    s = float(h.get("score") or 0.0)
                    best[rid] = max(best.get(rid, -1e9), s)
            return best
        return search, per_run, skips

    import random as _random

    def mem0_ranker(search, ids: list[str]):
        rng = _random.Random(SEED)

        def rank(qid: str, qtext: str) -> list[str]:
            best = search(qtext)
            hit = sorted((c for c in ids if c != qid and c in best),
                         key=lambda c: (-best[c], c))
            rest = [c for c in ids if c != qid and c not in best]
            rng.shuffle(rest)  # ties among no-memory runs: seeded random
            return hit + rest
        return rank

    print(f"STAGE B: mem0 track 1 ({len(ids1)} adds) ...")
    search1, dist1, sk = mem0_track("t1", ids1, add_texts_t1)
    all_skips += sk
    rank1 = mem0_ranker(search1, ids1)
    t1_mem0 = t1_rows("mem0 (as shipped)",
                      lambda qid: rank1(qid, texts1[qid]))

    print(f"STAGE B: mem0 track 2 subsample ({len(sub)} adds) ...")
    sub_ids = [f"row{i}" for i in sub]
    search2, dist2, sk = mem0_track("t2", sub_ids, add_texts_t2)
    all_skips += sk

    # subsample fairness table
    s_sigs = [sigs2[i] for i in sub]
    s_inst = [inst2[i] for i in sub]
    s_target = [target2[i] for i in sub]
    s_exit = [exit2[i] for i in sub]
    s_repos = [repos2[i] for i in sub]
    sy = np.array(s_target)
    ns = len(sub)
    s_store = make_store(s_sigs)
    s_x = motif_matrix(s_store)
    dev = verify_matrix(s_x, s_store, seed=SEED)
    s_nb = {"structural": topk_all(lambda a, b: (s_x[a:b] @ s_x.T).toarray(),
                                   s_inst, max(KS), ns)}
    WORDRE = re.compile(r"\w+")
    s_bm25 = VectorBM25([WORDRE.findall(texts2[i].lower()) for i in sub])
    s_nb["bm25"] = topk_all(
        lambda a, b: (s_bm25.query_matrix(range(a, b)) @ s_bm25.w.T).toarray(),
        s_inst, max(KS), ns, batch=250)
    s_emb = emb2[sub]
    s_nb["openai_small"] = topk_all(lambda a, b: s_emb[a:b] @ s_emb.T,
                                    s_inst, max(KS), ns)
    # mem0 subsample ranking -> neighbor indices
    rank2 = mem0_ranker(search2, sub_ids)
    pos = {rid: j for j, rid in enumerate(sub_ids)}
    nb_mem0 = []
    for j, rid in enumerate(sub_ids):
        order = [pos[c] for c in rank2(rid, texts2[sub[j]])]
        nb_mem0.append([c for c in order if s_inst[c] != s_inst[j]][:max(KS)])
        if (j + 1) % 100 == 0:
            print(f"  mem0 t2 search: {j + 1}/{ns}", flush=True)
    s_nb["mem0 (as shipped)"] = nb_mem0
    s_nb["random (chance)"] = topk_random(ns, s_inst, max(KS), seed=SEED)

    print("Subsample metrics ...")
    sub_rows = [[n] + cells2(v, s_target, sy, s_exit, s_repos, ns) for n, v in s_nb.items()]
    s_maj = Counter(s_exit).most_common(1)[0][1] / ns

    def mem_dist_line(c: Counter, n: int) -> str:
        vals = list(c.values()) + [0] * (n - len(c))
        zero = sum(v == 0 for v in vals)
        return (f"min {min(vals)}, median {statistics.median(sorted(vals))}, "
                f"mean {statistics.mean(vals):.1f}, max {max(vals)}; "
                f"{zero} runs with zero memories")

    d1 = mem_dist_line(dist1, len(ids1))
    d2 = mem_dist_line(dist2, ns)

    # ================ write v2 files by splicing v1
    v1_t1 = (RESULTS / "track1-v1.md").read_text()
    md1 = v1_t1.replace("# Track 1 (ALFWorld, mechanism evidence) — v1 results",
                        "# Track 1 (ALFWorld, mechanism evidence) — v2 results")
    md1 = md1.replace(
        "*Generated by scripts/run_track1_v1.py.",
        "*Generated by scripts/run_v2_openai_mem0.py from the v1 tables (rows added, "
        "nothing recomputed). openai_small: text-embedding-3-small, input capped at "
        f"{EMB_TOK_CAP:,} cl100k tokens. {mem0_cfg_note} mem0 protocol: memory.add per run, "
        "memory.search(limit=50), candidates ranked by best-scoring memory, no-memory runs "
        "last in seeded-random order. mem0 memories per run (final store state): "
        f"{d1}. Via scripts/run_track1_v1.py:",
        1)
    for section, key in (("## Recall@k", "recall"), ("## MRR", "mrr"),
                         ("## Doppelganger pull rate", "pull"),
                         ("## Lexical-control split", "split")):
        md1 = insert_rows(md1, section, "| chance", [t1_openai[key], t1_mem0[key]])
    # winner line: recompute low-overlap MRR winner among v1 systems + new ones
    v1_low = {"structural": 0.709, "bm25": 0.157, "minilm (truncated, v0)": 0.177,
              "structural+bm25 rerank": 0.386, "minilm_chunked": 0.146,
              "bge_chunked": 0.157}
    v1_low["openai_small"] = t1_openai["_low"]
    v1_low["mem0 (as shipped)"] = t1_mem0["_low"]
    w1 = max(v1_low, key=lambda n: v1_low[n])
    md1 = md1.replace("On the low-overlap bucket, `structural` ranked first by MRR.",
                      f"On the low-overlap bucket, `{w1}` ranked first by MRR.")
    (RESULTS / "track1-v2.md").write_text(md1)

    v1_t2 = (RESULTS / "track2-v1.md").read_text()
    md2 = v1_t2.replace("# Track 2 (SWE, primary) — v1 results",
                        "# Track 2 (SWE, primary) — v2 results")
    md2 = md2.replace(
        "*Generated by scripts/run_track2_v1.py.",
        "*Generated by scripts/run_v2_openai_mem0.py from the v1 tables (rows added, "
        "nothing recomputed). openai_small: text-embedding-3-small, input capped at "
        f"{EMB_TOK_CAP:,} cl100k tokens (structural-scorer verification re-run on the "
        f"subsample store: max deviation {dev:.1e}). {mem0_cfg_note} mem0 memories per "
        f"run (subsample, final store state): {d2}. Via scripts/run_track2_v1.py:", 1)
    md2 = insert_rows(md2, "## Full set", "| length-only", [t2_openai_row])
    # replace the v1 subsample section (nomic skip note only) with the fairness table
    head, _, _tail = md2.partition("## Subsample")
    sub_header = (f"## Subsample (N = {ns:,} queries, fixed seed {SEED}; every system below "
                  "on the SAME query ids and candidate set)\n\n"
                  "*nomic_long skipped in v1 (remote code incompatible with installed "
                  "transformers 5); mem0 runs here under the same fairness rule.*\n\n")
    sub_table = "\n".join(md_table(
        ["system", "AUC (k=5)", "AUC (k=10)", f"exit acc (k={K_EXIT})",
         f"repo pull (k={K_PULL})"],
        sub_rows + [["majority class", "", "", f"{s_maj:.3f}", ""]]))
    full_winner = "structural" if 0.688 >= auc10_openai_full else "openai_small"
    md2 = (head + sub_header + sub_table + "\n\n"
           + f"On the headline metric (AUC at k=10, full set), `{full_winner}` ranked first.\n")
    (RESULTS / "track2-v2.md").write_text(md2)

    spend["stage B mem0 OpenAI usage, this run (measured)"] = (
        MEM0_LLM_TOK[0] * in_price + MEM0_LLM_TOK[1] * out_price
        + MEM0_EMB_TOK[0] * EMB_PRICE_IN)
    if MEM0_REUSED.get("t1"):  # those adds were paid for by the crashed run
        tok_prior = sum(truncate_tokens(t, 100_000)[1] for t in add_texts_t1)
        n_prior = MEM0_REUSED["t1"]
        spend["stage B t1 adds, prior crashed run (estimate)"] = (
            (tok_prior + n_prior * 500) * 2 * in_price + n_prior * 400 * out_price)
    total = sum(spend.values())
    print("\n=== SPEND ===")
    print(f"  mem0 measured tokens this run: {MEM0_LLM_TOK[0]:,} prompt, "
          f"{MEM0_LLM_TOK[1]:,} completion, {MEM0_EMB_TOK[0]:,} embedding")
    for k, v in spend.items():
        print(f"  {k}: ${v:.2f}")
    print(f"  TOTAL: ${total:.2f}")
    print(f"skipped items: {len(all_skips)}" + (f" -> {all_skips}" if all_skips else ""))
    print(f"\nmem0 t1 memories/run: {d1}")
    print(f"mem0 t2 memories/run: {d2}")
    print(f"track1 openai row: {t1_openai['mrr']}")
    print(f"track1 mem0 row:   {t1_mem0['mrr']}")
    print(f"track2 openai full row: {t2_openai_row}")
    print("subsample table:")
    print(sub_table)
    print(f"\nWrote {RESULTS / 'track1-v2.md'} and {RESULTS / 'track2-v2.md'}")


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code)
        sys.stdout.flush()
        os._exit(0 if e.code in (0, None) else 1)
    except BaseException:
        import traceback
        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)
    sys.stdout.flush()
    os._exit(0)
