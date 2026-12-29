"""Rubric v3 re-pilot, judge + report stage (steps 5-6 of the v3 protocol).

Judges pairs under rubric v3 (docs/design/relevance-rubric-draft.md) with the
120-command inputs from data/pilot/pairs_v3.json: temperature 0 where the
model supports it, two runs per pair, axes stated before the score. TEST-set
isolation is enforced by construction: `--stage tune` never reads the test
ids, and `--stage test` does no tuning (it only scores). The acceptance bar
(TEST only): exact agreement >= 0.70 AND quadratic-weighted Cohen's kappa
>= 0.60 vs the owner.

P34/P35: their owner labels depended on the 40-command window; if the owner
has not yet re-labeled them on docs/notes/pilot-recheck-p34-p35.md, they are
excluded from every agreement number (stated in the report).

The programmatic axes (run_axes_mech in qrels_v3_prep.py) are a DIAGNOSTIC
column only, never ground truth.

Usage (repo root, venv, OPENAI_API_KEY set):
    python scripts/qrels_v3_judge.py judge --stage tune  [--model gpt-5-mini]
    python scripts/qrels_v3_judge.py judge --stage test  [--model gpt-5-mini]
    python scripts/qrels_v3_judge.py report
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from qrels_v3_prep import parse_owner, run_axes_mech  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PILOT = ROOT / "data" / "pilot"
SHEET = ROOT / "docs" / "notes" / "pilot-judging-sheet.md"
RECHECK = ROOT / "docs" / "notes" / "pilot-recheck-p34-p35.md"
RUBRIC = ROOT / "docs" / "design" / "relevance-rubric-draft.md"
OUT = ROOT / "docs" / "notes" / "pilot-v3.md"
RESULTS = PILOT / "v3_results.json"
CAP_USD = 1.0
K = 3
W = np.array([[1 - (i - j) ** 2 / (K - 1) ** 2 for j in range(K)] for i in range(K)])
# gpt-5-mini (the handoff's named fallback) is deprecated on this project as
# of Dec 2026; its successor mini reasoning model there is gpt-5.4-mini
# ($0.75/M in, $4.50/M out per OpenAI's model page).
PRICES = {"gpt-4o-mini": (0.15 / 1e6, 0.60 / 1e6),
          "gpt-5.4-mini": (0.75 / 1e6, 4.50 / 1e6)}
WINDOW_HITS_40 = ["P09", "P33", "P34", "P35", "P38"]


def owner_labels() -> dict[str, int]:
    v2, _ = parse_owner(SHEET.read_text())
    v2["P35"] = 1  # owner correction, Dec 28
    # P34/P35 re-labels, entered by the owner on the recheck sheet by hand
    relabels = {}
    if RECHECK.exists():
        pid = None
        for line in RECHECK.read_text().splitlines():
            m = re.match(r"^## (P\d+)", line)
            if m:
                pid = m.group(1)
            m = re.match(r"^Score v3 \(0 / 1 / 2\):\s*([012])\b", line)
            if m and pid:
                relabels[pid] = int(m.group(1))
    v2.update(relabels)
    v2["_relabeled"] = sorted(relabels)  # type: ignore[assignment]
    return v2


def scorable(pids: list[str], labels: dict) -> tuple[list[str], list[str]]:
    relabeled = labels["_relabeled"]
    excluded = [p for p in pids if p in ("P34", "P35") and p not in relabeled]
    return [p for p in pids if p not in excluded], excluded


def prompt_for(pid: str, pairs: dict, rubric: str) -> str:
    d = pairs[pid]

    def side(label, s):
        cl = "\n".join(f"{k + 1}. {c}" for k, c in enumerate(s["commands"]))
        return (f"{label} issue (first 600 chars):\n{s['issue']}\n\n"
                f"{label} commands (up to 120, 80 chars each):\n{cl}")
    return (f"{rubric}\n\n---\n\n{side('RUN A', d['query'])}\n\n"
            f"{side('RUN B', d['candidate'])}\n\n"
            "Work mechanically, in this order. Your visible reply must "
            "contain STEP 0, STEP 1, STEP 2 and STEP 3 written out (do not "
            "reply with the digit alone).\n"
            "STEP 0 (degeneracy, decide first): a file created by `create "
            "<name>` with NO directory in its path is a scratch script. An "
            "`edit N:M` with no path in it edits EXACTLY ONE file: the one "
            "named by the MOST RECENT `open` or `create` before it — a file "
            "that was merely opened earlier and then replaced by a later "
            "`open` is NOT edited. An `edit <path> N:M` edits the named path. "
            "An edit whose target is a scratch script is NOT a repo-file "
            "edit. For each run, walk the command list keeping track of the "
            "currently-open file, list its scratch scripts, then list the "
            "DISTINCT repo files actually edited (count files, never edit "
            "commands — ten edits of one file is one file). If EITHER run "
            "edits zero repo files anywhere in its window, or immediately "
            "submits, or crashes, the final answer is 0 regardless of the "
            "axes.\n"
            "STEP 1: for RUN A and then RUN B, state each axis (a)-(d) in one "
            "short line per run, using the rubric's numeric definitions and "
            "the repo-file list from step 0. For (b), an execution command is "
            "a command that RUNS code (python/pytest/a CLI/sqlite3 etc.); "
            "`submit`, `rm`, `open`, `ls` and searches are not execution, and "
            "(b) is yes only if such a command appears AFTER the first "
            "repo-file edit. For (c), use the step-0 distinct-file count. For "
            "(d), locate-first needs a search/open/ls/find BEFORE the first "
            "repo-file edit.\n"
            "STEP 2: state which axes MATCH between the two runs and give the "
            "count M.\n"
            "STEP 3: apply this table literally: M = 4 -> 2; M = 2 or 3 -> 1; "
            "M = 0 or 1 -> 0 (and degeneracy from step 0 forces 0).\n"
            "Then, on the FINAL line, answer with the single digit from the "
            "table and nothing else.")


def exact(a, b):
    return sum(x == y for x, y in zip(a, b)) / len(a)


def wkappa(a, b):
    n = len(a)
    obs = np.zeros((K, K))
    for x, y in zip(a, b):
        obs[x, y] += 1
    obs /= n
    pa = float((W * obs).sum())
    pe = float((W * np.outer(obs.sum(1), obs.sum(0))).sum())
    return (pa - pe) / (1 - pe) if pe < 1 else float("nan")


def conf(a, b):
    c = np.zeros((K, K), dtype=int)
    for x, y in zip(a, b):
        c[x, y] += 1
    return c.tolist()


def load_results() -> dict:
    if RESULTS.exists():
        return json.loads(RESULTS.read_text())
    return {"stages": {}, "spend_usd": 0.0, "prompt_revisions": 0}


def judge(stage: str, model: str) -> None:
    split = json.loads((PILOT / "split.json").read_text())
    pairs = json.loads((PILOT / "pairs_v3.json").read_text())
    rubric = RUBRIC.read_text()
    labels = owner_labels()
    pids = split[stage]
    res = load_results()
    key_name = f"{stage}:{model}"
    if stage == "test" and key_name in res["stages"]:
        sys.exit(f"REFUSED: {key_name} already ran; TEST is scored once.")

    import tiktoken
    enc = tiktoken.get_encoding("cl100k_base")
    in_tok = sum(len(enc.encode(prompt_for(p, pairs, rubric),
                                disallowed_special=())) for p in pids) * 2
    out_est = len(pids) * 2 * (250 if model == "gpt-4o-mini" else 2000)
    est = in_tok * PRICES[model][0] + out_est * PRICES[model][1]
    print(f"{key_name}: estimate {in_tok:,} in + ~{out_est:,} out = ${est:.3f} "
          f"(spent so far ${res['spend_usd']:.3f}, cap ${CAP_USD})")
    if res["spend_usd"] + est > CAP_USD:
        sys.exit("ABORTED: would exceed the $1 cap.")

    from openai import OpenAI
    client = OpenAI()
    billed = [0, 0]
    judgments: dict[str, dict] = {}
    for run in (1, 2):
        for pid in pids:
            kwargs = {"temperature": 0} if model == "gpt-4o-mini" else {}
            r = client.chat.completions.create(
                model=model,
                messages=[{"role": "user",
                           "content": prompt_for(pid, pairs, rubric)}], **kwargs)
            billed[0] += r.usage.prompt_tokens
            billed[1] += r.usage.completion_tokens
            if (res["spend_usd"] + billed[0] * PRICES[model][0]
                    + billed[1] * PRICES[model][1]) > CAP_USD:
                sys.exit(f"ABORTED mid-stage: measured spend hit the "
                         f"${CAP_USD} cap at pair {pid} run {run}.")
            raw = (r.choices[0].message.content or "").strip()
            score = None
            for line in reversed([l.strip() for l in raw.splitlines() if l.strip()]):
                m = re.fullmatch(r"\D{0,20}([012])\D{0,8}", line)
                if m:
                    score = int(m.group(1))
                    break
            judgments.setdefault(pid, {})[f"run{run}"] = {
                "score": score, "raw": raw}
        print(f"  run {run}: {len(pids)} pairs", flush=True)
    spent = billed[0] * PRICES[model][0] + billed[1] * PRICES[model][1]

    use, excluded = scorable(pids, labels)
    o = [labels[p] for p in use]
    stats = {}
    for run in (1, 2):
        s = [judgments[p][f"run{run}"]["score"] for p in use]
        assert all(x in (0, 1, 2) for x in s), "unparsed judge score"
        stats[f"run{run}"] = {"exact": round(exact(o, s), 3),
                              "wkappa": round(wkappa(o, s), 3),
                              "confusion_owner_rows": conf(o, s)}
    s1 = [judgments[p]["run1"]["score"] for p in use]
    s2 = [judgments[p]["run2"]["score"] for p in use]
    stats["self"] = {"exact": round(exact(s1, s2), 3),
                     "wkappa": round(wkappa(s1, s2), 3)}
    res["stages"][key_name] = {
        "model": model, "stage": stage, "n_scored": len(use),
        "excluded_unrelabeled": excluded, "stats": stats,
        "judgments": judgments, "spent_usd": round(spent, 4),
    }
    res["spend_usd"] = round(res["spend_usd"] + spent, 4)
    RESULTS.write_text(json.dumps(res, indent=1))
    print(f"{key_name}: n={len(use)} (excluded {excluded or 'none'}); "
          f"run1 exact {stats['run1']['exact']}, wkappa {stats['run1']['wkappa']}; "
          f"run2 exact {stats['run2']['exact']}, wkappa {stats['run2']['wkappa']}; "
          f"self exact {stats['self']['exact']}; spend ${spent:.3f}")


def report() -> None:
    split = json.loads((PILOT / "split.json").read_text())
    thr = json.loads((PILOT / "threshold.json").read_text())
    res = load_results()
    labels = owner_labels()
    key = json.loads((PILOT / "key.json").read_text())
    full = {int(k): v for k, v in json.loads((PILOT / "full_cmds.json").read_text()).items()}
    judged = split["tune"] + split["test"]

    # programmatic axes diagnostic: mechanical match-bits vs owner's stated axes
    _, owner_axes = parse_owner(SHEET.read_text())
    owner_axes["P35"] = {"c", "d"}
    chosen_thr = 1 if "1 vs 2+" in thr["chosen"] else 2
    diag_rows = []
    for ax in "abcd":
        agree = total = 0
        for p in judged:
            if p not in owner_axes:
                continue
            A = run_axes_mech(full[key[p]["query_row"]])
            B = run_axes_mech(full[key[p]["cand_row"]])
            if ax == "a":
                mech = A["a"] == B["a"]
            elif ax == "b":
                mech = A["b"] == B["b"]
            elif ax == "c":
                fa = "f" if A["repo_files_edited"] <= chosen_thr else "s"
                fb = "f" if B["repo_files_edited"] <= chosen_thr else "s"
                mech = fa == fb
            else:
                mech = A["d"] == B["d"]
            agree += (mech == (ax in owner_axes[p]))
            total += 1
        diag_rows.append(f"| ({ax}) | {total} | {agree / total:.2f} |")

    def conf_md(c, la, lb):
        rows = [f"| {la} \\ {lb} | 0 | 1 | 2 |", "|---|---|---|---|"]
        rows += [f"| **{i}** | " + " | ".join(str(c[i][j]) for j in range(K)) + " |"
                 for i in range(K)]
        return rows

    L = ["# Rubric v3 re-pilot: held-out test split", "",
         "*Generated by scripts/qrels_v3_judge.py (prep: scripts/qrels_v3_prep.py). "
         "Rubric v3 (docs/design/relevance-rubric-draft.md): four mechanical "
         "axes, 120-command window with explicit truncation markers. Owner "
         "labels are the 45 pairs of docs/notes/pilot-judging-sheet.md "
         "(P35 = 1 per the owner's correction); P34/P35 are excluded from "
         "agreement wherever the owner has not yet re-labeled them on "
         "docs/notes/pilot-recheck-p34-p35.md, their 40-window labels being "
         "the thing under re-check. TEST was never read by any tuning step "
         f"and was scored once per model. Prompt revisions on TUNE: "
         f"{res['prompt_revisions']} (limit 2). The handoff's named stronger "
         "model, gpt-5-mini, is deprecated on this key's project (404); its "
         "successor mini reasoning model there, gpt-5.4-mini, was used "
         "instead. On its first TUNE pass gpt-5.4-mini returned a bare digit "
         "with no stated axes (49 of 50 responses '0'), violating the "
         "axes-before-score protocol; one format-compliance line was added "
         "requiring the steps in the visible reply — counted separately from "
         "the two wording revisions, since without it the protocol does not "
         "run on that model at all.*", "",
         "## Window check", "",
         f"Judged pairs whose displayed run hit the old 40-command window: "
         f"{', '.join(WINDOW_HITS_40)}. The v3 inputs use a 120-command window "
         "and append \"[truncated: N more commands]\" beyond it; "
         "re-check material for P34/P35 (the two whose degeneracy call "
         "depended on the window) is in docs/notes/pilot-recheck-p34-p35.md.", "",
         "## Split (seed 0, stratified by owner v2 score)", "",
         f"- TUNE ({len(split['tune'])}): {', '.join(split['tune'])}",
         f"- TEST ({len(split['test'])}): {', '.join(split['test'])}", "",
         "## Scope threshold (set on TUNE only)", "",
         "| candidate rule | agree | n | agreement |", "|---|---|---|---|"]
    for c in thr["candidates"]:
        L.append(f"| {c['rule']} | {c['agree']} | {c['n']} | {c['agreement']:.2f} |")
    L += ["", f"Chosen: **{thr['chosen']}** (written into rubric v3).", ""]

    bar_lines = []
    for key_name, st in res["stages"].items():
        s = st["stats"]
        L += [f"## {st['stage'].upper()} — {st['model']} "
              f"(N scored = {st['n_scored']}"
              + (f", excluded {', '.join(st['excluded_unrelabeled'])}"
                 if st["excluded_unrelabeled"] else "") + ")", "",
              "| comparison | exact | quadratic-weighted kappa |", "|---|---|---|",
              f"| owner vs run 1 | {s['run1']['exact']:.2f} | {s['run1']['wkappa']:.2f} |",
              f"| owner vs run 2 | {s['run2']['exact']:.2f} | {s['run2']['wkappa']:.2f} |",
              f"| run 1 vs run 2 | {s['self']['exact']:.2f} | {s['self']['wkappa']:.2f} |",
              "", *conf_md(s["run1"]["confusion_owner_rows"], "owner", "run 1"), ""]
        if st["stage"] == "test":
            ok = s["run1"]["exact"] >= 0.70 and s["run1"]["wkappa"] >= 0.60
            bar_lines.append(
                f"**{'PASS' if ok else 'FAIL'}** — {st['model']} on TEST: "
                f"exact {s['run1']['exact']:.2f} (bar 0.70), weighted kappa "
                f"{s['run1']['wkappa']:.2f} (bar 0.60), run 1.")
    L += ["## Programmatic axes (diagnostic, not ground truth)", "",
          "*Four axes computed mechanically from the raw command lists "
          "(scratch = `create` with no directory component; repo-file edits "
          "tracked through the open/create/edit cursor), compared as "
          "match-bits against the owner's stated matched axes on all judged "
          "pairs that have them.*", "",
          "| axis | pairs | agreement |", "|---|---|---|", *diag_rows, "",
          f"## Spend", "", f"${res['spend_usd']:.3f} total (cap ${CAP_USD}).", "",
          "## Acceptance bar", "", *(bar_lines or ["(TEST not yet run.)"]), ""]
    OUT.write_text("\n".join(L) + "\n")
    print("\n".join(L))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("judge")
    j.add_argument("--stage", choices=["tune", "test"], required=True)
    j.add_argument("--model", default="gpt-4o-mini", choices=list(PRICES))
    sub.add_parser("report")
    args = ap.parse_args()
    try:
        if args.cmd == "judge":
            judge(args.stage, args.model)
        else:
            report()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)
    sys.stdout.flush()
    os._exit(0)
