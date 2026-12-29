# End-to-end test on a planted-issue codebase (2026-12-24)

## Rule: full simulation on every change (2026-12-25)

Every change to Ceres — schema, edge vocabulary, sweep/miner/judge
logic, prompts — requires a full end-to-end simulation run before it
counts as tested: the local model filling **all** model roles
(explorer, sweep judge, triage bit-flip, miner, working agent) over
this planted test codebase, scored against `GROUND_TRUTH.md`, with a
second sweep for idempotence and an edge-type census. Unit tests +
stub demo are necessary but **not sufficient**. (Origin: the Dec 25
edge-vocabulary reduction initially shipped with the local model e2e
skipped; this rule closes that gap.) Record each run dated below
with scores vs ground truth and vs the previous run. The 2026-12-25
run at the end of this file is the first under the rule.

"Can we test our demo on an actual codebase... script local
to act as the explorer agent, working agent, etc." Then: comprehensive
test suite, two-tier work generation (cheap triage bit-flip + stronger
miner), clear numbered scripts, and the acceptance criterion: ingest
the knowledge, miner finds maintenance work and cuts a work item,
end to end.

## What exists now

- `poc/testcodebase/` — small multi-service Python codebase (checkout,
  billing, reporting, flags, schema, docs) with planted ground truth
  in `GROUND_TRUTH.md` (never shown to agents): 5 flags (ready /
  permanent / wait-30-days / ramping / ready), two deprecated fields,
  an identifier trap (`legacy_region_code`, active), dead code,
  duplicated utility, two planted contradictions (JK-2001 permanent
  vs remove; `legacy_status_code` drop vs keep-for-audit).
- `poc/scripts/` — numbered, individually runnable pipeline steps,
  each `--help`: `01-sync-flags`, `02-explore`, `03-sweep`,
  `04-triage`, `05-mine`, `06-work`, `07-search`, chained by
  `run-all.py`. The integration test drives these same scripts.
- `poc/miner.py` — two-tier work generation: cheap triage flips a
  `worth_mining` bit per entity (keyword heuristic or local model yes/no);
  stronger miner (local model rich prompt in PoC, small/cheap remote interface
  at work) proposes work with justification edges + preconditions.
  Miner proposes only; never ready directly from the fuzzy lane.
- `poc/tests/test_suite.py` — 9 deterministic tests (hash embedder,
  stub judge/miner): sync states+idempotence, word cap, intake,
  derivation blocked→ready, sweep idempotence, temporal resolution +
  as-of, hybrid-search identifier case, triage+mine, lifecycle.
  One command: `python3 poc/tests/test_suite.py`. `demo.py` unchanged
  alongside.

## Run it (mini)

```sh
cd ~/knowledge-graph-exploration
constellation-lab/.venv/bin/python poc/tests/test_suite.py   # unit suite
constellation-lab/.venv/bin/python poc/scripts/run-all.py    # end to end
# or step by step:
PY=constellation-lab/.venv/bin/python
$PY poc/scripts/01-sync-flags.py
$PY poc/scripts/02-explore.py --agent explorer-a \
  --files schema/schema.py,services/billing.py,services/checkout.py
$PY poc/scripts/02-explore.py --agent explorer-b \
  --files services/reporting.py,services/checkout.py,docs/flags.md,docs/audit.md,services/legacy_export.py
$PY poc/scripts/03-sweep.py
$PY poc/scripts/04-triage.py
$PY poc/scripts/05-mine.py
$PY poc/scripts/03-sweep.py
$PY poc/scripts/06-work.py
$PY poc/scripts/07-search.py legacy_status_code
```

## Results (mini, 2026-12-24, BGE-M3 + local model, ~8.5 min wall)

**Ingest.** Sync: 5 entities, 4 work items (JK-2002 permanent → none;
JK-2001/JK-2005 ready; JK-2003 blocked to 2027-01-09; JK-2004
blocked ramping); re-sync 0/0 idempotent. Explorers wrote 11
observations (A:5, B:6), hybrid-searching before each write (top hits
were the overlapping twin observations / exact work items, BM25
rank 1). All planted issues were found by at least one explorer:
both deprecated fields, audit-keep claim, JK-2001 permanent + remove
claims, dead module, duplicated `format_currency`. The
`legacy_region_code` trap was **not** called deprecated.

**Sweep.** 43 judge calls, 0 parse failures, 321 s. Flagged the
JK-2001 contradiction (a-5 ↔ b-1, sim 0.84, conf 0.9). Derived
field-removal work for both deprecated fields. **No duplicate merges**
— the overlapping twins (a-5/b-2, a-1/b-3) were judged `related`, not
`duplicate`, because each explorer bundled extra context into its
claim. Entity merge untested in practice: both explorers used
aligned IDs. Audit contradiction was captured inside a single
observation (b-3) rather than as two opposing claims, so no
contradicts edge for the field — the miner still blocked on it.

**Triage.** 8/8 entities with observations flagged worth mining
(keyword tier; every observed entity genuinely had a signal).

**Miner — 9 work items cut.** Verbatim titles/status/blocked reasons:

1. `work:mined-remove-jk-2001-flag-from-checkout-total` [blocked] —
   "Remove JK-2001 flag from checkout_total"; blocked: "Observations
   disagree about removal: explorer-a-5 and explorer-b-1 state
   JK-2001 is a permanent emergency kill switch that must not be
   removed, while docs/flags.md cited in explorer-b-1 states it has
   no operational purpose and should be removed."
2. `work:mined-remove-jk-2003-search-ranking-v2-flag` [blocked] —
   30-day waiting period not elapsed.
3. `work:mined-remove-email-digest-weekly-flag-jk-2005` [proposed].
4. `work:mined-remove-deprecated-orders-legacy-status-code-field`
   [blocked] — audit contradiction + reporting still reads it.
5. `work:mined-remove-deprecated-field-user-profile-legacy-user-id`
   [blocked] — still read by billing pending migration.
6. `work:mined-migrate-invoice-for-from-legacy-user-id-to-account-id`
   [proposed] — the unblocking migration, correctly identified.
7. `work:mined-identify-replacement-for-legacy-region-code-in-invoice-for`
   [proposed] — **false positive**: the trap field is active; miner
   invented a replacement hunt from a passing mention.
8. `work:mined-deduplicate-format-currency-into-a-shared-implementation`
   [proposed].
9. `work:mined-remove-dead-module-services-legacy-export` [proposed].

Miner precision vs planted truth: 8/9 on-target (one false positive,
the trap); recall: every planted maintenance issue got a work item.
Duplicates vs existing work: miner re-proposed JK-2003/JK-2005/field
removals that structured sync / sweep rules had already cut — no
proposal-vs-existing-work dedup yet (documented in DESIGN.md).

**Second sweep** (0 judge calls, cache): blocked the mined JK-2001
item on the live contradiction — then **abandoned** it (and earlier
the structured JK-2001 item) via the permanent-determination rule,
despite the contradiction being unresolved. Finding: abandon-on-
permanent should not fire while a contradicts edge is live; that is
exactly the resolution-policy gap. Proposed items with no
preconditions flipped to ready.

**Working agent.** Claimed `work:remove-JK-2005`, removed the flag
check + FLAGS entry in `services/flags.py` (copy under
`results/codebase-after/`, diff in `results/working-agent.diff`),
4/4 tests pass, wrote resolution observation, completed the work.

**Search.** `legacy_status_code`: rule-derived work item #1
(emb 1/BM25 1), entity #2, both explorer observations next,
mined work item #5 — exact identifier dominates, as designed.

local model server shut down after; verified no listener. Unrelated services untouched.

## Honest limitations

- One run, one small model, synthetic codebase authored by the same
  author as the evaluation. Explorer recall was perfect here partly
  because planted issues are comment-signposted, as real legacy code
  often is — and often isn't.
- Duplicate detection got zero merges on natural explorer output:
  claims bundle context, so twins are `related`. Atomicity discipline
  in explorer prompts (or claim-splitting) is the lever.
- Abandon-on-permanent vs live contradiction (above) is a real
  policy bug the test surfaced.
- Miner duplicate proposals vs sync/rule work need dedup.
- Sweep judge time dominates (321 s for 43 pairs ≈ 7.5 s/pair);
  a cheap remote judge changes this economics entirely.

## Re-run with work dedup + policy fix (mini, 2026-12-24 late)

Work-item dedup (exact identity key + fuzzy search/judge, miner
prevention + sweep lane) and the abandon-on-permanent policy fix
built in; suite now 14 tests. Full pipeline re-run (BGE-M3 +
local model, ~13.7 min; sweep judge calls 49 + 24, 0 parse failures):

- **Miner: 9 proposals, 3 created, 6 merged into existing work.**
  Exact merges: JK-2001, JK-2003, JK-2005 flag removals into
  structured-sync work; both deprecated-field removals into
  rule-derived work. Fuzzy merge: "Migrate billing invoice_for from
  legacy identifiers to account_id and region" into the just-created
  billing migration (judge conf 0.85). Created: billing migration,
  `format_currency` dedup, dead-module removal. No duplicate work
  items in the final list; no trap false positive this run
  (precision 9/9 proposals on-target, recall complete).
- **JK-2001 stays blocked.** Sweep 1 flagged the contradiction and
  blocked the structured removal work on it; abandon-on-permanent
  did not fire in either sweep despite the permanent claim.
  Final status blocked with contradiction preconditions.
- **Final work list (9):** blocked — JK-2001, JK-2003, JK-2004,
  `orders.legacy_status_code`, `user_profile.legacy_user_id`;
  ready — billing migration, `format_currency` dedup, dead module;
  done — JK-2005 (working agent, tests pass).
- Sweep work-dedup lane judged 24 pairs in sweep 2, zero merges
  needed (miner prevention had already caught them) — the cure
  lane's cost is judge calls; verdict caching makes re-runs cheap.

local model shut down after; verified no listener/process. Unrelated services untouched.

## Full simulation run (mini, 2026-12-25, first under the rule)

local model in **all** model roles against the new 6-edge vocabulary
(about / justifies / duplicates / contradicts / depends_on /
affects + free-form descriptive). Structured sync is deterministic
by design (golden path, not a model role). BGE-M3 embeddings,
offline cache. Note: `run-all.py` defaults triage to the heuristic
classifier, so steps ran individually with
`04-triage.py --classifier local`. Log:
`results/run-2026-12-25.log`; DB `results/test.db`.

**Attempt 1 surfaced three deterministic bugs** (all fixed + regression
tests, suite 30 → 33, then the full sim re-ran fresh):

1. **Triage crash**: `LocalModelTriage` asked with `max_tokens=10`;
   reasoning ate the budget, content came back `None`, `.strip()`
   crashed. Fix: 512 tokens, empty/unparseable answer defaults to
   worth-mining (high recall), `local_ask` None-guarded.
2. **R1 negation**: rule derivation created removal work for the
   trap field `legacy_region_code` from an observation saying
   "explicitly **not** deprecated". Fix: skip when every deprecation
   mention is negated.
3. **Abandon-on-permanent vs bundled claims**: both explorers bundled
   both sides of the JK-2001 contradiction into single observations,
   so the judge (defensibly) called the pair `related`, no
   `contradicts` edge existed, and abandon fired on a disputed
   permanence claim. Fix: a live textual removal assertion about the
   entity defers abandon and blocks the work, edge or no edge. (A
   first version of the fix wrote a precondition shape the evaluator
   couldn't read — caught by sweep 2 of attempt 2, fixed, second-sweep
   regression added.)

**Attempt 2 (the scored run), ~10 min wall:**

- **Sync** (deterministic): 5 entities, 4 work; re-sync 0/0.
- **Explorers**: 12 observations (6+6), every planted issue found,
  trap field explicitly called not-deprecated, both contradictions
  captured (bundled into single observations — atomicity finding).
- **Sweep judge**: 51 calls, 0 parse failures, 376 s. Zero duplicate
  merges, zero `contradicts` edges (bundled claims again). Derived
  both field removals, **no trap work** (fix 2 verified live).
  JK-2001 abandon **deferred**, work blocked (fix 3 verified live).
- **Triage (local model bit-flip)**: 6/9 flagged. Correct skips: trap
  field, JK-2003 (wait-30). Miss: `legacy_status_code` skipped, so
  the miner never attached its audit/reader blocking reason — its
  removal work ended **ready** instead of blocked. Triage recall is
  load-bearing; heuristic tier flagged 8/8 on Dec 24.
- **Miner**: 6 proposals → 3 created (billing migration,
  format_currency dedup, dead module), 3 exact-merged (JK-2001,
  JK-2005, legacy_user_id — miner's blocked reasons carried over).
  Precision 6/6 on-target with one blemish: the billing migration
  title says migrate off `legacy_region_code` too (active field).
  Recall: every planted issue has work; fewer proposals than Dec 24
  (9 → 6) because triage gated two entities out.
- **Sweep 2**: 0 judge calls (cache), proposed → ready flips,
  JK-2001 stays blocked. **Sweep 3** (post-work): 6 calls judging
  the resolution observation's pairs, no new actions — idempotent.
- **Working agent**: claimed `work:remove-JK-2005`, removed flag +
  digest branch in `services/flags.py`, 4/4 codebase tests pass,
  resolution observation written, work done.
- **Search** `legacy_status_code`: work item #1, entity #2,
  observations #3–4 (emb/BM25 ranks 1–4) — identifier dominates.
- **Edge census**: about 21, justifies 9, related 17 (descriptive).
  Zero legacy types (same_as/resolved_by/unblocks/supersedes).
  contradicts/duplicates/depends_on/affects: 0 this run — the
  vocabulary is exercised unevenly by this codebase; `affects`
  appeared in attempt 1 (abandon) and is unit-tested.
- **Descriptive edges**: no natural assertion point in the pipeline;
  explicit check against the run DB (assert `part_of`, edge search,
  snapshot) passed, check edge removed after.

**Final work list (9)**: blocked — JK-2001, JK-2003, JK-2004,
`user_profile.legacy_user_id`; ready — billing migration,
format_currency dedup, dead module, `orders.legacy_status_code`
(should be blocked — triage miss above); done — JK-2005.

**Vs Dec 24**: miner precision 9/9 → 6/6 (one title blemish),
proposals 9 → 6 (triage gating), JK-2001 blocked both runs (Dec 24
via contradicts edge, Dec 25 via textual-dispute guard), trap clean
both runs after fix, working agent identical success. New findings:
triage recall gates miner recall; explorer claim-bundling defeats
contradiction edges (atomicity lever, G4); keyword rules need
negation/dispute guards.

local model shut down after; verified no listener/process. Unrelated services untouched. Not pushed to GitHub (separate approval).

## 2026-12-28 — 90-day longitudinal sim + full simulation

Standing rules added (2026-12-28): all Ceres testing includes
the local agents (local model) in the loop — stub runs are inner-loop
only; always upload finished iterations to GitHub via the scrubbed
public tree and verify remote head. Recorded in `docs/SIMULATION.md`.

**Longitudinal sim** (`poc/longitudinal_sim.py`, one DB, 90 simulated
days, evolving codebase; details in `docs/SIMULATION.md`):

- Baseline (stub, pre-fix): **11/24, 95 model calls**. Stale docs
  resurrected removal work; reintroduction created no fresh work;
  claim guards absent; registry changes ignored (G1); trap mined.
- Stub after fixes: **27/27, 22 calls**; paraphrase variant 27/27.
- local model + BGE-M3 attempt 1: **21/27, 59 calls** — temporal
  progression judged `contradicts` blocked cleanup; unparseable pair
  burned a call per sweep. Fixed: temporal supersession, dated
  judge prompts, bounded parse-failure retry.
- Attempt 2: **24/27, 55 calls** — remove-vs-keep contradiction
  suppressed by prompt. Fixed: textual normative-dispute block,
  textual resolution path.
- Attempts 3–4: **27/27, 55 calls** (judge 40, triage 7, miner 8); attempt 4 on final code after full-sim fix.
  No-change cycle and repeat sweep: 0 model calls.
- Unit suite 33 → 43 tests. G1/G2(identifier lane)/G3/G5/G10
  implemented; G6 partial (per-pair fail-soft + bounded retry).

**Full existing simulation** (local model all roles, planted codebase,
run-all pipeline on a copy, mini):

- Attempt 1: sync 5 entities/4 work, re-sync 0/0; explorers 12 obs;
  sweep judge 49 calls, 0 parse failures, 368 s; derived both field
  removals, no trap work; JK-2001 blocked (abandon deferred);
  `legacy_status_code` blocked via textual keep-claim (Dec 25 triage
  miss fixed); triage flagged 5/8 entities listed; miner 6 proposals
  → 3 created, 3 exact-merged; sweep 2 judge 9 calls (1 parse
  failure, bounded-retry recorded); working agent completed
  JK-2005, codebase tests 4/4; search `legacy_status_code` work #1,
  entity #2. Edge census: about 22, justifies 9, duplicates 2,
  related 13; zero legacy types. Sweep 3: 9 judge calls judging the
  resolution observation, one `observation_linked` decision, no
  work changes.
- Blemish: `legacy_user_id` removal ended **ready** while billing
  still read it — derivation only blocked when the reader was a
  linked service entity, and the miner proposed the migration as
  separate ready work with no blocked reason. Fix: derivation
  blocks on textual reader markers ("still read", "pending
  migration", …) with a migration precondition.
- Attempt 2 (final code): sync 5/4, re-sync 0/0; explorers 12 obs;
  sweep judge 49 calls, 0 parse failures, 365 s; triage flagged
  JK-2001, both fields, billing + legacy_export modules (skipped
  JK-2003/JK-2005/checkout); miner 6 proposals → 3 created
  (billing migration, format_currency dedup, dead module),
  3 exact-merged; sweep 2 judge 9 calls (1 parse failure);
  working agent completed JK-2005, tests 4/4. Final work (9):
  blocked — JK-2001, JK-2003, JK-2004, `legacy_status_code`,
  `legacy_user_id` (attempt-1 blemish fixed); ready — billing
  migration, format dedup, dead module; done — JK-2005. No trap
  work. Edge census: about 22, justifies 9, duplicates 2,
  related 13; zero legacy types. Sweep 3 (idempotence): 9 judge
  calls on the resolution observation's pairs, one
  `observation_linked`, no work changes. local model shut down,
  verified no listener after each run.

## 2026-12-29 — G4 claim splitting + G2 fuzzy linking (local-model complete)

Iteration: sweep-time decomposition of bundled observations into
atomic child claims (G4), judge-confirmed fuzzy entity linking (G2
completion), entity-link partition in observation dedup,
family-aware contradiction resolution.

- Longitudinal harness extended to 33 checkpoints (bundled-claim arc
  days 2-9). **Baseline pre-fix stub: 28/33, 32 calls** — twin bundle
  whole-merged with unique claim lost, bundled contradiction produced
  zero edges, fuzzy claim unlinked, resolution killed the factual
  sibling. **After fix stub: 33/33 canonical (57 calls: judge 21,
  splitter 16, triage 10, miner 10), 33/33 paraphrase (53 calls).**
  Unit suite 43 -> 51 tests. Reports in
  `poc/longitudinal-results/{baseline-,stub-,stub-paraphrase-}2026-12-29.md`.
- Findings while iterating (stub): templated deprecated claims about
  *different* fields merged as duplicates (entity links must
  partition dedup — now enforced); temporal supersession swallowed a
  claim-level contradicts verdict because "should not be removed"
  contains the state-change marker "removed" (normative later claims
  now excluded); family resolution initially left a normative
  sibling blocking work after resolution.
- **Local model longitudinal attempt 1: 29/33, 194 calls** (judge 158,
  splitter 16, triage 9, miner 11). Four failures, all fixed with
  regression tests (suite 51 -> 55): (1) sibling claims split from
  one bundle were judged against each other — day-60 "deprecated
  again" child "contradicted" its own "reintroduced" sibling and
  the contradiction precondition blocked fresh work past migration
  (days 75/80); siblings now never pair. (2) Normative keep claim
  duplicate-merged into a factual claim (day 12); normative-vs-
  factual duplicate verdicts now downgrade to related. (3)
  Historical search crowded split parents out of top-k (day 30);
  historical search now returns observations as written (parents).
  (4) Day-9 factual sibling merged as duplicate into a still-active
  canonical — fact preserved; checkpoint now counts that as
  surviving. Economics: shortlist floor 0.35 paid 158 judge calls
  for 26 actionable verdicts; floor calibrated to 0.6 for semantic
  embedders (all duplicate sims >= 0.726, contradicts >= 0.617 in
  that run; hash test embedder keeps 0.35).
- **Local model longitudinal attempt 2: 33/33, 146 calls** (judge 110,
  splitter 16, triage 9, miner 11; 88 embedding texts). Day-88
  no-change cycle and day-90 repeat sweep: zero model calls. Edge
  census: about 89, affects 5, contradicts 5, depends_on 2,
  duplicates 13, justifies 38, related 61, split_from 36.
- **Full run-all simulation attempt 1** (explorers 6+6 obs, sweep
  judge 33 calls 0 parse failures, triage 6/7 flagged, miner 5
  proposals -> 2 created / 3 exact-merged, working agent completed
  JK-2005, codebase tests 4/4): one wrong state —
  `legacy_user_id` removal **ready** while billing still read it.
  Reader claim children inherited only the service link, and
  derivation only scanned the deprecated claim itself. Fixes:
  identifier linking now covers already-linked claims naming a
  distinctive identifier; derivation scans all active claims about
  the field for reader markers.
- **Full run-all attempt 2 (final code):** sync 5 entities / 4 work,
  re-sync 0/0; explorers 6+6 obs (10 split into 24 atomic claims);
  sweep judge 44 calls, 0 parse failures; triage 6/7 (trap skipped);
  miner 7 proposals -> 4 created (2 migrations, dead module, +
  nightly-export migration), 3 exact-merged; sweep 2 judge 2 calls
  (1 parse failure); working agent completed JK-2005, tests 4/4;
  search `legacy_status_code` work #1. Final work (10): blocked —
  JK-2001, JK-2003, JK-2004, `legacy_status_code`,
  `legacy_user_id`; ready — 3 migrations + dead module; done —
  JK-2005. No trap work. `format_currency` dedup not proposed
  (neither explorer surfaced it this run). Sweep 3 (idempotence):
  judge 10 calls on the resolution observation (1 parse failure),
  resolution split + linked, no work-state changes. Edge census:
  about 57, contradicts 1, duplicates 7, justifies 28, related 23,
  split_from 28; zero legacy types.
- **Local model longitudinal attempt 3 (final code, after full-sim
  fixes): 33/33, 146 calls** — same counts as attempt 2, confirming
  the linking/derivation fixes did not regress the longitudinal
  arc. Local model shut down and verified no listener after every run.
  Reports: `poc/longitudinal-results/local-model-2026-12-29{,-attempt2,-attempt3}.md`.
- `justifies` evidence: family resolution and contradiction
  blocking now operate on claim-level justifies edges (38 in the
  longitudinal DB, 28 in full sim); prose-in-work-item would lose
  which atomic claim justifies which work when a bundle splits.

## 2026-12-29 — inference economics + G6 resilience (local model complete)

Mission boundary recorded in README/DESIGN: validated reference
implementation / executable specification is the P0 and the
mission endpoint; no packaging/install/library/stable-API/product
work. Evidence/gap assessment in `docs/EVIDENCE-AND-GAPS.md`
(proven vs plausible vs severe unproven risks; 33/33 is a
self-designed regression score, not a field result).

- **Economics:** inactive-pair skipping with similarity ordering,
  exact normalized-duplicate shortcut, obviously-atomic splitter
  pre-filter, fuzzy-link early exit. All skips counted in the
  sweep summary. No floor/top-k change (evidence does not support
  broader pruning).
- **G6:** `ModelUnavailable` transport type; startup outage =
  deterministic passes + degraded summary + pending counts, no
  promotion/abandonment; mid-sweep circuit breaker with one
  transient retry; splitter/triage/miner deferral preserves
  pending state and dirty hashes; miner garbage output bounded
  then loud. Bugs fixed: transport-as-parse-failure cache
  poisoning, splitter outage marking bundles atomic, miner hash
  saved pre-propose, miner garbage read as empty. Suite 55 -> 64
  (9 fault-injection tests).
- **local model longitudinal: 33/33, 109 calls** (judge 76, splitter
  13, triage 9, miner 11; 86 embedding texts) vs 146 before
  (judge 110, splitter 16): total -25%, judge -31%. Accounting:
  5 deterministic verdicts, 22 inactive pairs skipped, 3 splitter
  pre-filters. Census: about 88, affects 5, contradicts 5,
  depends_on 2, duplicates 11, justifies 38, related 39 (was 61 —
  inactive pairs no longer judged; descriptive loss, documented),
  split_from 34. No-change/repeat sweeps zero calls. Report:
  `poc/longitudinal-results/local-2026-12-29-econ-g6.md`.
- **Stub inner loop:** 33/33 canonical (48 calls), 33/33
  paraphrase (45 calls).
- **Full run-all: clean.** Sync 5/4, re-sync 0/0; explorers 6+6
  (10 split into 24 claims); sweep judge 24 calls (was 44),
  0 parse failures; triage 6/7 trap skipped; miner 7 -> 4 created
  / 3 exact-merged; sweep 2 judge 2 (1 parse failure); working
  agent JK-2005 done, tests 4/4; search work #1. Final 10 work:
  blocked JK-2001/2003/2004 + both legacy fields, ready 3
  migrations + dead module, done JK-2005, no trap work. Sweep 3:
  judge 8 (1 parse failure), resolution split+linked, no
  work-state changes. Census: about 57, duplicates 6, justifies
  28, related 10, split_from 28; zero legacy types.
- local model shut down and verified no listener after every run.

## 2026-12-29 — external-validity trial (raytracer)

Real non-planted target `java-raytracer` (97 commits, 41 Java
files, ~3,054 LOC, no tests). Four concurrent local model explorers,
sweep/triage/mine/repeat, history probes, sandbox refactor,
concurrent claims, stale/reintroduction, 40-verdict replay. Detail
and raw reports: `poc/external-results/`.

- Baseline 323 model calls excl. replay; over-splitting 31/32 →
  106 children; wrong canonical renames; false scoped-evidence work;
  duplicate/conflicting work; reintroduction absorbed by old epoch.
- Fixed 248 calls; split parents 9/32; derived-detail contradiction
  blocked shared clamp fix; misspelled method canonical.
- V3 contradiction materiality + rename canonical priority:
  251 calls excl. replay, 31 work, only PointLight removal blocked,
  exact true-rename merges, no lookalikes, stale suppressed,
  generation-2 work separate, repeat zero calls, replay 0/40.
- Longitudinal v3 33/33, 82 calls. Full sim v3 exposed
  qualified/unqualified alias and migration-blocking defects; v4
  fixes, suite 80, full sim v4 clean (migrations ready, five
  removals blocked, JK-2005 done/tests 4/4, sweep-3 stable).
- Final-code longitudinal v4 33/33, 82 calls; external v4 251
  model calls excl. replay with v3 outcomes preserved.
- Honest verdict: mechanisms strengthened; economics/work
  precision/recall remain weak; no cost-matched baseline/ablations.
