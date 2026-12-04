# Benchmark design v2 (working name: DoppelBench; name unpublished)

Evidence trail: docs/notes/nebius-audit.md (task-identity gold killed:
gold pairs out-word distractors), docs/notes/family-premise.md
(family gold killed: structure is blind to mutation family),
docs/notes/alfworld-premise.md (track 1 premise passed),
docs/notes/swe-predictivity.md (track 2 probe passed: structural kNN
AUC 0.688 vs length-only 0.465 vs lexical 0.500).

## Question

Given one agent run as a query, can a retriever find past runs that did
the same KIND of work, when lexically magnetic lookalikes are present?
After arXiv:2609.01556, whose hard case (same task type, different
object and receptacle) is track 1's gold rule. Methodological note: gold
is ecological (labels decide, wording uncontrolled); lexical overlap is
measured and split afterwards, never used to select gold.

## Track 2: SWE-agent trajectories (PRIMARY)

- Relevance definition (decided Dec 4, Nabira): a good retrieval on
  coding traces is one whose retrieved runs are informative about how
  the query run ends. Label-free; task labels were tested and rejected
  (nebius-audit Part 2, family-premise). The retriever never sees the
  query's outcome; only the grader does.
- Corpus: nebius/SWE-agent-trajectories via the sweagent adapter, first
  10,000 rows (447 instances), same as the probe.
- Queries: every run. Candidates: every other run EXCLUDING the same
  instance_id (no task-identity leakage).
- Metric 1 (headline): outcome AUC of the top-k retrieved set's success
  fraction, k in {5, 10}, bootstrap 95% CI.
- Metric 2: exit-status accuracy by top-k majority vs majority-class.
- Metric 3 (same-repo pull): fraction of top-k from the query's repo
  (parsed from instance_id). The lexical magnet of this domain; report
  per system, expected high for word-based systems.
- Systems: structural (as shipped), BM25 over full trajectory text,
  MiniLM over full trajectory text (note the model's input truncation
  and state what text window it saw), length-only, random (the chance
  row, computed by resampling).

## Track 1: ALFWorld (mechanism evidence)

Validates the mechanism on the paper's corpus; not the target domain.

336 trajectories, AgentInstruct/ALFWorld, the paper corpus.

- QUERY: each trajectory with complete labels (task_type, target_object,
  goal_receptacle known).
- CANDIDATES: all other 335 trajectories. No constructed pools; the
  whole store is the haystack.
- GOLD: same task_type, different target_object AND different
  goal_receptacle (the paper's hard case).
- DOPPELGANGERS (measured, not gold): candidates sharing the query's
  target_object or goal_receptacle with a DIFFERENT task_type. Verb-level
  measurement put shared-object overlap at 0.650 Jaccard, the lexical
  magnet of this domain.
- Queries whose labels are incomplete (e.g. look_at_obj_in_light has no
  receptacle) are excluded as queries but remain as candidates.
- Systems (v0): structural (find_similar, weighted n-gram motifs, as
  shipped); lexical (BM25 over full trajectory text, states + actions);
  embedding (all-MiniLM-L6-v2 over full trajectory text);
  structure-then-lexical rerank (structural top-20, BM25 rerank within).
- Metrics: Recall@k (k=1,5,10) and MRR over gold; exact hypergeometric
  chance per query (gold count vs store size), aggregated for the chance
  row; bootstrap 95% CIs over queries (1,000 resamples); lexical-control
  split (queries bucketed by their gold set's mean full-text overlap
  with the query; headline is the lowest bucket); doppelganger pull rate
  (fraction of each system's top-10 that are doppelgangers as defined
  above).

## Later systems (both tracks)

A production embedder; one incumbent memory system (Mem0 or LangMem).
Honesty clause: results publish whichever system wins.

## Parked

Query-by-structural-pattern (corpus memo, quote 016): premise untested.
