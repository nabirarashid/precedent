# Precedent journey log

## Nov 12: M1 closed
DONE: hand-check harness built and run (20 SWE-smith runs, 434 calls); quote-blind splitting bug found in real data and fixed same day (ca45e31, 30 tests); 20/20 signatures reviewed faithful by me; signature spec v0 written, reviewed, committed.
DECIDED: find | xargs grep stays bash.find (keeps repo hunts distinct from targeted greps); python -m lifts the module, python -c doesn't; dropped non-salient segments recorded as a known limit.
BLOCKED: nothing.
NEXT: M2 kickoff — find_similar + benchmark harness (name collision check first).
SCOPE FLAG: none.

## Nov 15: M2 opened: find_similar works
DONE: benchmark name collision checks run (SigBench taken, StareBench confusable, DisguiseBench wrong neighborhood); working name DoppelBench chosen, clean across web/GitHub/PyPI/HF/arXiv. Sprint 1: SignatureStore, seq + motif scorers, IDF weighting, find_similar v0 (4226da7). Demo exposed unigram degeneracy (26-token vocab, top-3 ties at 0.999). Sprint 2 same day: 1-3-gram motifs + smoothed IDF (7c57628, 46 tests); ties broken, neighbors visibly share structure (edit-test loops match edit-test loops, grep-heavy explorers match each other).
DECIDED: unit of structure is the n-gram, not the token; smoothed IDF floors common grams at 1.0 instead of erasing them; benchmark name DoppelBench (neutral ground for the publish-even-if-we-lose clause); project-internal decisions are made in the Precedent chat, with loud flags on anything that changes shape, spends money, or adds a lane.
BLOCKED: nothing.
NEXT: scoring design note + benchmark harness design (the three-way: structure-only vs lexical-only vs structure-then-lexical), then baselines.
SCOPE FLAG: none. WATCHING: retrieval is outcome-blind by design right now; revisit when failures enter the store.

## Nov 19: benchmark design: two premises tested, two killed
DONE: DoppelBench design note v0 drafted (gold by task identity, same-repo doppelgangers). Nebius audit parts 1+2 (babb04e, 9e76135): full 80k characterized (3,591 instances, 578 mixed-model, 42 repos with 10+ instances); BUT same-instance gold pairs are MORE word-similar than same-repo distractors (0.59 vs 0.36, holds even without issue text), so task-identity gold defeats the lexical trap. Family-gold premise test (0b016da): same-repo pairs do out-word same-family pairs (P=0.843, trap real), but structural score is blind to mutation family (P(A>B)=0.44; family vs random a wash), so family-gold dies too.
DECIDED: gold is never filtered by wording (ecological gold, observational overlap split; methodological upgrade over the paper's constructed gold). Benchmark gold is outcome-agnostic (same task, any grade); outcome-matched reported as secondary. Failures stay retrievable by design.
LEARNED: structure tracks workflow style, words track repo; relevance must be defined on an axis structure lives on.
BLOCKED: SWE-track gold definition is open again, by evidence.
NEXT: ALFWorld track premise test (paper's object/receptacle construction, 336 traces), and evaluate query-by-pattern as the SWE track (corpus quote 016's ask; programmatically checkable gold).
SCOPE FLAG: none.

## Nov 19 (evening): first benchmark results: the thesis holds
DONE: ALFWorld track built end to end in one session: pinned fetch script (sha-verified, nothing vendored), AgentInstruct adapter (verb-only tokens, object/receptacle quarantined, 99.3% verb coverage), premise test PASSED (structure separates hard-case gold from cross-type, P=0.768; A~C confirms quarantine), then full harness (299 queries, 4 systems, exact hypergeometric chance, bootstrap CIs). Results: structural recall@1 0.498 vs 0.145 chance, MRR 0.660 vs 0.325; BM25/MiniLM at-or-below chance overall and WELL below chance on the low-overlap bucket (0.157/0.177 vs 0.351), reproducing the paper's failure mode on ecological gold; doppelganger pull 0.026 vs 0.049 chance for structural, ~3x chance for lexical systems.
DECIDED: track 1 doppelganger = shares object or receptacle, different task type. Design note v1 committed (docs/design/benchmark-design.md).
LEARNED: structure-then-BM25 rerank HURTS on this track (MRR 0.488 vs 0.660); the Oct 19 two-stage hypothesis is falsified here, possibly track-dependent.
BLOCKED: nothing.
NEXT: production embedder + incumbent (Mem0 or LangMem) baselines; SWE track design (query-by-pattern premise); then results writeup.
SCOPE FLAG: none.

## Nov 23: pivot: SWE is the benchmark, ALFWorld is evidence only
DONE: checkpoint doc reviewed; clarifying questions surfaced that the only passing benchmark track is off-domain.
DECIDED (Nabira): ALFWorld track 1 stands as proof the mechanism works but stops being "the benchmark"; no further ALFWorld work until the SWE track has a verdict. Gold remains outcome-agnostic. The SWE relevance definition will be label-free: task labels (same bug, same bug family) are dead by evidence.
NEXT: nebius adapter + neighbor-predictivity probe: do a run's structural neighbors predict its outcome and exit status above chance, beyond what run length alone predicts, and beyond what lexical neighbors predict?
SCOPE FLAG: none.

## Dec 4: SWE probe passed; track 2 becomes the benchmark
DONE: SWE-agent adapter (11 ACI verbs + shell fallthrough, spacing artifact normalized); neighbor-predictivity probe on 10k nebius runs: structural kNN AUC 0.688 (k=10) vs length-only 0.465 vs lexical TF-IDF 0.500; exit-status acc 0.788 vs length 0.832 vs majority 0.680.
DECIDED (Nabira): SWE track relevance = retrieved runs are informative about how the query ends; grader-only use of outcome; retriever is blind to it. Track 2 (SWE) is primary; track 1 (ALFWorld) is mechanism evidence.
LEARNED: length predicts termination mechanism (exit status) but not success; structure predicts success; words predict neither.
NEXT: run track 2 with BM25/MiniLM/length/random; then production embedder + incumbent memory system on both tracks; then writeup.
SCOPE FLAG: none.

## Dec 5: embedding baselines read the whole trajectory
DONE: chunked MiniLM, chunked bge-base, and long-context nomic (8k) added to both tracks; subsample fairness rule enforced; openai_small only with explicit key and a $5 cap.
RESULT: track 1 (headline: low-overlap MRR): structural 0.709 vs best embedder 0.177 (truncated MiniLM; chunked MiniLM 0.146, chunked bge 0.157 — chunking made it worse). Track 2 (headline: AUC k=10): structural 0.688 vs best embedder 0.518 (minilm_chunked; bge_chunked 0.501, CI straddling chance, after 87 min of embedding); chunking raised repo pull (0.170 -> 0.303) more than outcome signal. nomic_long skipped (remote code incompatible with installed transformers 5); openai_small skipped (no key, no spend).
DECIDED: nothing new; the relevance definitions stand.
NEXT: incumbent memory system (Mem0 or LangMem) baseline; then writeup.
SCOPE FLAG: none.

## Dec 6: production embedder and incumbent baselines
DONE: text-embedding-3-small on full sets; Mem0 (as shipped, OpenAI defaults) on all of track 1 and a 1,000-run track-2 subsample under the fairness rule. Spend: ~$13 total — $1.94 embeddings (the $0.97 stage billed twice across a crash), $1.63 measured on the final run, ~$9.7 reconstructed at measured per-call rates for the 1,186 Mem0 adds paid by two killed runs; every stage estimate printed first and stayed under the $15 cap, but gpt-5-mini reasoning tokens ran ~7x the estimated output tokens.
RESULT: track 1 (headline, low-overlap MRR): structural 0.709 vs openai_small 0.142 and Mem0 0.279, both below chance 0.351 (overall MRR: structural 0.660, Mem0 0.355, openai_small 0.180, chance 0.325). Track 2 (headline, outcome AUC k=10): structural 0.688 vs openai_small 0.558 on the full 10,000; on the 1,000-run fairness subsample structural 0.676 vs Mem0 0.595 and openai_small 0.642. Exit-status acc: structural 0.788 vs openai_small 0.663 (full); 0.740 vs Mem0 0.652 (subsample). Repo pull: structural 0.026 vs openai_small 0.257 (full); 0.014 vs Mem0 0.154 (subsample). Mem0 memories per run: track 1 min 2, median 8, mean 8.8, max 23, 0 runs with zero; track 2 min 0, median 5, mean 5.1, max 18, 18 runs with zero.
DECIDED: nothing new.
NEXT: results writeup; benchmark name goes public with it; then M3.
SCOPE FLAG: none.

## Dec 25: held-out split, visual pairs, and the metric control that fired
DONE: held-out-repo eval (23d959d): structural AUC 0.688 -> 0.683 with no same-repo candidates allowed, openai_small 0.558 -> 0.533, others at chance; structure's signal is not repo lookalikes. Visual pairs extracted (1,154 WIN / 849 LOSS of 10,000, top-1 head-to-head). Public-readiness check written. Shallow-feature control (34d8db1): logistic on 12 cheap per-run features reaches AUC 0.734 [0.723, 0.745]; unsupervised shallow kNN 0.716; structural kNN 0.688. The control fired.
DECIDED (Nabira, after raising the concern herself): outcome AUC is demoted to a diagnostic. The coding track has no headline metric until it has an answer key. Build-in-public post on hold until then.
LEARNED: outcome-informativeness is carried mostly by run-shape statistics, not structural similarity; a metric must be controlled against cheap features before it is trusted.
NEXT: TREC-style pooled relevance judgments on the coding track (rubric draft in docs/design/relevance-rubric-draft.md): 20-30 pair pilot (LLM judge vs owner), then full pool, then MRR/nDCG@5 per system. Timing per owner's other priorities. Writeup reports the control as a finding.
SCOPE FLAG: none.

## Dec 27: reproducibility pass
DONE: MIT LICENSE added; neighbor tie-breaking made deterministic (round to 9 decimals, lowest index); both tracks re-run from caches; four rows moved by at most 0.01 (headline track-2 structural AUC 0.688 -> 0.686); results files regenerated so every published number reproduces across processes.
DECIDED: published numbers must reproduce under a fixed seed regardless of PYTHONHASHSEED; prior values stay in git history.
NEXT: step-2 pilot (pooled relevance judgments) when the owner has an hour; writeup draft in parallel.
SCOPE FLAG: none.

## Dec 28: relevance pilot: human labels work, LLM judge does not yet
DONE: 88-pair pool built (6 queries, top-5 from structural/bm25/openai_small; Mem0 rankings lost with its temp store). Owner judged 30 under rubric v1 (27 ones), regraded under rubric v2 (four explicit axes) to 8/14/8, plus 15 fresh pairs (5/3/7). LLM judge (gpt-4o-mini) self-consistency 0.93-0.97 but owner agreement fell under v2 (exact 0.37 regraded, 0.33 fresh); scope axis agreement 0.47 is the cause; the judge over-scores and misses clean 2s (P07, P16). Per-system means over 45 pairs: 1.00 / 1.10 / 1.09, no separation at this n. Spend: under $0.05.
DECIDED: rubric v3 must define scope mechanically (distinct repo files edited: 1 vs 2+) and fix the 40-command window before any full-pool labeling. LLM judge not trusted for the full pool as is.
OPEN: whether a programmatic rubric (axes computed from raw commands, validated against the 45 human labels) is an acceptable answer key; whether "same tactic" is the relevance level Precedent should be judged on.
NEXT: design discussion (owner + technical bot) on the open questions; then rubric v3 re-pilot or programmatic axes; full pool; then MRR/nDCG per system.
SCOPE FLAG: none.

## Jan 2: direction change: downstream success decides similarity
DECIDED (owner): coding-track answer-key work stopped (cheap LLM judges failed the held-out bar; owner's own rubrics v1/v2 agreed at only 0.57; "same kind of work" is not well-defined for coding runs). Human-only key parked. Writeup paused. No frontier-judge or binary-collapse run (binary on gpt-5.4-mini TEST was 12/19, equal to always-not-2). New definition: a good match is one that helps an agent succeed; a small ALFWorld agent test over pre-fixed methods (no retrieval, random, BM25, structural, shallow counts, category profile) will decide, designed only after two $0 diagnostics.
NEXT: (1) ALFWorld shallow control: does the 3.4x recall@1 survive verb-count baselines; (2) same-task outcome test on track 2: does structural similarity treat same-task failures as unrelated.
SCOPE FLAG: none.
