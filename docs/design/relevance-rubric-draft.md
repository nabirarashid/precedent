# Relevance rubric (draft) for pooled judgments, coding track

Question per (query run, candidate run) pair, judged from RAW
trajectories (issue text + full command list), never from signatures,
blind to which system retrieved the candidate:

"Did these two runs do the same kind of work?"

2 = same core workflow and tactic: the same phases in the same order
    with the same kind of moves (e.g. locate via search, reproduce with
    a script, iterate edit-then-run on one file, run the test suite,
    submit), even though the code, repo, and wording differ.
1 = broadly similar phase structure but a different core pattern (e.g.
    both reproduce-then-edit, but one iterates on tests while the other
    never runs them; or one is exploration-heavy and the other edits
    immediately).
0 = unrelated work (different phases, different kinds of moves, or one
    run is degenerate: immediate submit, pure exploration, or a crash).

Outcome is NOT a criterion. A failed twin of a successful run is a 2.
Judges see no outcome labels.

Pilot: 20-30 pairs, LLM judge vs owner, before any full pool.
