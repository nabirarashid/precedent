# Relevance rubric v3 for pooled judgments, coding track

Question per (query run, candidate run) pair, judged from RAW
trajectories (issue text + command list, 120-command window with an
explicit "[truncated: N more commands]" marker beyond it), never from
signatures, blind to which system retrieved the candidate:

"Did these two runs do the same kind of work?"

Score by four explicit axes, each compared between the two runs (an
axis MATCHES when both runs fall on the same side of it). A scratch
script is a file created by the run outside the repo's source tree
(e.g. `create reproduce.py` / `create test_x.py` with no directory in
the path); a repo-file edit is an edit whose target is not a scratch
script.

(a) scratch reproduction script: the run creates a file outside the
    repo's source tree (reproduce/test scripts), yes / no;
(b) verification after editing: any execution command after the first
    repo-file edit (re-run the repro, run tests, or execute the CLI),
    yes / no;
(c) scope: focused = exactly 1 distinct repo file edited; sprawling =
    2 or more (scratch files excluded; threshold set empirically on the
    TUNE split against the owner's pilot calls, 0.88 agreement vs 0.71
    for a 1-2 vs 3+ rule);
(d) order: locate-first = any search/open/ls/find command before the
    first repo-file edit; otherwise edit-first.

2 = all four axes match.
1 = two or three axes match.
0 = zero or one axis matches, or either run is degenerate: no repo-file
    edit anywhere in the window, immediate submit, or crash. A
    degeneracy call on a run that shows a truncation marker must say
    "within window".

Outcome is never a criterion; judges never see outcomes, system names,
ranks or signatures.
