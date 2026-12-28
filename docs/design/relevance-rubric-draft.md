# Relevance rubric v2 for pooled judgments, coding track

Question per (query run, candidate run) pair, judged from RAW
trajectories (issue text + full command list), never from signatures,
blind to which system retrieved the candidate:

"Did these two runs do the same kind of work?"

Score by four explicit axes, each compared between the two runs (an
axis MATCHES when both runs fall on the same side of it):

(a) scratch reproduction script used: yes / no;
(b) verification run after editing (re-run the repro, run tests, or
    execute the CLI): yes / no;
(c) scope: focused on one target file vs sprawling across several;
(d) order: locate-first vs edit-first.

2 = all four axes match.
1 = two or three axes match.
0 = zero or one axis matches, or either run is degenerate (immediate
    submit, no repo file edited at all, or crash).

Outcome is never a criterion; judges never see outcomes, system names,
ranks or signatures.
