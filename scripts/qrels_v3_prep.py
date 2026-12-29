"""Rubric v3 re-pilot, prep stage (steps 1-3 of the v3 protocol).

1. Window check: judged pairs (P01-P45) where either run shows exactly 40
   commands; full command lists re-extracted from the dataset for every run in
   the pool; v3 judge inputs rebuilt with a 120-command window plus a
   "[truncated: N more commands]" marker (data/pilot/pairs_v3.json, gitignored);
   blind re-check sheet for P34/P35 (full run-B command list) written to
   docs/notes/pilot-recheck-p34-p35.md for the owner to re-label by hand.
2. Split: seed-0 split of the 45 owner-labeled pairs into TUNE (25) / TEST
   (20), stratified by owner v2 score -> data/pilot/split.json. TEST is never
   read by any tuning step (the judge script reads it only in its final
   scoring pass).
3. Scope threshold, set on TUNE only: the owner's recorded per-run scope calls
   (focused/sprawl, parsed from her notes) vs mechanical distinct-repo-files-
   edited counts, at thresholds "1 vs 2+" and "1-2 vs 3+" (scratch files
   excluded). The winner goes into rubric v3.

Owner labels are read, never written. Zero API spend in this stage.

Run from the repo root (inside the venv):
    python scripts/qrels_v3_prep.py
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

ROOT = Path(__file__).resolve().parent.parent
PILOT = ROOT / "data" / "pilot"
SHEET = ROOT / "docs" / "notes" / "pilot-judging-sheet.md"
RECHECK = ROOT / "docs" / "notes" / "pilot-recheck-p34-p35.md"
DATASET = "nebius/SWE-agent-trajectories"
N = 10_000
SEED = 0
WINDOW = 120
SNIP = 80
N_TUNE = 25

ACI = {"open", "create", "edit", "goto", "scroll_up", "scroll_down",
       "search_dir", "search_file", "find_file", "submit"}
NON_EXEC_SHELL = {"ls", "cd", "grep", "find", "rm", "cat", "echo", "pwd", "head", "tail"}


# ---------------- owner labels (read-only; P35 correction per owner, Dec 28)
def parse_owner(sheet_text: str):
    """Owner v2 scores and matched-axes sets. For P01-P30 the 'Score v2' line;
    for P31-P45 the single 'Score' line IS the v2 score (graded under v2)."""
    v2, axes = {}, {}
    pid = None
    for line in sheet_text.splitlines():
        m = re.match(r"^## (P\d+)\s*$", line)
        if m:
            pid = m.group(1)
        if pid is None:
            continue
        n = int(pid[1:])
        sm = re.match(r"^Score( v2)? \(0 / 1 / 2\):\s*([012])\b\s*(.*)$", line)
        if sm and (sm.group(1) or n > 30):
            v2[pid] = int(sm.group(2))
            axm = re.search(r"Axes matched:\s*(.*)$", sm.group(3))
            if axm:
                seg = re.split(r"\(|Note:", axm.group(1))[0].strip()
                axes[pid] = (set() if seg.lower().startswith("none")
                             else set(re.findall(r"\b([abcd])\b", seg)))
    return v2, axes


def parse_scope_calls(sheet_text: str) -> dict[str, dict[str, str]]:
    """Owner's per-run scope calls. Formats seen in her notes:
    'a: yes/yes/sprawl/locate-first; b: no/no/focused/locate-first' (quad per
    run) and 'c: focused/focused' (axis c, run A / run B)."""
    out: dict[str, dict[str, str]] = {}
    pid = None
    for line in sheet_text.splitlines():
        m = re.match(r"^## (P\d+)\s*$", line)
        if m:
            pid = m.group(1)
            continue
        if pid is None or not (line.startswith("Score") or line.startswith("Note:")):
            continue
        for rl, scope in re.findall(
                r"\b([ab]): (?:yes|no)/(?:yes|no)/(focused|sprawl|no-edit)/(?:locate-first|edit-first)",
                line):
            out.setdefault(pid, {})["A" if rl == "a" else "B"] = scope
        m2 = re.search(r"\bc: (focused|sprawl|no-edit)/(focused|sprawl|no-edit)", line)
        if m2:
            out.setdefault(pid, {})["A"] = m2.group(1)
            out.setdefault(pid, {})["B"] = m2.group(2)
    return out


# ---------------- mechanical repo-file-edit tracking (shared with the judge
# stage's diagnostic column; defined from raw command first-lines only)
def run_axes_mech(cmds: list[str]) -> dict:
    """Mechanical axes from raw commands. Scratch file = created via
    `create <name>` with no '/' in the name (reproduce/test scripts at the
    repo root). Repo-file edits tracked via the open/create/edit cursor."""
    scratch: set[str] = set()
    cur: str | None = None
    repo_edits: list[str] = []
    first_repo_edit_i: int | None = None
    exec_after_edit = False
    locate_before_edit = False
    for i, raw in enumerate(cmds):
        toks = raw.strip().split()
        if not toks:
            continue
        head = toks[0]
        if head == "create" and len(toks) > 1:
            path = toks[1]
            if "/" not in path:
                scratch.add(path)
            cur = path
        elif head == "open" and len(toks) > 1:
            cur = toks[1]
        elif head == "edit":
            target = cur
            if len(toks) > 2 and ":" in toks[2] and ":" not in toks[1]:
                target = toks[1]  # "edit <path> N:M"
            elif len(toks) > 1 and ":" not in toks[1]:
                target = toks[1]
            if target and target not in scratch:
                if target not in repo_edits:
                    repo_edits.append(target)
                if first_repo_edit_i is None:
                    first_repo_edit_i = i
        elif head in ("search_dir", "search_file", "find_file", "ls", "grep",
                      "find") or head == "open":
            if first_repo_edit_i is None:
                locate_before_edit = True
        if head not in ACI and head not in NON_EXEC_SHELL:
            if first_repo_edit_i is not None:
                exec_after_edit = True
    n_files = len(repo_edits)
    return {
        "a": bool(scratch),
        "b": exec_after_edit,
        "repo_files_edited": n_files,
        "d": "locate-first" if locate_before_edit or first_repo_edit_i is None
             else ("locate-first" if first_repo_edit_i > 0 and any(
                 c.split()[0] in ("search_dir", "search_file", "find_file",
                                  "ls", "grep", "find", "open")
                 for c in cmds[:first_repo_edit_i] if c.strip()) else "edit-first"),
        "degenerate": n_files == 0,
    }


def main() -> None:
    key = json.loads((PILOT / "key.json").read_text())
    pairs_v1 = json.loads((PILOT / "pairs.json").read_text())
    sheet_text = SHEET.read_text()
    judged = [f"P{k:02d}" for k in range(1, 31)] + [f"P{k}" for k in range(31, 46)]

    # ---- owner labels
    v2, axes = parse_owner(sheet_text)
    v2["P35"] = 1
    axes["P35"] = {"c", "d"}
    scope_calls = parse_scope_calls(sheet_text)
    assert all(p in v2 for p in judged), "owner v2 labels incomplete"
    print(f"owner labels: {len(judged)} pairs; per-run scope calls recorded on "
          f"{sum(1 for p in judged if p in scope_calls)} pairs")

    # ---- step 1: full command lists for every row in the pool
    rows_needed = sorted({key[p]["query_row"] for p in key}
                         | {key[p]["cand_row"] for p in key})
    print(f"Streaming first {N:,} rows of {DATASET} for {len(rows_needed)} runs ...")
    from datasets import load_dataset
    from precedent.sweagent import FENCE
    need = set(rows_needed)
    full: dict[int, list[str]] = {}
    stream = load_dataset(DATASET, split="train", streaming=True)
    for i, row in enumerate(islice(stream, N)):
        if i in need:
            lines = []
            for msg in row["trajectory"]:
                if msg.get("role") == "ai":
                    blocks = FENCE.findall(msg.get("text") or "")
                    if blocks:
                        lines.append(blocks[0].strip().splitlines()[0]
                                     if blocks[0].strip() else "")
            full[i] = lines
        if (i + 1) % 2000 == 0:
            print(f"  {i + 1:,} rows ...", flush=True)
    (PILOT / "full_cmds.json").write_text(
        json.dumps({str(k): v for k, v in full.items()}))

    window_hits = [p for p in judged
                   if len(pairs_v1[p]["query"]["commands"]) == 40
                   or len(pairs_v1[p]["candidate"]["commands"]) == 40]
    print(f"judged pairs at the 40-command window: {window_hits}")

    def windowed(row: int) -> list[str]:
        cmds = [c[:SNIP] for c in full[row]]
        if len(cmds) > WINDOW:
            return cmds[:WINDOW] + [f"[truncated: {len(cmds) - WINDOW} more commands]"]
        return cmds

    pairs_v3 = {}
    for p, k in key.items():
        pairs_v3[p] = {
            "query": {"issue": pairs_v1[p]["query"]["issue"],
                      "commands": windowed(k["query_row"])},
            "candidate": {"issue": pairs_v1[p]["candidate"]["issue"],
                          "commands": windowed(k["cand_row"])},
        }
    (PILOT / "pairs_v3.json").write_text(json.dumps(pairs_v3, indent=1))
    over120 = [p for p in judged
               if len(full[key[p]["query_row"]]) > WINDOW
               or len(full[key[p]["cand_row"]]) > WINDOW]
    print(f"wrote pairs_v3.json ({WINDOW}-command window); judged pairs still "
          f"truncated at {WINDOW}: {over120 or 'none'}")

    # ---- recheck sheet for P34/P35 (blind: full run-B command list)
    L = ["# Re-check sheet: P34 and P35, full run-B command lists (BLIND)",
         "",
         "*The main sheet showed only each run's first 40 commands; run B of "
         "both these pairs hit that window, and their degeneracy calls "
         "depended on it. Below is run B's FULL command list (every command, "
         "same 80-char truncation per line). Run A is unchanged — see the "
         "pair in docs/notes/pilot-judging-sheet.md. Re-label by hand under "
         "rubric v3; nothing here names systems, ranks or outcomes.*", ""]
    for p in ("P34", "P35"):
        cmds = [c[:SNIP] for c in full[key[p]["cand_row"]]]
        L += [f"## {p} — Run B, all {len(cmds)} commands", "", "```"]
        L += [f"{k + 1:3d}. {c}" for k, c in enumerate(cmds)]
        L += ["```", "", "Score v3 (0 / 1 / 2): ___   Axes matched: ___", ""]
    RECHECK.write_text("\n".join(L) + "\n")
    print(f"wrote {RECHECK}")

    # ---- step 2: stratified seed-0 split (45 -> TUNE 25 / TEST 20)
    rng = np.random.default_rng(SEED)
    strata = {q: sorted([p for p in judged if v2[p] == q], key=lambda s: int(s[1:]))
              for q in (0, 1, 2)}
    quota = {q: len(strata[q]) * N_TUNE / len(judged) for q in strata}
    take = {q: int(quota[q]) for q in strata}
    for q in sorted(strata, key=lambda q: quota[q] - int(quota[q]), reverse=True):
        if sum(take.values()) < N_TUNE:
            take[q] += 1
    tune, test = [], []
    for q, pids_ in strata.items():
        perm = [pids_[i] for i in rng.permutation(len(pids_))]
        tune += perm[:take[q]]
        test += perm[take[q]:]
    tune = sorted(tune, key=lambda s: int(s[1:]))
    test = sorted(test, key=lambda s: int(s[1:]))
    assert len(tune) == N_TUNE and len(test) == len(judged) - N_TUNE
    assert not set(tune) & set(test)
    (PILOT / "split.json").write_text(json.dumps(
        {"seed": SEED, "stratified_by": "owner v2 score",
         "tune": tune, "test": test}, indent=1))
    print(f"split: TUNE {len(tune)} / TEST {len(test)}; per-score TUNE "
          f"{ {q: sum(v2[p] == q for p in tune) for q in (0, 1, 2)} }")

    # ---- step 3: scope threshold on TUNE only (TEST never read here)
    print("\nScope threshold (TUNE pairs only; owner per-run calls vs "
          "mechanical distinct repo files edited, scratch excluded):")
    rows_table = []
    for name, thr in (("focused = 1 file (1 vs 2+)", 1),
                      ("focused = 1-2 files (1-2 vs 3+)", 2)):
        agree = total = 0
        for p in tune:
            if p not in scope_calls:
                continue
            for side, rowk in (("A", "query_row"), ("B", "cand_row")):
                call = scope_calls[p].get(side)
                if call not in ("focused", "sprawl"):
                    continue
                nfiles = run_axes_mech(full[key[p][rowk]])["repo_files_edited"]
                if nfiles == 0:
                    continue  # no-edit runs carry no focused/sprawl call
                mech = "focused" if nfiles <= thr else "sprawl"
                agree += (mech == call)
                total += 1
        rows_table.append((name, agree, total,
                           agree / total if total else float("nan")))
        print(f"  {name}: {agree}/{total} = {agree / total:.2f}" if total
              else f"  {name}: no comparable runs")
    best = max(rows_table, key=lambda r: r[3])
    print(f"chosen threshold: {best[0]}")
    (PILOT / "threshold.json").write_text(json.dumps(
        {"candidates": [{"rule": r[0], "agree": r[1], "n": r[2],
                         "agreement": round(r[3], 3)} for r in rows_table],
         "chosen": best[0]}, indent=1))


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
