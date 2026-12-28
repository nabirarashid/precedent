"""M2: pooled relevance judgments, PILOT (phase A: pool + blind sheet + LLM judge).

Pool: 6 seed-0 queries from the fixed 1,000-run track-2 subsample (runs with
fewer than 8 tool calls excluded as degenerate); per query the top-5 under
exclude="repo" from structural, bm25 and openai_small (v2 cache), unioned and
deduped. Mem0's stored rankings are used when its v2 qdrant store still exists;
if it does not (the store lived in a temp scratch dir), the pool says so and
uses the other three systems. The hidden key (which systems retrieved each
candidate, at what rank, and both runs' outcomes) goes to data/pilot/key.json
(gitignored) and is never shown to any judge.

Sheet: docs/notes/pilot-judging-sheet.md, pairs in a seed-0 shuffled order,
BLIND: per pair only the two issue texts (first 600 chars) and the two raw
command lists (first 40 commands, 80 chars each) — no system names, ranks,
outcomes, exit statuses or signatures. The same condensed inputs go to
data/pilot/pairs.json for the LLM judge.

LLM judge: gpt-4o-mini (fallback gpt-5-mini if the project lacks it), prompt =
the rubric verbatim (docs/design/relevance-rubric-draft.md) + the condensed
inputs, temperature 0 where supported, each pair judged twice
(self-consistency). Token/cost estimate printed first; aborts above $2.
Scores go ONLY to data/pilot/llm_judgments.json (gitignored), never into the
sheet, so the owner judges blind.

Run from the repo root (inside the venv, OPENAI_API_KEY set):
    python scripts/run_qrels_pilot.py
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from itertools import islice
from pathlib import Path

import numpy as np
from datasets import load_dataset

from precedent.benchmark_swe import (
    VectorBM25,
    exclusion_groups,
    make_store,
    motif_matrix,
    repo_of,
    topk_from_sims,
    verify_matrix,
)
from precedent.canonicalize import build_signature
from precedent.embedders import fixed_subsample
from precedent.sweagent import FENCE, to_trace_record

DATASET = "nebius/SWE-agent-trajectories"
N = 10_000
SUB = 1_000
SEED = 0
K = 5
N_QUERIES = 6
MIN_TOOL_CALLS = 8
TEXT_CAP = 20_000
ISSUE_CAP = 600
CMD_N = 40
SNIP = 80
CAP_USD = 2.0
# $/token (input, output), December 2026 list prices
PRICES = {"gpt-4o-mini": (0.15 / 1e6, 0.60 / 1e6),
          "gpt-5-mini": (0.25 / 1e6, 2.00 / 1e6)}
WORD = re.compile(r"\w+")
ROOT = Path(__file__).resolve().parent.parent
PILOT = ROOT / "data" / "pilot"
SHEET = ROOT / "docs" / "notes" / "pilot-judging-sheet.md"
RUBRIC = ROOT / "docs" / "design" / "relevance-rubric-draft.md"
CACHE = ROOT / "data" / "cache"


def find_mem0_store() -> Path | None:
    """The v2 mem0 track-2 qdrant store, if its scratch dir survived: a
    directory named by PRECEDENT_MEM0_SCRATCH or a precedent_mem0_* tempdir,
    holding t2/collection/mem0_t2 with actual files in it."""
    candidates = []
    env = os.environ.get("PRECEDENT_MEM0_SCRATCH")
    if env:
        candidates.append(Path(env))
    import tempfile
    candidates += sorted(Path(tempfile.gettempdir()).glob("precedent_mem0_*"))
    for c in candidates:
        coll = c / "t2" / "collection" / "mem0_t2"
        if coll.exists() and any(coll.iterdir()):
            return c
    return None


def main() -> None:
    print(f"Streaming first {N:,} rows of {DATASET} ...")
    stream = load_dataset(DATASET, split="train", streaming=True)
    sigs, inst, target, exit_status, texts, issues, cmds = [], [], [], [], [], [], []
    for i, row in enumerate(islice(stream, N)):
        rec = to_trace_record(row, i)
        sigs.append(build_signature(rec))
        inst.append(rec.task_id)
        target.append(bool(row["target"]))
        exit_status.append(str(row["exit_status"]))
        texts.append("\n".join(m.get("text") or "" for m in row["trajectory"])[:TEXT_CAP])
        issue = next((m.get("text") or "" for m in row["trajectory"]
                      if m.get("role") == "user"), "")
        issues.append(issue)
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

    sub = fixed_subsample(N, SUB, seed=SEED)
    s_sigs = [sigs[i] for i in sub]
    s_inst = [inst[i] for i in sub]
    groups = exclusion_groups(s_inst, "repo")
    pool_size = max(Counter(groups).values()) + 16

    # ---- queries: first 6 eligible positions of a seed-0 permutation
    rng = np.random.default_rng(SEED)
    order = rng.permutation(SUB)
    queries = [int(j) for j in order
               if s_sigs[int(j)].tool_call_count >= MIN_TOOL_CALLS][:N_QUERIES]
    assert len(queries) == N_QUERIES
    print(f"queries (subsample positions): {queries}")
    print(f"  tool calls: {[s_sigs[j].tool_call_count for j in queries]}")

    # ---- systems, each ranking the same 1,000-run candidate set
    s_x = motif_matrix(make_store(s_sigs))
    verify_matrix(s_x, make_store(s_sigs), seed=SEED)
    s_tokens = [WORD.findall(texts[i].lower()) for i in sub]
    bm25 = VectorBM25(s_tokens)
    s_emb = np.load(CACHE / "openai_track2.npz")["emb"][sub]
    notes: list[str] = []

    def top5(name: str, j: int) -> list[int]:
        if name == "structural":
            row = (s_x[j] @ s_x.T).toarray()[0]
        elif name == "bm25":
            row = (bm25.query_matrix([j]) @ bm25.w.T).toarray()[0]
        else:
            row = s_emb[j] @ s_emb.T
        return topk_from_sims(row, j, groups, K, pool_size=pool_size)

    system_names = ["structural", "bm25", "openai_small"]
    mem0_scratch = find_mem0_store()
    if mem0_scratch is None:
        notes.append("mem0 rankings unavailable for every query: the v2 qdrant "
                     "store lived in a temp scratch dir and has been cleaned "
                     "(directories remain, zero files); the pool uses the "
                     "other three systems.")
        print(f"NOTE: {notes[-1]}")
    else:
        system_names.append("mem0 (as shipped)")
        print(f"mem0 store found at {mem0_scratch}")

    def mem0_top5() -> dict[int, list[int]]:
        """Top-5 per query from the stored mem0 rankings (v2 protocol:
        candidates ranked by best-scoring memory; no-memory runs excluded here
        rather than randomly ranked, since a seeded-random tail is not a
        retrieval judgment). Repo exclusion applied."""
        os.environ.setdefault("MEM0_TELEMETRY", "False")
        from mem0 import Memory
        m = Memory.from_config({
            "llm": {"provider": "openai", "config": {"model": "gpt-5-mini",
                                                     "is_reasoning_model": True}},
            "vector_store": {"provider": "qdrant", "config": {
                "collection_name": "mem0_t2", "embedding_model_dims": 1536,
                "path": str(mem0_scratch / "t2")}}})
        sub_ids = [f"row{i}" for i in sub]
        pos = {rid: j for j, rid in enumerate(sub_ids)}
        out = {}
        for j in queries:
            res = m.search(texts[sub[j]], filters={"user_id": "store"}, top_k=50)
            hits = (res or {}).get("results", res if isinstance(res, list) else [])
            best: dict[str, float] = {}
            for h in hits:
                rid = (h.get("metadata") or {}).get("trace_id")
                if rid is not None:
                    s = float(h.get("score") or 0.0)
                    best[rid] = max(best.get(rid, -1e9), s)
            ranked = sorted((c for c in best if c != sub_ids[j]),
                            key=lambda c: (-best[c], c))
            cands = [pos[c] for c in ranked if groups[pos[c]] != groups[j]][:K]
            out[j] = cands
            if len(cands) < K:
                notes.append(f"mem0 returned only {len(cands)} candidates for "
                             f"query at subsample position {j}.")
        return out

    mem0_ranks = mem0_top5() if mem0_scratch is not None else {}

    # ---- pool: union + dedupe per query
    pairs = []  # (query_pos, cand_pos, {system: rank})
    for j in queries:
        by_cand: dict[int, dict[str, int]] = {}
        for name in system_names:
            ranked = mem0_ranks[j] if name.startswith("mem0") else top5(name, j)
            for r, c in enumerate(ranked, 1):
                by_cand.setdefault(c, {})[name] = r
        for c, srcs in sorted(by_cand.items()):
            assert groups[c] != groups[j], "repo-exclusion violation"
            pairs.append((j, c, srcs))
    print(f"pool: {len(pairs)} (query, candidate) pairs from "
          f"{len(queries)} queries x {len(system_names)} systems")

    # ---- blind shuffled order and pair ids
    perm = np.random.default_rng(SEED).permutation(len(pairs))
    ordered = [pairs[int(p)] for p in perm]
    pids = [f"P{k + 1:02d}" for k in range(len(ordered))]

    def condensed(pos: int) -> dict:
        i = sub[pos]
        return {"issue": issues[i][:ISSUE_CAP],
                "commands": [c[:SNIP] for c in cmds[i][:CMD_N]]}

    PILOT.mkdir(parents=True, exist_ok=True)
    key = {}
    pairs_json = {}
    for pid, (j, c, srcs) in zip(pids, ordered):
        key[pid] = {
            "query_row": int(sub[j]), "query_id": inst[sub[j]],
            "cand_row": int(sub[c]), "cand_id": inst[sub[c]],
            "retrieved_by": srcs,
            "query_outcome": "success" if target[sub[j]] else "failure",
            "query_exit": exit_status[sub[j]],
            "cand_outcome": "success" if target[sub[c]] else "failure",
            "cand_exit": exit_status[sub[c]],
        }
        pairs_json[pid] = {"query": condensed(j), "candidate": condensed(c)}
    (PILOT / "key.json").write_text(json.dumps(key, indent=1))
    (PILOT / "pairs.json").write_text(json.dumps(pairs_json, indent=1))
    print(f"wrote {PILOT / 'key.json'} and {PILOT / 'pairs.json'} (gitignored)")

    # ---- the human sheet (BLIND)
    def block(label: str, d: dict) -> list[str]:
        issue = " ".join(d["issue"].split())
        out = [f"**{label} — issue (first {ISSUE_CAP} chars):**", "",
               f"> {issue}", "",
               f"**{label} — commands (first {CMD_N}, each truncated to "
               f"{SNIP} chars):**", "", "```"]
        out += [f"{k + 1:2d}. {c}" for k, c in enumerate(d["commands"])]
        out += ["```", ""]
        return out

    L = [
        "# Pilot judging sheet: pooled relevance, coding track (BLIND)",
        "",
        "*Judge each pair from the raw material below only. Pairs are in a "
        "shuffled order; nothing here says which system retrieved a candidate, "
        "at what rank, or how either run ended. Fill in a score and an "
        "optional note per pair.*",
        "",
        "**Question per pair: \"Did these two runs do the same kind of "
        "work?\"**",
        "",
        "```",
        "2 = same core workflow and tactic: the same phases in the same order",
        "    with the same kind of moves (e.g. locate via search, reproduce with",
        "    a script, iterate edit-then-run on one file, run the test suite,",
        "    submit), even though the code, repo, and wording differ.",
        "1 = broadly similar phase structure but a different core pattern (e.g.",
        "    both reproduce-then-edit, but one iterates on tests while the other",
        "    never runs them; or one is exploration-heavy and the other edits",
        "    immediately).",
        "0 = unrelated work (different phases, different kinds of moves, or one",
        "    run is degenerate: immediate submit, pure exploration, or a crash).",
        "```",
        "",
        "*Outcome is NOT a criterion. A failed twin of a successful run is "
        "a 2.*",
        "",
    ]
    for pid in pids:
        d = pairs_json[pid]
        L += [f"## {pid}", ""]
        L += block("Run A", d["query"])
        L += block("Run B", d["candidate"])
        L += ["Score (0 / 1 / 2): ___   Note: ___", ""]
    SHEET.write_text("\n".join(L) + "\n")
    print(f"wrote {SHEET} ({len(pids)} pairs)")

    # ---- LLM judge
    if not os.environ.get("OPENAI_API_KEY"):
        print("OPENAI_API_KEY not set: human sheet built, LLM judge skipped.")
        report(key, pids, None, 0.0, notes)
        return

    rubric = RUBRIC.read_text()

    def prompt_for(pid: str) -> str:
        d = pairs_json[pid]

        def side(label, s):
            cl = "\n".join(f"{k + 1}. {c}" for k, c in enumerate(s["commands"]))
            return (f"{label} issue (first {ISSUE_CAP} chars):\n{s['issue']}\n\n"
                    f"{label} commands (first {CMD_N}, 80 chars each):\n{cl}")
        return (f"{rubric}\n\n---\n\n{side('RUN A', d['query'])}\n\n"
                f"{side('RUN B', d['candidate'])}\n\n"
                "Answer with a single digit 0, 1 or 2 on the first line, "
                "then one sentence of reasoning.")

    import tiktoken
    enc = tiktoken.get_encoding("cl100k_base")
    in_tok = sum(len(enc.encode(prompt_for(pid), disallowed_special=()))
                 for pid in pids) * 2
    out_tok = len(pids) * 2 * 80
    model = "gpt-4o-mini"
    est = in_tok * PRICES[model][0] + out_tok * PRICES[model][1]
    print(f"LLM judge estimate ({model}): {in_tok:,} input + ~{out_tok:,} "
          f"output tokens = ${est:.3f}")
    if est > CAP_USD:
        sys.exit(f"ABORTED: estimate ${est:.2f} exceeds the ${CAP_USD} cap.")

    from openai import OpenAI
    client = OpenAI()
    billed_in = billed_out = 0

    def judge(pid: str, model: str) -> tuple[dict, str]:
        nonlocal billed_in, billed_out
        kwargs = {"temperature": 0} if model == "gpt-4o-mini" else {}
        resp = client.chat.completions.create(
            model=model, messages=[{"role": "user", "content": prompt_for(pid)}],
            **kwargs)
        billed_in += resp.usage.prompt_tokens
        billed_out += resp.usage.completion_tokens
        raw = (resp.choices[0].message.content or "").strip()
        first = raw.splitlines()[0].strip() if raw else ""
        m = re.match(r"^\s*([012])\b", first)
        return {"score": int(m.group(1)) if m else None, "raw": raw}, model

    # model availability probe on the first call; fall back once
    judgments: dict[str, dict] = {}
    used_model = model
    for run in (1, 2):
        for pid in pids:
            try:
                j, used_model = judge(pid, used_model)
            except Exception as e:
                if used_model == "gpt-4o-mini" and (
                        "model" in str(e).lower() or "not found" in str(e).lower()):
                    used_model = "gpt-5-mini"
                    print(f"gpt-4o-mini unavailable ({type(e).__name__}); "
                          "falling back to gpt-5-mini (no temperature param)")
                    j, used_model = judge(pid, used_model)
                else:
                    raise
            judgments.setdefault(pid, {"model": used_model})[f"run{run}"] = j
        print(f"  LLM judge run {run}: {len(pids)} pairs done", flush=True)

    both = [(judgments[p]["run1"]["score"], judgments[p]["run2"]["score"])
            for p in pids]
    agree = sum(a == b and a is not None for a, b in both) / len(both)
    prices = PRICES[used_model]
    spent = billed_in * prices[0] + billed_out * prices[1]
    (PILOT / "llm_judgments.json").write_text(json.dumps(
        {"model": used_model, "self_agreement": agree,
         "judgments": judgments}, indent=1))
    print(f"wrote {PILOT / 'llm_judgments.json'} (gitignored)")
    report(key, pids, agree, spent, notes, used_model,
           f"{billed_in:,} in / {billed_out:,} out tokens")


def report(key, pids, agree, spent, notes, model="(skipped)", tokens="") -> None:
    per_system: Counter = Counter()
    multi = 0
    for pid in pids:
        srcs = key[pid]["retrieved_by"]
        for s in srcs:
            per_system[s] += 1
        if len(srcs) > 1:
            multi += 1
    print("\n=== PILOT REPORT (safe to show the owner) ===")
    print(f"pairs: {len(pids)}")
    for s, c in per_system.most_common():
        print(f"  retrieved by {s}: {c} pairs")
    print(f"  retrieved by more than one system: {multi} pairs")
    for n in notes:
        print(f"  NOTE: {n}")
    if agree is not None:
        print(f"LLM judge: {model}, 2 runs/pair, self-agreement {agree:.0%} "
              f"({tokens})")
    print(f"spend: ${spent:.3f} (cap ${CAP_USD})")
    print("LLM score distribution withheld (in data/pilot/llm_judgments.json "
          "only) so the owner judges blind.")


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
