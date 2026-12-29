# Simulations: standing rules and the 90-day longitudinal sim

## Standing rules 

1. **Full simulation on every change** (2026-12-25): every Ceres change
   requires a full end-to-end simulation — local model in all roles
   (explorer, sweep judge, triage, miner, working agent) over the
   planted test codebase, scored against `GROUND_TRUTH.md`, second
   sweep for idempotence, edge-type census, recorded dated in
   `poc/TESTCODEBASE.md`. Unit tests + stub demo are necessary, not
   sufficient.
2. **Local-agent testing** (2026-12-28): all Ceres testing includes
   the local agents (local model on a local machine) in the loop.
   Stub/deterministic runs are the fast inner loop and baseline
   evidence only, never the final evidence. Shut the local model
   server down after runs and verify no listener remains.
3. **Always publish** (2026-12-28): when a Ceres iteration is done,
   upload it to GitHub (`Ceres`) via the scrubbed public
   tree, verify the remote head, and report the commit. Standing
   approval for this project; no need to ask first.
4. **Iterate deep** (2026-12-28): background budget is generous;
   iterate past first green when meaningful gaps remain.

## The 90-day longitudinal simulation (2026-12-28)

Origin: The proposal — "a persistent, multi-cycle simulation
against an evolving codebase… run Ceres for 90 simulated days without
resetting its database… The current demo tests whether Ceres can
acquire intelligence. The next demo should test whether the
intelligence compounds."

`poc/longitudinal_sim.py` keeps **one DB** across 90 simulated days
(injected clock), mutates a copy of the planted codebase, injects
agent observations / stale docs / flag-registry changes on schedule,
runs sweep + triage + mine phases, and scores checkpoint assertions.
Every model-role call is counted by role and day (judge uncached
calls, triage, miner, embedding texts), so inference economics are
measured, not asserted.

Spine arc: Day 1 deprecated field discovered, billing still depends →
Day 5 duplicate discovery → Day 8 unlinked rediscovery → Day 12
audit contradiction → Day 15 billing migrates → Day 16 resolution,
cleanup actionable → Day 18 claim stresses → Day 20 removal →
Day 30/35 stale docs (must not resurrect) → Day 40 registry state
changes → Day 45–60 stale claim lease → Day 60 genuine
reintroduction (must create fresh work) → Day 75 second migration →
Day 80 second removal → Day 85 stale again → Day 88 no-change cycle
cost → Day 90 idempotence + edge census.

### Baseline (before fixes, stub judge, 2026-12-28)

**11/24 checkpoints, 95 model calls** (judge 47, triage 24, miner 24).
Report: `poc/longitudinal-results/baseline-2026-12-28-stub.md`.
Failures, each a compounding-intelligence defect:

- Trap field mined for removal ("not deprecated" read as deprecated).
- Unlinked observation never linked (G2).
- Claim guards absent: blocked work claimable, double-claim steals
  the claim (G5); stale claims never expire.
- **Stale doc resurrects removal work** after completion (Day 30/35):
  done work was not a tombstone; the miner re-proposed under a new
  title slug.
- Registry state changes ignored (G1): ramping→complete stayed
  claimed/blocked; ready→permanent stayed ready.
- **Reintroduction produced no fresh work** (Day 60): the stale-
  resurrected item absorbed it, justified by pre-removal evidence.
  Identity was text/title-based, not epoch-based.

### Fixes driven by the sim (2026-12-28)

Architecture: **claims and work are per-epoch**. An entity has a
lifecycle (present → removed/tombstoned → reintroduced as generation
N+1); validity intervals close instead of deleting.

- Injected simulated clock through KG/Sweep/sync (timestamps were
  leaking wall-clock time into longitudinal state).
- Completion of removal work tombstones the entity and closes its
  current claims (`superseded`, validity closed).
- Sweep lifecycle pass: claims about a removed entity whose
  provenance `source_date` predates removal are `stale` on arrival;
  current-source reintroduction claims flip the entity to a new
  generation. Stale-vs-reintroduced is decided by provenance time
  vs removal time, not text similarity.
- Episode work identity: generation ≥2 derives
  `work:remove-<field>-g2`; miner slugs are generation-suffixed;
  removal proposals for removed entities are suppressed as
  tombstone hits.
- Observation judging is active-claims-only (no merging across epoch
  boundaries); duplicates close validity at merge; current-state
  search excludes duplicate/invalidated/stale/superseded claims
  (`include_historical=True` for audit search).
- G1: sync propagates registry changes — ramping→complete rewrites
  preconditions to not-before+30d; ready→permanent abandons open
  removal work with a state-change observation; claimed/done work
  is never rewritten.
- G5: atomic `claim_work` (ready-only, one claimer, 14-day lease),
  legacy `set_work_status("claimed")` routes through it, sweep
  expires stale leases back to ready.
- G2: sweep links unlinked observations by verbatim identifier.
- G3: alias union views in `observations_about`/`query_entity`.
- G6: judge errors fail soft per pair and are never cached; parse
  failures are not cached as verdicts.
- G10: embedding-model mixing in one DB is refused at open.
- Negation guards in triage/miner (trap field), miner never proposes
  field-removal for non-field entities, derivation ignores removal
  records, precondition evidence must postdate the work and cannot
  be its justifying claim or future-tense phrasing.
- Inference economics: dirty-tracked triage/miner (unchanged active
  observation set ⇒ zero calls), dated miner/triage prompts.

### After fixes (stub inner loop, 2026-12-28)

**27/27 checkpoints** (harness deepened with current-vs-historical
search, as-of views, no-change-cycle cost), **22 model calls**
(judge 8, triage 7, miner 7) vs baseline 95 — cost per phase falls
as the DB grows because verdict caching + dirty tracking make
no-change cycles free (Day 88: 0 model calls) and new facts only
pay for pairs/entities they touch. Unit suite 33 → 43 tests.

### Local-agent runs (local model judge/triage/miner + BGE-M3, mini)

- **Attempt 1: 21/27, 59 model calls** (judge 44, triage 7, miner 8).
  Failures were new architecture findings, not noise: the judge
  called temporal progression ("billing still reads" → "billing
  migrated"; resolution → reintroduction) `contradicts`, and
  contradiction preconditions blocked cleanup forever (days 16/75);
  a persistently unparseable pair burned one judge call every sweep
  (days 88/90). Fixes: dated judge prompts, temporal-supersession
  guard (later state-change supersedes earlier state description;
  normative keep-claims never auto-superseded), bounded parse-failure
  retry with 30-day cooldown, contradiction preconditions satisfied
  when either claim goes inactive, resolution closes all contradicts
  edges touching the loser, miner never cites removal records as
  justification, removal-type normalization for dedup.
- **Attempt 2: 24/27, 55 calls.** Days 75/80/88/90 fixed. New
  failure: temporal prompt guidance suppressed remove-vs-keep
  contradiction (day 12), so work went ready on migration alone.
  Fixes: prompt states opposite recommendations are always
  `contradicts`; textual normative-dispute block (active keep-claim
  blocks removal work even without a judge edge); human resolution
  works for textual disputes.
- **Attempt 3: 27/27, 55 model calls** (judge 40, triage 7, miner 8;
  39 embedding texts). Reports:
  `poc/longitudinal-results/local-2026-12-28{,-attempt2,-attempt3,-attempt4}.md`.
  local model shut down and verified after every run.

Inference trend (attempt 3): judge calls concentrate on days new
claims arrive (day 1–16) and fall to zero on no-change cycles
(day 88) and repeat sweeps (day 90, cache + dirty tracking); triage
and miner only re-pay for entities whose active observation set
changed. Cost per new fact falls as the DB grows; cost per
no-change cycle is zero.

Paraphrase variant (same ground truth, reworded duplicate/stale/
reintroduction claims), stub inner loop: 27/27, 18–19 calls.

Standing full existing simulation: recorded dated in
`poc/TESTCODEBASE.md`.

## G4 claim splitting + G2 fuzzy linking (2026-12-29)

The longitudinal harness gained a bundled-claim arc (days 2-9, second
deprecated field `legacy_discount_code`) and family-aware checkpoints
(33 total): twin bundles sharing two sub-claims with one unique,
bundled keep-contradiction, atomic control, identifier-free fuzzy
claim + decoy, family resolution. Splitter calls are accounted as
their own inference role.

- **Baseline (pre-fix code, stub, same harness): 28/33, 32 model
  calls.** All 27 original checkpoints pass; the five new substantive
  checkpoints fail exactly as the 2026-12-25 e2e predicted: twin
  bundle whole-merged (unique claim lost), zero contradicts edges
  from the bundled keep claim, fuzzy claim unlinked, resolution
  invalidated the whole bundle including its true factual sibling.
  Report: `poc/longitudinal-results/baseline-2026-12-29-stub.md`.
- **Fix:** sweep-time claim splitting (materialized atomic children,
  grounding-validated splitter output, bounded retry), entity-link
  partition enforced in observation dedup (templated claims about
  different fields no longer merge), family-aware
  `resolve_contradiction` (normative siblings lose, factual siblings
  survive), G2 fuzzy linking lane (embedding shortlist + judge),
  temporal-supersession guard for normative later claims
  ("should not be removed" is not a state change).
- **Stub inner loop after fix: 33/33 canonical (57 calls: judge 21,
  splitter 16, triage 10, miner 10), 33/33 paraphrase (53 calls).**
  Unit suite 43 -> 51. No-change cycle and repeat sweep still zero
  model calls (split-checked marking + verdict cache). Cost note:
  +25 calls vs baseline buys claim-level correctness; the splitter
  pays one call per new observation — a deterministic bundle
  pre-filter is the obvious economics lever, deliberately not added
  yet (single-sentence bundles exist; measure the local model first).
- **Local model runs (2026-12-29, BGE-M3):** longitudinal
  attempt 1 **29/33, 194 calls** — sibling claims judged against
  each other (self-contradiction precondition blocked fresh work),
  normative claim duplicate-merged into factual, historical search
  crowded out split parents, shortlist floor 0.35 paid 158 judge
  calls for 26 actionable verdicts. Fixes: siblings never pair,
  normative-vs-factual duplicates downgrade to related, historical
  search returns as-written parents, floor 0.6 for semantic
  embedders (calibrated: duplicate sims >= 0.726, contradicts
  >= 0.617). Attempt 2: **33/33, 146 calls** (judge 110, splitter
  16, triage 9, miner 11), no-change/repeat sweeps zero calls.
  Full run-all attempt 1 found `legacy_user_id` removal ready
  while billing still read it (reader claim linked only to the
  service; derivation scanned only the deprecated claim) — fixed
  via identifier linking for already-linked claims + derivation
  reader scan across all claims about the field. Full attempt 2
  clean (all 10 work items in ground-truth states, JK-2005 done,
  tests 4/4, sweep-3 idempotent). Longitudinal attempt 3 on final
  code: **33/33, 146 calls**. Suite 55 tests. Local model shutdown
  verified after every run. Detail in `poc/TESTCODEBASE.md`.

## Inference economics + G6 resilience (2026-12-29)

Mission boundary recorded first: Ceres is a validated reference
implementation / executable specification; the mission concludes
when that specification exists. Packaging, installation,
downloadable-library concerns, stable public APIs, and product
polish are out of scope unless separately approved. Honest
evidence/gap assessment: `docs/EVIDENCE-AND-GAPS.md` — 33/33 is a
regression score on checkpoints we designed, not a field result.

Economics mechanisms (each counted in the sweep summary; a skip
path that is not auditable is a silent failure mode):

- **Inactive-pair skipping + similarity ordering:** pairs are
  judged highest-similarity first and re-checked for activity
  before paying; pairs touching claims merged/superseded earlier
  in the same pass are skipped and counted.
- **Exact normalized-duplicate shortcut:** identical claim text
  (modulo date prefix/case/punctuation) is a deterministic
  duplicate verdict, no judge call. Entity partitioning has
  already run, so it cannot merge across targets.
- **Obviously-atomic splitter pre-filter:** short single-clause
  text (no commas/conjunctions/multi-sentence) skips the splitter
  model. Deliberately narrow — a missed bundle defeats dedup and
  contradiction detection, so clause-structured text still pays.
- **Fuzzy-link early exit:** a confident top candidate
  (confidence >= 0.85) ends the candidate loop.
- No floor/top-k change: prior evidence (duplicate sims >= 0.726,
  contradicts >= 0.617, twin top-3 recall 60%) does not support
  broader pruning. Related-pair pruning beyond inactive pairs was
  rejected for the same reason — related verdicts are cheap
  information loss only if we know which pairs would have been
  actionable, and we do not.

G6 resilience: transport failure is a distinct type
(`ModelUnavailable`), never a verdict, never a parse failure.
Startup outage: deterministic passes only, degraded summary with
pending counts, no promotion/abandonment while consolidation is
pending. Mid-sweep death: one transient retry, then circuit
breaker defers the rest. Splitter outage leaves `split_state`
NULL, attempts untouched. Triage/miner outages defer without
saving dirty hashes; miner unparseable output is bounded-retry
then loud give-up, never "no work". Fuzzy work dedup defers
creation rather than risk a duplicate. Bugs fixed: transport
errors cached as parse failures (30-day cooldown poisoning),
splitter outage attempts marking bundles atomic, miner dirty hash
saved before proposing (silent skip forever), miner garbage
output read as empty proposal list. 9 fault-injection tests
(`TestModelOutageG6`); suite 55 -> 64.

Results (2026-12-29, mini, local model + BGE-M3):

- **Longitudinal: 33/33, 109 calls** (judge 76, splitter 13,
  triage 9, miner 11; 86 embedding texts) vs 146 before
  (judge 110, splitter 16) — **total -25%, judge -31%**,
  no checkpoint regression, no-change/repeat sweeps still zero
  calls. Accounting: 5 deterministic duplicate verdicts, 22
  inactive pairs skipped, 3 splitter pre-filters. Edge census:
  about 88, affects 5, contradicts 5, depends_on 2, duplicates
  11, justifies 38, related 39, split_from 34. Honest tradeoff:
  related edges fell 61 -> 39 because inactive pairs are no
  longer judged; related is descriptive (no code branches on
  it), but the graph is less completely annotated than before.
  Report: `poc/longitudinal-results/local-2026-12-29-econ-g6.md`.
- Stub inner loop: 33/33 canonical (48 calls) and paraphrase
  (45 calls).
- **Full run-all simulation (final code): clean.** Sync 5
  entities / 4 work, re-sync 0/0; explorers 6+6 obs (10 split
  into 24 atomic claims); sweep judge **24 calls** (was 44),
  0 parse failures; triage 6/7 (trap skipped); miner 7 proposals
  -> 4 created, 3 exact-merged; sweep 2 judge 2 calls (1 parse
  failure); working agent completed JK-2005, codebase tests 4/4;
  search `legacy_status_code` work #1. Final work (10): blocked
  JK-2001, JK-2003, JK-2004, `legacy_status_code`,
  `legacy_user_id`; ready 3 migrations + dead module; done
  JK-2005. No trap work. Sweep 3: judge 8 calls on the resolution
  observation (1 parse failure), resolution split + linked, no
  work-state changes. Edge census: about 57, duplicates 6,
  justifies 28, related 10, split_from 28; zero legacy types.
  local model shut down, no listener verified after every run.

## External-validity trial (2026-12-29)

Target: `java-raytracer`, a real non-planted Java raytracer
(97 commits, 2016–2017, 41 Java files, ~3,054 LOC, no tests, vague
history, repeated renames/refactors). Four overlapping local model
explorers wrote concurrently; sweep/triage/mine/repeat sweep was
followed by history-derived probes for duplicates, remove-vs-keep
contradiction, bundled claims, rename identity, lookalikes,
README-vs-code, unlinked claims, sandbox refactor, concurrent
claims, stale-after-removal, reintroduction, and 40-verdict replay.
Ground truth came from static reachability, git history, and an
independent audit that did not inspect Ceres. Full design, raw
reports, adjudication, and limitations:
`poc/external-results/README.md`.

- Baseline: 323 model calls excluding replay; splitter split
  31/32 explorer observations into 106 children; no lookalike
  merges, but canonical rename direction wrong, scoped evidence
  generalized into false dependency removal, duplicate/conflicting
  work above gate, and reintroduction work absorbed by prior epoch.
- Fixes: rename-evidence entity guard + current canonical identity;
  generation-scoped work identity; splitter claim discipline;
  signal-first triage; miner dirty hash excluding work-status flips;
  scoped-evidence/alias-aware miner; immutable observation IDs;
  WAL/busy-timeout; prompt-versioned judge cache.
- Fixed rerun: 248 model calls excluding replay; split parents
  9/32. New failure: derived-detail clamp contradiction blocked
  shared fix; misspelled method remained canonical.
- V3 fixes: contradiction `blocks_work` materiality, miner
  contradiction handling, explicit rename canonical priority,
  signed-number exact-duplicate identity. V3 rerun: 251 model calls
  excluding replay, 207 embedding texts, 31 work items, only
  material PointLight removal blocked, three true renames merged to
  current identity, no lookalikes, stale suppressed, generation-2
  work separate, repeat sweep zero calls, replay 0/40 flips.
- Longitudinal v3: 33/33, 82 calls. Standing full sim v3 found
  qualified/unqualified alias rejection and migration-blocking
  contradictions; fixes plus regression tests brought suite to 80.
  Full sim v4 clean: qualified field merged once, migrations ready,
  five removals blocked, JK-2005 done/tests 4/4, sweep-3 no
  work-state changes, local model shutdown verified.
- Final-code reruns: longitudinal v4 33/33, 82 calls; external v4
  251 model calls excluding replay, same graph/work/merge/
  contradiction outcomes as v3, repeat stable, replay 0/40.
- Verdict: architecture strengthened, practicality claim weakened.
  Economics improved but remain high; work precision/recall still
  need human cleanup; one small repo, post-inspection probes, and
  no cost-matched baseline/ablations limit generality.
