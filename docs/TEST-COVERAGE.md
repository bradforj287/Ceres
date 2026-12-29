# Test coverage: flows, gaps, and priorities

Research pass 2026-12-25 ("determine if we have any missing
flows that need to be e2e tested"). Method: inventory every
agent/user-facing flow in `poc/kg.py`, `poc/miner.py`, and
`poc/scripts/`, then map each to evidence in the deterministic suite
(`poc/tests/test_suite.py`, hash embedder + stub judge/miner), the
seeded demo (`poc/demo.py`, 13 feature checks + judge scorecard), and
the planted-codebase end-to-end run (`poc/scripts/run-all.py` on the
mini with BGE-M3 + local model; see `poc/TESTCODEBASE.md`).

**Rules (2026-12-25 + 2026-12-28): full simulation on every
change; local-agent testing; always publish.** All testing includes
the local agents (local model) in the loop — stub runs are inner-loop
only, never final evidence. When an iteration is done, upload to
GitHub via the scrubbed public tree and verify remote head. See
`docs/SIMULATION.md`. Full simulation on every change: Every
Ceres change (schema, edge vocabulary, sweep/miner/judge logic,
prompts) requires a full end-to-end simulation before it counts as
tested — local model in all roles (explorer, sweep judge, triage,
miner, working agent) over the planted test codebase, scored vs
ground truth, second sweep for idempotence, edge-type census. Unit
tests + stub demo are necessary but not sufficient. See
`poc/TESTCODEBASE.md` for the dated run record.

Coverage levels: **e2e** = exercised through the numbered scripts /
planted codebase with real embeddings and a real judge model;
**unit** = deterministic suite or demo feature checks only;
**none** = no test exercises it.

## Coverage matrix

| # | Flow | Level | Evidence |
|---|---|---|---|
| 1 | Structured sync: ready / wait-30 blocked / ramping blocked / permanent→no work | unit + e2e | `TestStructuredSync`; run-all sync step |
| 2 | Sync idempotence (re-sync 0/0) | unit + e2e | `TestStructuredSync`; e2e re-sync |
| 3 | Sync state change between runs (rollout completes later; flag becomes permanent) | unit + longitudinal | G1 fixed 2026-12-28: sync rewrites preconditions / abandons on permanent; `TestSyncStateChanges`, `test_sync_permanent_abandons_existing_work`, 90-day sim day 40 |
| 4 | Observation intake with entity links | unit + e2e | `TestIntake`; explorers |
| 5 | Unlinked observation intake + duplicate hint | unit | `TestObservationDedup.test_unlinked_observation_intake_and_hint` (added this pass) |
| 6 | Sweep entity-linking of unlinked observations | unit + longitudinal | G2 identifier lane implemented 2026-12-28; `test_unlinked_observation_linked_by_identifier`, 90-day sim day 8. Judge-confirmed fuzzy linking still open |
| 7 | 500-word cap: observation / entity / work | unit | `TestIntake`, `TestSearchAndCaps` (entity+work added this pass) |
| 8 | Sweep observation dedup merge (canonical = earlier) | unit | `TestObservationDedup.test_sweep_merges_duplicate_observations` (added); e2e merged **zero** duplicates — atomicity gap, see G4 |
| 9 | Sweep entity dedup `duplicates` + alias resolution | unit | `TestEntityDedup` (added) |
| 10 | Structured entities never merge | unit | `TestEntityDedup.test_structured_entities_never_merge` (added) |
| 11 | Alias union view (canonical entity shows alias observations/work) | unit | G3 fixed 2026-12-28; `test_alias_union_view` |
| 12 | Contradiction flagging by sweep judge | e2e + demo | JK-2001 flagged; demo feature checks. No deterministic unit test (stub judge too weak to flag reliably) |
| 13 | Contradiction blocks work (justified + structured removal) | unit + e2e + demo | `TestPermanentPolicy`; demo checks |
| 14 | Contradiction resolution: loser invalidated, loser-work abandoned, winner-work unblocked | unit + demo | `TestResolutionPaths`, `TestTemporal`; demo checks |
| 15 | Resolve with no live edge → error | unit | `TestResolutionPaths.test_resolve_without_live_edge_raises` (added) |
| 16 | Abandon-on-permanent, incl. deferred under live contradiction | unit + e2e | `TestPermanentPolicy` (JK-2001 regression) |
| 17 | Temporal validity + as-of queries | unit + demo | `TestTemporal`; demo checks |
| 18 | Rule derivation R1 deprecated-field, blocked→ready via observation condition | unit + e2e | `TestSweep.test_derivation_blocked_then_ready` |
| 19 | Precondition `not_before` transition (clock advance) | unit | `TestPreconditionTransitions` (added) |
| 20 | Precondition `depends_on` transition | unit | `TestPreconditionTransitions` (added) |
| 21 | Precondition `contradiction` lift on resolution | unit | `TestPermanentPolicy`, `TestResolutionPaths` |
| 22 | Triage bit-flip (heuristic) | unit + e2e | `TestMiner`; e2e 8/8 flagged |
| 23 | Triage via local model yes/no | e2e only | run-all; no deterministic test (callable injection makes one easy — low priority) |
| 24 | Miner proposes blocked/proposed, never ready; justification edges | unit + e2e | `TestMiner`; e2e 9 proposals |
| 25 | Miner idempotence (re-mine creates nothing) | unit | `TestMiner` |
| 26 | Work dedup exact key (incl. alias entity, vague type) | unit + e2e | `TestWorkDedup`; e2e 5 exact merges |
| 27 | Work dedup fuzzy merge; overlapping-distinct kept | unit + e2e | `TestWorkDedup`; e2e 1 fuzzy merge |
| 28 | Work dedup never merges different target entities | unit | Regression from this pass (see below); guarded in miner + sweep lanes |
| 29 | Merge semantics: canonical selection, evidence reattach, precondition carry-over, resurface on abandon | unit | `TestWorkDedup` |
| 30 | Work lifecycle claim → done with resolution obs; abandon | unit + e2e | `TestLifecycle`; working agent completed JK-2005 |
| 31 | Claim guards: double-claim, claim blocked work, stale claim expiry | unit + longitudinal | G5 fixed 2026-12-28: atomic `claim_work`, 14-day lease, sweep expiry; `test_claim_guards_and_lease_expiry`, 90-day sim days 18/60 |
| 32 | Hybrid search identifier case (exact first, lookalike demoted, paraphrase surfaces) | unit + demo + e2e | `TestHybridSearch`; demo checks; e2e search step |
| 33 | Search excludes duplicate work; status surfaced | unit | `TestSearchAndCaps` (added) |
| 34 | Search over entities + work kinds (not just observations) | e2e only | e2e `legacy_user_id` search; no unit assertion on kind mixing |
| 35 | Judge parse failure → unrelated + counted | unit | `TestJudgeFailurePaths` (added) |
| 36 | Judge endpoint down / server fails to start | unit (partial) | G6 implemented 2026-12-29: startup + mid-sweep outage defer loudly, pending state preserved, recovery completes (`TestModelOutageG6`, 9 tests) |
| 37 | Verdict cache: re-sweep makes zero judge calls | unit | `TestJudgeFailurePaths.test_verdict_cache_avoids_second_judge_call` (added) |
| 38 | Sweep idempotence (second sweep: no decisions) | unit + e2e | `TestSweep.test_sweep_idempotent` |
| 39 | Explorer search-before-write | e2e only | 02-explore; behavior is prompt/script-level, not library-enforced |
| 40 | GC/archive rules (stale unlinked, orphan entities, abandoned-work revalidation) | **none — not implemented** | Designed in discussion, not in DESIGN.md as policy, no code; see G7 |
| 41 | `part_of` entity hierarchy + roll-up queries | descriptive edge only | Assertable/searchable as a free-form descriptive edge (2026-12-25); no roll-up queries or branching code; see G8 |
| 42 | Entity summaries | deferred post-v1 | Explicitly not built |
| 43 | Migration of old DB (additive columns, backfill, legacy edge types) | unit (edge types) | `test_legacy_edge_type_migration` converts same_as/resolved_by/unblocks/supersedes; column backfill still implicit; see G9 |
| 44 | Mixed embedding models in one DB | unit | G10 fixed 2026-12-28: open refuses foreign embedding models; `test_embedding_model_mixing_refused` |
| 45 | Concurrent writers | **none — single-writer assumed** | Documented limit in DATABASE.md |
| 46 | UI export (`export-ui`, snapshot) | demo + unit | Rendered in demo; snapshot content asserted for descriptive edges |
| 47 | Descriptive (free-form) edge write/read/search/snapshot | unit | `TestEdgeVocabulary.test_descriptive_edge_write_read_search_snapshot` |
| 48 | Core edge endpoint-kind validation (anti-spoof) | unit | `TestEdgeVocabulary.test_core_edge_endpoint_validation` |
| 49 | Descriptive edge has no behavioral effect | unit | `TestEdgeVocabulary.test_descriptive_edge_has_no_behavioral_effect` |

## Bug found by this pass

Writing `TestPreconditionTransitions` exposed a real defect: the sweep
work-dedup lane fuzzy-merged `work:remove-JK-3` into another flag's
removal work — templated titles ("Remove knob X (JK-n)") are near-
identical text, and a weak judge calls them duplicates. The exact-key
lane correctly kept them apart (different entities), but the fuzzy lane
overrode the entity partition. **Fix:** work items whose canonical
target entities differ are never fuzzy-merged, in both the miner
prevention check and the sweep cure lane (`poc/kg.py`). The test is the
regression test. This is the different-fields identifier trap applied
to work items; with a stronger judge it likely would not have fired,
which is exactly why it needed a deterministic test.

## Longitudinal coverage (2026-12-28)

`poc/longitudinal_sim.py`: 90 simulated days, one persistent DB,
evolving codebase, 27 checkpoint assertions (duplicate suppression,
contradiction resolution, blocked→ready, stale-doc non-resurrection,
reintroduction fresh work, G1/G5, trap, search validity, as-of,
no-change inference cost, idempotence, edge census) + per-phase
inference accounting. Baseline 11/24 → 27/27 stub; local model run
recorded in `poc/TESTCODEBASE.md`. See `docs/SIMULATION.md`.

## Prioritized gaps (status after 2026-12-28)

**G1 — Sync state propagation. IMPLEMENTED 2026-12-28** (see matrix row 3). Original gap:
If a ramping flag completes rollout, or a ready flag is declared
permanent in the registry, re-sync updates the entity but leaves the
existing work item's preconditions/status untouched. The golden path
is the authority lane; stale work there means agents remove a flag
that became a kill switch, or never remove one that finished rolling
out. *Needed:* design decision (sync updates preconditions / abandons
on permanent / writes state-change observations) + e2e test:
sync ramping → sync complete → sweep → work ready; sync ready →
sync permanent → work abandoned with reason. Deterministic; stub-friendly.

**G2 — Sweep entity-linking. IMPLEMENTED 2026-12-28/29** (identifier lane 2026-12-28; judge-confirmed fuzzy lane 2026-12-29: embedding shortlist top-3 + `entity_link` judge verdict, confidence ≥0.6, cached; decoy claims stay unlinked — longitudinal day 7, `TestFuzzyLinking20261229`). Original gap: Design promises the sweep proposes `about` links for
unlinked observations (embedding+BM25 shortlist, judge confirms).
No code does this: unlinked observations are searchable but invisible
to entity views, derivation, and mining. *Needed:* implement linking
lane + e2e scenario (explorer writes unlinked claim naming a field;
sweep links it; derivation/miner then see it). Judge-dependent;
deterministic version possible with stub judge + identifier keyword
match.

**G3 — Alias union view. IMPLEMENTED 2026-12-28.** Original gap: After `duplicates` merge,
`query_entity(canonical)` should show observations/work linked to
aliases (design: "redirected in views, not rewritten"). Currently
exact-ID only, so merged history is hidden from the canonical page —
the opposite of the merge's purpose. *Needed:* view fix + unit test.
Deterministic.

**G4 — Observation atomicity / duplicate recall. IMPLEMENTED
2026-12-29 (sweep-time claim splitting).** E2E merged zero duplicate
observations: explorer claims bundle extra context, judge says
"related." Fix is architectural, not prompt-only: the sweep's split
pass decomposes bundled observations into atomic child claims
(materialized nodes, `parent_id` + `split_from` edge, parent closes
as `status='split'`) before linking/judging/derivation, so dedup,
contradiction, temporal supersession, and family resolution all
operate at claim granularity. Splitter output is grounding-checked
(no invented identifiers, bounded count/expansion); failure is
bounded-retry then marked atomic and logged. Explorer prompt
atomicity instruction strengthened as the prevention layer.
Evidence: longitudinal days 2-9 (twin bundles partial-merge, bundled
contradiction edges, resolution preserves factual sibling, atomic
control unsplit), baseline 28/33 → 33/33 stub inner loop;
`TestClaimSplitting20261229`. Local-model decomposition quality is the
remaining measured-quality question (full-sim run pending at time
of writing).

**G5 — Claim guards and stale claims. IMPLEMENTED 2026-12-28.** Original gap: No protection
against double-claim, claiming blocked work, or a claimer dying
mid-work. For multi-agent coordination this is core, not polish.
*Needed:* claim only from `ready`, atomic claim transition, claim
lease/expiry returning work to `ready`; deterministic tests for each.

**G6 — Judge endpoint failure. IMPLEMENTED 2026-12-29.** Transport
failure is a distinct type (`ModelUnavailable`), never a verdict and
never a parse failure: startup outage runs deterministic passes only
and reports degraded with pending counts; mid-sweep death opens a
circuit breaker (one transient retry, then defer); splitter outage
leaves `split_state` NULL with attempts untouched; triage/miner
outages defer without saving dirty hashes; miner unparseable output
is bounded-retry then loud give-up, never "no work"; fuzzy work
dedup defers creation rather than risking a duplicate; promotion/
abandonment pause while consolidation is pending. 9 fault-injection
tests (`TestModelOutageG6`, suite 55 → 64). Bugs this fixed: transport
errors cached as parse failures (30-day cooldown poisoning), splitter
outage attempts marking bundles atomic, miner dirty hash saved before
proposing (silent skip forever), miner garbage output read as empty.
Original gap: If the local model server
is down or dies mid-sweep, behavior is an unhandled exception partway
through a sweep — after some edges/decisions already committed.
*Needed:* decide fail-fast vs partial-sweep-with-log; test with a
judge stub that raises on call N; assert graph consistency and that a
re-run completes (cache makes resume cheap).

**G7 — GC/archive policy (low until volume).** Stale unlinked
observations, orphan entities, unclaimed proposed work revalidation:
discussed, not designed in DESIGN.md, not implemented. Needed before
the graph runs unattended for months; not before.

**G8 — `part_of` hierarchy (low).** Now assertable as a descriptive
edge; still no roll-up queries and no branching code (by design —
promotion to core only when derivation scopes by service/table).

**G9 — Old-DB migration test (low, cheap).** Build a DB with the
original schema (no temporal columns), open with current code, assert
backfill + queries work. Deterministic; protects the additive-only
migration contract.

**G10 — Embedding-model mixing guard. IMPLEMENTED 2026-12-28.** Original gap: Opening a DB
whose rows carry a different `embedding_model` than the configured
embedder should warn/refuse rather than silently corrupt similarity.
Deterministic test once the guard exists.

## Implemented in this pass

12 deterministic tests added (suite 14 → 26, all passing, ~0.2s):
observation dedup merge, unlinked intake + hint, entity `duplicates`
merge, structured-entity merge protection, `not_before` and
`depends_on` transitions, judge parse failure, verdict-cache
zero-call re-sweep, sync state-change behavior (documents G1),
resolve-without-edge error, winner/loser work handling, search
excludes duplicate work, word cap on entity/work. Plus the
different-entity fuzzy-merge guard the new tests exposed.

Deferred with rationale: G1/G2/G3/G5 need design decisions or feature
work beyond a test pass; G4 is model-quality measurement; G6–G10 are
documented scenarios ready to implement.

## Edge-vocabulary reduction (2026-12-25)

9 edge types → 6 core (`about`, `justifies`, `duplicates`,
`contradicts`, `depends_on`, `affects`) + free-form descriptive types.
4 deterministic tests added (suite 26 → 30, all passing):
descriptive write/read/search/snapshot, core endpoint validation,
descriptive-no-behavior, legacy edge-type migration. Demo re-run
(stub/hash) passes; planted-codebase local model e2e not re-run for this
change (edge renames are covered deterministically; judge verdict
vocabulary change is backward-compatible with cached `same_as`).
