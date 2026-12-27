"""M2 control: does track-2 AUC measure structural similarity, or just shallow stats?

Computes 12 cheap per-run features from the Signature and record alone (no text,
no API, zero spend) over the same 10,000 rows / seed as the track-2 harness, then
scores two shallow predictors with the harness's own metric machinery:

  A. supervised: logistic regression on the standardized features, GroupKFold by
     instance_id (5 folds, no instance leaks across folds), out-of-fold predicted
     probability -> AUC;
  B. unsupervised kNN: k=10 nearest runs in standardized feature space
     (Euclidean), same exclusion rules as track 2 (exclude="instance" and
     exclude="repo"), neighbor success fraction -> AUC. The apples-to-apples
     counterpart of structural kNN.

Token sets (canonical tokens from canonicalize.py):
  n_edit   : edit, editor.str_replace, editor.create
  n_view   : open, editor.view, goto, scroll_up, scroll_down
  n_search : bash.grep, search_dir, search_file, find_file, bash.find
  n_test   : "bash.python -m pytest", "bash.python -m unittest"
  n_python : any token starting with "bash.python" (bash.python, bash.python3,
             bash.python -m X)
  edit_test_loops: adjacent transitions token[i] in n_edit-set and token[i+1] a
             python run (startswith "bash.python" or == "bash.pytest")

The feature table is written to data/cache/shallow_features_track2.npz
(gitignored). Structural / length-only / random rows in the report are copied
verbatim from docs/results/track2-v2.md and track2-heldout-repo.md, not
recomputed. Writes docs/notes/shallow-feature-control.md.

Run from the repo root (inside the venv):
    python scripts/run_shallow_control.py
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from itertools import islice
from pathlib import Path

import numpy as np
from datasets import load_dataset
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import GroupKFold

from precedent.benchmark_swe import (
    boot_ci,
    exclusion_groups,
    majority_label,
    repo_of,
    success_fraction,
    topk_from_sims,
)
from precedent.canonicalize import build_signature
from precedent.sweagent import to_trace_record

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit_nebius_dataset import md_table  # noqa: E402

DATASET = "nebius/SWE-agent-trajectories"
N = 10_000
K = 10
SEED = 0
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "notes" / "shallow-feature-control.md"
CACHE = ROOT / "data" / "cache" / "shallow_features_track2.npz"

EDIT = {"edit", "editor.str_replace", "editor.create"}
VIEW = {"open", "editor.view", "goto", "scroll_up", "scroll_down"}
SEARCH = {"bash.grep", "search_dir", "search_file", "find_file", "bash.find"}
TEST = {"bash.python -m pytest", "bash.python -m unittest"}

# Copied verbatim from docs/results/track2-v2.md and track2-heldout-repo.md
# (as regenerated under deterministic tie-breaking, commit 41c98a1).
REFERENCE_ROWS = [
    ["structural kNN (exclude=\"instance\", v2)",
     "0.686 [0.673, 0.698]", "0.788 [0.780, 0.796]"],
    ["structural kNN (exclude=\"repo\", held-out)",
     "0.683 [0.670, 0.694]", "0.786 [0.778, 0.794]"],
]
TAIL_ROWS = [
    ["length-only (exclude=\"instance\", v2)",
     "0.465 [0.452, 0.478]", "0.832 [0.825, 0.839]"],
    ["random (chance, exclude=\"instance\", v2)",
     "0.489 [0.476, 0.503]", "0.663 [0.654, 0.673]"],
]
STRUCTURAL_AUC10 = {"instance": 0.686, "repo": 0.683}
STRUCTURAL_CI = {"instance": (0.673, 0.698), "repo": (0.670, 0.694)}

FEATURES = [
    "step_count", "tool_call_count", "distinct_token_count", "n_edit",
    "n_view", "n_search", "n_test", "n_python", "edit_test_loops",
    "max_repeat_run", "n_submit", "ends_with_submit",
]


def is_run(tok: str) -> bool:
    return tok.startswith("bash.python") or tok == "bash.pytest"


def features_of(sig) -> list[float]:
    toks = sig.canonical_steps
    max_rep = 0
    cur = 0
    prev = None
    for t in toks:
        cur = cur + 1 if t == prev else 1
        prev = t
        max_rep = max(max_rep, cur)
    loops = sum(1 for a, b in zip(toks, toks[1:]) if a in EDIT and is_run(b))
    return [
        float(sig.step_count),
        float(sig.tool_call_count),
        float(len(set(toks))),
        float(sum(t in EDIT for t in toks)),
        float(sum(t in VIEW for t in toks)),
        float(sum(t in SEARCH for t in toks)),
        float(sum(t in TEST for t in toks)),
        float(sum(t.startswith("bash.python") for t in toks)),
        float(loops),
        float(max_rep),
        float(sum(t == "submit" for t in toks)),
        float(bool(toks) and toks[-1] == "submit"),
    ]


def main() -> None:
    if CACHE.exists():
        d = np.load(CACHE)
        f = d["features"]
        inst = [str(x) for x in d["inst"]]
        target = [bool(x) for x in d["target"]]
        exit_status = [str(x) for x in d["exit_status"]]
        print(f"Loaded cached feature table ({f.shape[0]:,} x {f.shape[1]}) "
              f"from {CACHE}")
    else:
        print(f"Streaming first {N:,} rows of {DATASET} ...")
        stream = load_dataset(DATASET, split="train", streaming=True)
        feats, inst, target, exit_status = [], [], [], []
        for i, row in enumerate(islice(stream, N)):
            rec = to_trace_record(row, i)
            sig = build_signature(rec)
            feats.append(features_of(sig))
            inst.append(rec.task_id)
            target.append(bool(row["target"]))
            exit_status.append(str(row["exit_status"]))
        f = np.asarray(feats, dtype=np.float64)
    y = np.array(target)
    exit_order = [s for s, _ in Counter(exit_status).most_common()]

    mu, sd = f.mean(axis=0), f.std(axis=0)
    sd[sd == 0.0] = 1.0
    z = (f - mu) / sd
    if not CACHE.exists():
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(CACHE, features=f, standardized=z,
                            names=np.array(FEATURES), inst=np.array(inst),
                            target=np.array(target),
                            exit_status=np.array(exit_status))
        print(f"Wrote feature table ({f.shape[0]:,} x {f.shape[1]}) to {CACHE}")

    def auc_ci(scores):
        auc = roc_auc_score(y, scores)

        def stat(idx, s=scores):
            yy = y[idx]
            return None if yy.min() == yy.max() else roc_auc_score(yy, s[idx])
        lo, hi = boot_ci(stat, N, seed=SEED)
        return auc, f"{auc:.3f} [{lo:.3f}, {hi:.3f}]"

    # A. supervised: logistic regression, GroupKFold by instance_id, OOF probs.
    oof = np.zeros(N)
    for tr, te in GroupKFold(n_splits=5).split(z, y, groups=inst):
        clf = LogisticRegression(max_iter=1000, random_state=SEED)
        clf.fit(z[tr], y[tr])
        oof[te] = clf.predict_proba(z[te])[:, 1]
    logit_auc, logit_cell = auc_ci(oof)
    print(f"shallow logistic (OOF): AUC {logit_cell}")

    # B. unsupervised kNN in standardized feature space, Euclidean.
    sq = (z * z).sum(axis=1)
    rows: list[list[str]] = []
    knn_auc: dict[str, tuple[float, str]] = {}
    for mode in ("instance", "repo"):
        groups = exclusion_groups(inst, mode)
        pool = max(Counter(groups).values()) + 64
        neigh = []
        for start in range(0, N, 500):
            end = min(start + 500, N)
            # ranking by Euclidean distance == ranking by 2*q.c - ||c||^2
            sims = 2.0 * (z[start:end] @ z.T) - sq
            for r in range(sims.shape[0]):
                neigh.append(topk_from_sims(sims[r], start + r, groups, K,
                                            pool_size=pool))
        repos = [repo_of(x) for x in inst]
        if mode == "repo":
            assert all(repos[c] != repos[q]
                       for q, cand in enumerate(neigh) for c in cand)
        auc, cell = auc_ci(success_fraction(neigh, target, K))
        knn_auc[mode] = (auc, cell)
        pred = majority_label(neigh, exit_status, K, exit_order)
        hit = np.array([p == t for p, t in zip(pred, exit_status)], dtype=float)
        lo, hi = boot_ci(lambda idx: float(hit[idx].mean()), N, seed=SEED)
        rows.append([f"shallow kNN (exclude=\"{mode}\")", cell,
                     f"{hit.mean():.3f} [{lo:.3f}, {hi:.3f}]"])
        print(f"shallow kNN exclude={mode}: AUC {cell}  "
              f"(pool {pool:,})")

    rows.append(["shallow logistic (GroupKFold by instance)", logit_cell,
                 "n/a (no neighbor list)"])

    # Best shallow predictor vs structural, like-for-like where one exists.
    cands = {
        'shallow kNN (exclude="instance")': ("instance", *knn_auc["instance"]),
        'shallow kNN (exclude="repo")': ("repo", *knn_auc["repo"]),
        "shallow logistic": ("instance", logit_auc, logit_cell),
    }
    best_name = max(cands, key=lambda n: cands[n][1])
    best_mode, best_auc, best_cell = cands[best_name]
    s_auc = STRUCTURAL_AUC10[best_mode]
    s_lo, s_hi = STRUCTURAL_CI[best_mode]
    gap = s_auc - best_auc
    excl = "excludes" if best_auc < s_lo or best_auc > s_hi else "does NOT exclude"

    table = "\n".join(md_table(
        ["system", "AUC (k=10)", "exit acc (k=10)"],
        REFERENCE_ROWS + rows + TAIL_ROWS))
    body = [
        "# Shallow-feature control: does track-2 AUC measure similarity?",
        "",
        f"*Generated by scripts/run_shallow_control.py. Same first {N:,} rows of "
        f"`{DATASET}` (streaming), seed {SEED}, bootstrap 1,000 resamples, "
        "percentile 95% CIs, as the track-2 harness. 12 per-run features from "
        "the Signature and record only (step/tool-call/distinct-token counts, "
        "edit/view/search/test/python token counts, edit-then-run transitions, "
        "longest identical-token run, submit count, ends-with-submit); "
        "z-scored; table cached in data/cache/ (gitignored). Structural, "
        "length-only and random rows are copied verbatim from "
        "docs/results/track2-v2.md and track2-heldout-repo.md, not recomputed. "
        "Shallow kNN: k=10 nearest in standardized feature space (Euclidean), "
        "harness exclusion rules. Shallow logistic: out-of-fold probabilities, "
        "GroupKFold (5) by instance_id.*",
        "",
        table,
        "",
        f"AUC (k=10) gap, structural kNN minus best shallow predictor "
        f"({best_name}, structural under matched exclusion \"{best_mode}\"): "
        f"{s_auc:.3f} [{s_lo:.3f}, {s_hi:.3f}] - {best_cell} = {gap:+.3f}.",
        f"The structural 95% CI [{s_lo:.3f}, {s_hi:.3f}] {excl} the best "
        f"shallow point estimate ({best_auc:.3f}).",
        "",
    ]
    OUT.write_text("\n".join(body) + "\n")
    print("\n".join(body))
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
