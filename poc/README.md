# Knowledge Graph PoC

> "The golden example is feature flags being added to the system. Then a
> generic observation database that can be mined for other maintenance
> ideas that generate additional work items."

Two halves, one graph:

1. **Golden / structured path** — feature flags sync in deterministically:
   one entity per knob keyed by its existing unique ID, removal work items
   created by rule. No judge, no dedup problem.
2. **Generic / fuzzy path** — agents drop observations into a generic
   observation database during daily work. The offline **mining sweep**
   dedupes, links, clusters, and judges them, extracting additional
   maintenance work items (deprecated fields, dead tables, …).

Full reasoning: [`../docs/DESIGN.md`](../docs/DESIGN.md). Embedding
evidence: [`../constellation-lab/RESULTS.md`](../constellation-lab/RESULTS.md)
— embeddings find the topic cluster (Recall@10 ~100%) but the opposite
recommendation usually outranks the true duplicate, so embeddings are the
candidate generator and an LLM judge is the dedup decider.

## Data model in one paragraph

**Entities** are durable things with identity (knob, service, schema
field). **Observations** are immutable, append-only claims about them,
with author and provenance — duplicates happen here. **Work items** are
derived, disposable units of actionable work with a lifecycle
(proposed → ready → claimed → done / blocked / abandoned) and structured
preconditions (`not_before`, `depends_on`, `observation_condition`).
**Edges** are typed assertions with provenance and confidence
(6 core types code branches on — `about`, `justifies`, `duplicates`,
`contradicts`, `depends_on`, `affects` — plus free-form descriptive
types agents invent, e.g. `owned_by`, `part_of`) — a wrong merge is a
deletable edge, never destroyed data.

## Run the demo

```sh
cd poc
python3 demo.py                          # local-model judge (default)
python3 demo.py --judge stub --model hash  # plumbing only, no downloads
open graph.html                                          # before/after UI
```

Install dependencies first (`pip install -r ../requirements.txt` from
the repo root). The default judge talks to any OpenAI-compatible
endpoint (Ollama / llama.cpp / vLLM locally, or a cheap remote model);
configure with `CERES_LLM_BASE_URL` / `CERES_LLM_MODEL`. Embedding
weights download on first use and are cached locally.

Stages: seed phase A (flag sync ×2 to prove idempotence, entities,
44 observations) → snapshot *before* → mining sweep 1 (a local model judges
candidate pairs; duplicates merged, contradictions flagged, entity
duplicates caught, field-removal work derived **blocked**, permanent-knob
work abandoned) → phase B (billing migrates; clock fast-forwards to
2027-01-15) → sweep 2 (preconditions flip blocked → ready) → claim +
complete the field removal with a resolution observation → sweep 3
(idempotence check: zero new decisions) → snapshot *after*, `graph.html`,
`results.json`, judge scorecard vs `ground_truth.json` (kept outside the
DB; scoring only).

Individual commands:

```sh
PY=python3
$PY kg.py stats
$PY kg.py query-entity knob:JK-1002
$PY kg.py query-text "deprecated field still read by billing"
$PY kg.py search legacy_status_code     # hybrid: embeddings + BM25 (RRF)
$PY kg.py query-entity knob:JK-1002 --as-of 2026-12-06   # temporal view
$PY kg.py resolve-contradiction --winner obs:a --loser obs:b --by human
$PY kg.py observe obs:new-1 "some observation" --author my-bot --about knob:JK-1001
$PY kg.py sync-flags                 # structured ingestion (idempotent)
$PY kg.py sweep --judge local      # mining sweep
$PY kg.py claim work:remove-JK-1001 --by my-bot
$PY kg.py complete work:remove-JK-1001
```

Embedding model and judge are both pluggable: `--model <hf-id>` on
`kg.py`/`demo.py`, `--judge local|stub` (stub is a lexical fallback
that proves plumbing, not judge quality).

## Seed scenario

- **Golden path:** 12 knobs in `flags.json` sync in as entities +
  removal work. JK-1001 ready (rollout done Oct, +30d passed); JK-1003
  blocked until 2027-01-09 (wait-30-days); JK-1004 blocked (still
  ramping); JK-1005 blocked on the billing-API migration work item
  (`depends_on`); JK-1007 registry-permanent (no work item); JK-1002
  gets a work item from sync, then an agent observation determines it is
  a permanent kill switch — sweep abandons the work with the reason
  recorded as an edge.
- **Fuzzy path:** 44 observations from ~12 fictional bots, including the
  deprecated-field story (`UserProfile.legacy_user_id`: duplicate pair,
  keep-for-audit contradiction, work derived blocked → billing migrates
  → ready → claimed → done), a second deprecated field, cache-TTL
  raise-vs-lower contradiction, dead table, legacy endpoint, obsolete
  job, and cross-topic lookalikes sharing vocabulary (cache/timeout/
  migration).
- **Entity duplicates:** `schema-field:legacyUserId` vs
  `field:UserProfile.legacy_user_id`, and `service:billing` vs
  `service:billing-service`, for the sweep to catch via `duplicates`.

## Results

Reference run (2026-12-24): `demo.py --judge local`, embeddings
MiniLM-L6-v2, judge a local model. Full machine-readable output in
`results.json`.

**Judge scorecard** (against seed ground truth; 126 judge pairs total,
0 parse failures, median latency 5.76 s/call, mean 6.2 s):

| Verdict | TP | FP | FN | Precision | Recall |
|---|---|---|---|---|---|
| duplicate | 8 | 2 | 0 | 0.80 | 1.00 |
| contradicts | 9 | 3 | 0 | 0.75 | 1.00 |
| entity duplicate | 2 | 0 | 0 | 1.00 | 1.00 |

Candidate-generation recall for duplicates: 8/8 — every true duplicate
pair reached the judge. On labeled pairs the judge never confused the
classes (duplicate→duplicate 8/8, contradicts→contradicts 9/9); all
errors were over-flagging unlabeled pairs: 2 extra duplicate merges
(`export-2`/`export-3`, `field-2`/`field-6`) and 3 extra contradiction
flags (incl. cross-topic `avatar-3`/`endpoint-2`). That is the safe
direction for a sweep whose merges are reviewable, but it means
precision, not recall, is what a production version must watch.

**Lifecycle walkthrough** (all confirmed in the run): flag sync is
idempotent (second sync creates 0 entities / 0 work); sweep 1 merged
the duplicate observations, flagged the contradictions, linked both
entity duplicates via `duplicates`, derived removal work for the two
deprecated fields as *blocked*, and abandoned the permanent knob's
removal work; sweep 2 (later date, billing migration done) moved the
wait-30-days, migration-blocked, and legacy-field work to *ready*
(the last via its observation condition being satisfied); the field
work was then claimed and completed. Final state: 26 entities, 46
observations, 14 work items (6 ready, 5 blocked, 2 done, 1 abandoned),
188 edges. Total wall time 795 s, almost all of it judge calls in
sweep 1 (113 calls, 690 s); re-sweeps are cheap because verdicts are
cached by pair hash (sweep 2: 7 calls; sweep 3: 6 calls).

## Adopted features (built 2026-12-24)

Two of the three features adopted from Mem0/Zep-Graphiti are implemented
(entity summaries were explicitly deferred by — "no need to build
the summaries" — and remain documented post-v1 in DESIGN.md):

- **Temporal validity.** Edges and observations carry
  `valid_from`/`valid_until`. Contradictions invalidate rather than
  delete: `resolve-contradiction --winner … --loser …` closes the
  loser's validity window, abandons open work justified by the loser
  (reason edge recorded), and unblocks winner-justified work. Work
  justified by an observation under a live contradiction blocks via a
  `contradiction` precondition. `query-entity --as-of <date>` shows what
  was believed then.
- **Hybrid search.** `search <text>` fuses embedding similarity with
  BM25 keyword ranking (SQLite FTS5, identifiers as single tokens;
  pure-Python BM25 fallback) via reciprocal rank fusion, returning
  per-signal ranks. Exact identifiers rank first, paraphrases surface,
  identifier lookalikes are demoted. Read-path only; the FTS index is
  derived and rebuildable.

`demo.py` runs deterministic feature checks for both (isolated DB,
stub judge) and asserts them, plus a main-graph hybrid search and
contradiction resolution. Default embedding model is now BGE-M3 (the
chosen model; 8192-token window covers the 500-word cap).

## Design decisions

- **SQLite, one file.** Embeddings as float32 blobs, cosine in numpy.
  PoC scale; production would use pgvector/ANN (see DESIGN.md).
- **Judge verdicts cached by pair hash** (texts + judge name): re-sweeps
  are free and idempotent; changing the judge re-judges.
- **Canonical duplicate = earliest observation.** Deterministic, boring,
  explainable.
- **Structured entities are never fuzzy-merged.** Identity from a
  structured source is authoritative; `duplicates` only applies where at
  least one side is agent-discovered.
- **Work derivation is one explicit rule** (deprecated field → removal
  work blocked on the consuming service's migration), not a general
  miner. It proves the shape; a real system would have a rule registry
  and/or judge-proposed work with human/agent approval.
- **Precondition satisfaction is keyword-grade** for
  `observation_condition` (PoC). Production: structured condition
  predicates evaluated against entity state, or judge-verified.

## Limitations

Synthetic seed authored by the same author as the evaluation; one-sentence
observations; single-writer; no auth; judge prompt untuned; timings
single-run. Absolute judge numbers will move on real observations — the
pipeline shape and the duplicate-vs-opposite behavior are the findings.

Verification run 2026-12-24 (local machine, BGE-M3 embeddings, stub judge —
plumbing/feature verification, not judge quality): all 13 demo feature
checks pass; lifecycle unchanged (sync idempotent, field work
blocked → ready → done, permanent knob abandoned, wait-30 and
migration-blocked ready in sweep 2, sweep 3 zero decisions).
Hybrid identifier case, search `legacy_status_code` over observations:
exact-identifier obs fused #1 (embedding #1 @0.761, BM25 #1);
`legacy_region_code` lookalike embedding #2 @0.665 but no BM25 match,
fused #2; paraphrase without the identifier embedding #3 @0.493,
fused #3 — surfaces, though the lookalike's embedding rank keeps it
ahead of the paraphrase under plain RRF.

## Test suite, pipeline scripts, planted codebase (2026-12-24)

- `tests/test_suite.py` — 9 deterministic tests, one command:
  `python3 poc/tests/test_suite.py` (hash embedder + stub judge/miner).
- `scripts/` — numbered pipeline steps (01-sync-flags → 02-explore →
  03-sweep → 04-triage → 05-mine → 06-work → 07-search), each
  `--help`, chained by `scripts/run-all.py`. Two-tier work generation
  in `miner.py`: cheap triage flips a `worth_mining` bit; stronger
  miner proposes work with justification + preconditions.
- `testcodebase/` — planted-issue codebase; local-model explorers/sweep/
  miner/working-agent end-to-end results in `TESTCODEBASE.md`
  (miner cut 9 work items, 8/9 on-target; working agent completed
  JK-2005 removal, tests pass).
