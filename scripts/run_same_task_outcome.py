"""Diagnostic (Jan 2): same-task outcome test — does structural similarity
treat a failed attempt at the same task as unrelated to a successful one?

From the 10,000-row track-2 store: instances with >= 2 successful and >= 1
failed trajectories qualify. Pair groups:
  SS      : all success-success pairs within a qualifying instance;
  SF      : all success-failure pairs within a qualifying instance;
  BASE_SS : cross-instance controls matched in count to SS, per instance
            (seed 0): for each SS pair of instance I, one random success of I
            paired with one random success of a different qualifying instance;
  BASE_SF : cross-instance controls matched in count to SF, per instance
            (seed 0): for each SF pair of instance I, one random success of I
            paired with one random failure of a different qualifying instance.
Per pair: structural similarity (the shipped weighted n-gram motif cosine,
IDF over the full 10,000-run store, sparse matrix verified against the shipped
scorer) and shallow-feature distance (the 12 z-scored features cached by
scripts/run_shallow_control.py, Euclidean; also reported as 1/(1+d)).

Zero spend: the shallow features come from data/cache/shallow_features_track2.npz
and the dataset rows stream for free. Writes docs/notes/same-task-outcome.md.

Run from the repo root (inside the venv):
    python scripts/run_same_task_outcome.py
"""

from __future__ import annotations

import os
import sys
from collections import defaultdict
from itertools import combinations, islice
from pathlib import Path

import numpy as np
from datasets import load_dataset

from precedent.benchmark_swe import make_store, motif_matrix, verify_matrix
from precedent.canonicalize import build_signature
from precedent.sweagent import FENCE, to_trace_record

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit_nebius_dataset import md_table  # noqa: E402
from run_shallow_control import CACHE, DATASET, FEATURES, N, SEED  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "notes" / "same-task-outcome.md"
LINE_CAP = 80
CMD_CAP = 120
N_EXAMPLES = 3


def quartiles(v: np.ndarray) -> tuple[float, float, float]:
    return tuple(np.percentile(v, [25, 50, 75]))


def stat_block(vals: np.ndarray) -> list[str]:
    q1, med, q3 = quartiles(vals)
    return [f"{vals.mean():.3f}", f"{med:.3f}", f"{q1:.3f}", f"{q3:.3f}", f"{len(vals)}"]


def per_instance_block(by_inst: dict[str, np.ndarray]) -> list[str]:
    """Each statistic computed within each instance, then averaged across
    instances with equal weight."""
    means, meds, q1s, q3s = [], [], [], []
    for v in by_inst.values():
        q1, med, q3 = quartiles(v)
        means.append(v.mean())
        meds.append(med)
        q1s.append(q1)
        q3s.append(q3)
    return [f"{np.mean(means):.3f}", f"{np.mean(meds):.3f}",
            f"{np.mean(q1s):.3f}", f"{np.mean(q3s):.3f}", f"{len(by_inst)}"]


def main() -> None:
    assert CACHE.exists(), "run scripts/run_shallow_control.py first (builds the cache)"
    d = np.load(CACHE)
    feats = d["features"]
    z = d["standardized"]
    inst = [str(x) for x in d["inst"]]
    target = np.array([bool(x) for x in d["target"]])
    assert list(d["names"]) == FEATURES or [str(x) for x in d["names"]] == FEATURES

    # qualifying instances
    succ_of: dict[str, list[int]] = defaultdict(list)
    fail_of: dict[str, list[int]] = defaultdict(list)
    for i, (t, ins) in enumerate(zip(target, inst)):
        (succ_of if t else fail_of)[ins].append(i)
    qual = sorted(i for i in set(inst)
                  if len(succ_of[i]) >= 2 and len(fail_of[i]) >= 1)
    print(f"{len(qual)} qualifying instances "
          f"(>= 2 successes and >= 1 failure) of {len(set(inst))}")

    # stream once: signatures for every row (store IDF), raw command first-lines
    # for rows in qualifying instances only
    need_cmds = {i for q in qual for i in succ_of[q] + fail_of[q]}
    print(f"Streaming first {N:,} rows of {DATASET} ...")
    stream = load_dataset(DATASET, split="train", streaming=True)
    sigs, cmds = [], {}
    for i, row in enumerate(islice(stream, N)):
        rec = to_trace_record(row, i)
        assert rec.task_id == inst[i] and bool(row["target"]) == bool(target[i])
        sigs.append(build_signature(rec))
        if i in need_cmds:
            lines = []
            for msg in row["trajectory"]:
                if msg.get("role") == "ai":
                    blocks = FENCE.findall(msg.get("text") or "")
                    if blocks:
                        lines.append(blocks[0].strip().splitlines()[0]
                                     if blocks[0].strip() else "")
            cmds[i] = lines
        if (i + 1) % 2000 == 0:
            print(f"  {i + 1:,} rows ...", flush=True)

    print("Structural: sparse motif matrix over the full store ...")
    store = make_store(sigs)
    x = motif_matrix(store)
    dev = verify_matrix(x, store, seed=SEED)
    print(f"  verified against motif_similarity on 50 random pairs (max |delta| = {dev:.2e})")

    # pair groups (each pair tagged with its instance; BASE pairs with their
    # anchor instance, whose pair count they match)
    rng = np.random.default_rng(SEED)
    other = {q: [o for o in qual if o != q] for q in qual}
    pairs: dict[str, list[tuple[str, int, int]]] = {g: [] for g in
                                                    ("SS", "SF", "BASE_SS", "BASE_SF")}
    for q in qual:
        ss = list(combinations(succ_of[q], 2))
        sf = [(s, f) for s in succ_of[q] for f in fail_of[q]]
        pairs["SS"] += [(q, a, b) for a, b in ss]
        pairs["SF"] += [(q, a, b) for a, b in sf]
        for _ in ss:
            j = other[q][rng.integers(len(other[q]))]
            pairs["BASE_SS"].append((q, succ_of[q][rng.integers(len(succ_of[q]))],
                                     succ_of[j][rng.integers(len(succ_of[j]))]))
        for _ in sf:
            j = other[q][rng.integers(len(other[q]))]
            pairs["BASE_SF"].append((q, succ_of[q][rng.integers(len(succ_of[q]))],
                                     fail_of[j][rng.integers(len(fail_of[j]))]))
    assert len(pairs["BASE_SS"]) == len(pairs["SS"])
    assert len(pairs["BASE_SF"]) == len(pairs["SF"])
    counts_line = ", ".join(f"{g} {len(pairs[g]):,}" for g in pairs)
    print(f"pairs: {counts_line}")

    # similarities per pair
    def structural_sims(plist):
        a = [p[1] for p in plist]
        b = [p[2] for p in plist]
        return np.asarray(x[a].multiply(x[b]).sum(axis=1)).ravel()

    def shallow_dists(plist):
        a = [p[1] for p in plist]
        b = [p[2] for p in plist]
        return np.linalg.norm(z[a] - z[b], axis=1)

    sims = {"structural": {g: structural_sims(p) for g, p in pairs.items()}}
    dist = {g: shallow_dists(p) for g, p in pairs.items()}
    sims["shallow 1/(1+d)"] = {g: 1.0 / (1.0 + v) for g, v in dist.items()}

    def grouped(g, vals):
        out = defaultdict(list)
        for (q, _, _), v in zip(pairs[g], vals):
            out[q].append(v)
        return {k: np.asarray(v) for k, v in out.items()}

    # report tables
    dist_rows, gap_rows, frac_rows, sentences = [], [], [], []
    methods = {"structural similarity": sims["structural"],
               "shallow distance (Euclidean)": dist,
               "shallow similarity 1/(1+d)": sims["shallow 1/(1+d)"]}
    for mname, mv in methods.items():
        for g in pairs:
            dist_rows.append([mname, g, "pooled"] + stat_block(mv[g]))
            dist_rows.append([mname, g, "per-instance"]
                             + per_instance_block(grouped(g, mv[g])))

    for mname in ("structural similarity", "shallow similarity 1/(1+d)"):
        mv = methods[mname]
        for a, b in (("SS", "BASE_SS"), ("SF", "BASE_SF")):
            pooled = mv[a].mean() - mv[b].mean()
            per_a = np.mean([v.mean() for v in grouped(a, mv[a]).values()])
            per_b = np.mean([v.mean() for v in grouped(b, mv[b]).values()])
            gap_rows.append([mname, f"mean_{a} - mean_{b}",
                             f"{pooled:+.3f}", f"{per_a - per_b:+.3f}"])
            if a == "SF":
                gaps = (mname, pooled, per_a - per_b)
                closer = "ARE rated closer" if pooled > 0 else "are NOT rated closer"
                sentences.append(
                    f"Under {mname}, same-task failures {closer} to same-task "
                    f"successes than cross-task success-failure pairs are: "
                    f"mean_SF - mean_BASE_SF = {pooled:+.3f} pooled, "
                    f"{gaps[2]:+.3f} averaged per instance.")
        base_med = float(np.median(mv["BASE_SF"]))
        pooled_frac = float((mv["SF"] < base_med).mean())
        per_frac = np.mean([(v < base_med).mean()
                            for v in grouped("SF", mv["SF"]).values()])
        frac_rows.append([mname, f"{base_med:.3f}",
                          f"{pooled_frac:.3f}", f"{per_frac:.3f}"])

    # feature audit: none of the 12 derives from target/exit_status; report
    # point-biserial correlation with the outcome label over the 10,000 runs
    audit_rows = []
    y = target.astype(float)
    for j, name in enumerate(FEATURES):
        f = feats[:, j]
        r = 0.0 if f.std() == 0 else float(np.corrcoef(f, y)[0, 1])
        audit_rows.append([name, "no", f"{r:+.3f}"])
    top = sorted(audit_rows, key=lambda r: -abs(float(r[2])))[:3]

    # examples: the 3 SF pairs with the lowest structural similarity
    sf_sims = sims["structural"]["SF"]
    sf_shal = sims["shallow 1/(1+d)"]["SF"]
    worst = np.argsort(sf_sims)[:N_EXAMPLES]
    ex_lines = []
    for rank, k in enumerate(worst, 1):
        q, a, b = pairs["SF"][k]
        ex_lines += [f"### Example {rank}: instance `{q}`",
                     "",
                     f"Structural similarity {sf_sims[k]:.3f}; shallow similarity "
                     f"1/(1+d) {sf_shal[k]:.3f}. Run A succeeded; run B failed.",
                     ""]
        for label, row_i in (("Run A (success)", a), ("Run B (failure)", b)):
            lines = [c[:LINE_CAP] for c in cmds[row_i]]
            if len(lines) > CMD_CAP:
                lines = lines[:CMD_CAP] + [f"[truncated: {len(cmds[row_i]) - CMD_CAP} more]"]
            ex_lines += [f"**{label}** (row {row_i}, {len(cmds[row_i])} commands)",
                         "", "```"] + lines + ["```", ""]

    body = [
        "# Same-task outcome test: are same-task failures rated as unrelated?",
        "",
        f"*Generated by scripts/run_same_task_outcome.py. First {N:,} rows of "
        f"`{DATASET}` (streaming); {len(qual)} qualifying instances (>= 2 "
        "successes and >= 1 failure). Pair counts: "
        + counts_line + ". BASE pairs are cross-instance controls drawn from "
        "the qualifying instances only, matched in count to SS / SF per anchor "
        f"instance, seed {SEED}, sampled with replacement: for each within-"
        "instance pair of instance I, one random success of I paired with one "
        "random success (BASE_SS) or failure (BASE_SF) of a different "
        "qualifying instance. Structural similarity: the shipped weighted "
        "n-gram motif cosine, IDF over the full 10,000-run store, sparse "
        "matrix verified against motif_similarity on 50 random pairs (max "
        f"deviation {dev:.1e}). Shallow-feature distance: Euclidean over the "
        "12 z-scored features cached by scripts/run_shallow_control.py; also "
        "reported as similarity 1/(1+d). Per-instance rows: each statistic "
        "computed within each instance (BASE pairs grouped by their anchor "
        "instance), then averaged across instances with equal weight. Values "
        "rounded to 3 decimals.*",
        "",
        "## Distributions",
        "",
        *md_table(["method", "group", "view", "mean", "median", "Q1", "Q3", "n"],
                  dist_rows),
        "",
        "## Key gaps",
        "",
        *md_table(["method", "gap", "pooled", "per-instance"], gap_rows),
        "",
        "## SF pairs below the BASE_SF median",
        "",
        "*Reference: the pooled BASE_SF median of the method; the per-instance "
        "column is the within-instance fraction below that reference, averaged "
        "across instances.*",
        "",
        *md_table(["method", "BASE_SF median", "pooled fraction", "per-instance"],
                  frac_rows),
        "",
        "## Feature audit",
        "",
        "*The 12 shallow features, whether each encodes outcome directly "
        "(derived from `target` or `exit_status`), and its point-biserial "
        "correlation with the outcome label over the 10,000 runs. All 12 are "
        "computed from the Signature's canonical tokens and counts alone; none "
        "reads `target` or `exit_status`.*",
        "",
        *md_table(["feature", "encodes outcome directly", "point-biserial r"],
                  audit_rows),
        "",
        "Closest to outcome in practice: "
        + "; ".join(f"`{r[0]}` (r = {r[2]})" for r in top) + ".",
        "",
        "## The 3 SF pairs with the lowest structural similarity",
        "",
        *ex_lines,
        *sentences,
        "",
    ]
    OUT.write_text("\n".join(body) + "\n")
    print("\n".join(body[:body.index("## The 3 SF pairs with the lowest structural similarity")]))
    print("\n".join(sentences))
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
