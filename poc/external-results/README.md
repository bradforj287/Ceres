# External-validity trial results

Target: `java-raytracer` — a real, non-planted Java raytracer
(97 commits, 2016–2017, 41 Java files, ~3,054 LOC, no tests, vague
commit messages, repeated refactors/renames). Chosen over Ceres itself
(self-referential), a local game project (1 commit), a sensitive local project (2 commits,
sensitive household material), a small local game (too small), and
a mixed experiment corpus (incoherent corpus). A sandbox copy is used; the original
repo is never modified. This repo can falsify mechanisms; success
here is weak evidence of generality, failure is strong evidence.

Design: four overlapping local model explorers survey assigned
territories and write observations concurrently through separate
SQLite connections; sweep → triage → mine → sweep → repeat sweep;
then history-derived probes (duplicate paraphrases, remove-vs-keep
contradiction, bundled claims, rename identity, lookalike entities,
README-vs-code, unlinked claim), a sandbox rename refactor,
concurrent work claiming, removal + stale-source injection,
reintroduction, and fresh replay of 40 judge verdicts. Ground truth
comes from static reachability, git history, and an independent
audit that did not inspect Ceres; scoring gates are in
`docs/EVIDENCE-AND-GAPS.md`. Scrubbed audit trails are the JSON reports
beside this file (local names/paths/model labels normalized).

## Baseline (pre-fix code, local model + BGE-M3, 2026-12-29)

`local-raytracer-baseline.json/.md`

- Calls: explorer 4, judge 223 (incl. 40 replay), splitter 47,
  triage 39, miner 50, embedding texts 297. Excluding replay:
  323 model calls for 48 input observations.
- Explorers found the real clamp/Fresnel bug (both overlapping
  agents), shadow divide-by-zero, KD-tree race, dead methods, and
  discarded teapot parsing. Missed dual-SAH inconsistency, matrix
  convention, executor shutdown, and no-tests risk.
- Splitter over-split: 31/32 explorer observations → 106 atomic
  children, many context-free fragments. Sweep1 alone: 88 judge +
  32 splitter calls, 916s.
- No lookalike entity merges (KDTreeStats/KdTreeQueryStats,
  DataPointBuffer/VideoDataPointBuffer, MengerSponge/factory all
  stayed distinct). Rename merges happened but canonical direction
  was wrong: Vector3d merged into pre-rename Vector3D and
  getCoordinateByName into the misspelling; miner then proposed the
  already-done rename as new work.
- PointLight remove-vs-keep contradiction correctly blocked removal
  work. README-vs-clamp contradiction was missed (related only).
- 28 work items: duplicate/overlapping Fresnel and Menger items,
  conflicting DataPointBuffer genericize-vs-remove, false
  commons-lang3 removal (scoped absence generalized), false Vector
  rename. Duplicate/conflicting/false ≈ 5–7 of 28, above the 10%
  gate.
- Stale observation suppressed after removal; reintroduction
  detected as new generation but its removal proposal merged into
  blocked previous-epoch work (no fresh episode work).
- Concurrent writes: 32/32, no errors. Concurrent claims: exactly
  one winner. Repeat sweep: zero calls, no changes. Verdict replay:
  0/40 flips.
- Stub inner loop additionally showed templated entity descriptions
  merging distinct classes into one canonical entity, cascading
  into lifecycle failure — a false-merge path the local model run did
  not trigger but the architecture allowed.

Verdict: mechanisms survive contact with a real codebase
(identity, contradiction blocking, stale suppression, claiming,
idempotence), but economics and work precision fail the gates:
over-splitting and per-entity re-mining make inference cost per
actionable item high, and duplicate/false work needs human cleanup.
That weakens the practicality claim until fixed; it does not
falsify the graph architecture.

## Fixes driven by the trial

- Entity merges require rename/alias evidence; distinct exact
  identifiers never merge on description similarity alone.
  Canonical entity is current identity (latest evidence), not oldest.
- Work identity includes entity generation; class/method removal
  normalizes to `entity-removal` so tombstone logic fires for code.
- Splitter prompt/validation: one defect + mechanism + consequence
  is one claim; pronoun fragments rejected; max 4 claims.
- Miner dirty hash ignores work-status flips (no re-mining every
  cycle); signal-first triage; miner sees aliases and scoped-evidence
  guard; max 3 proposals per entity.
- Observation IDs immutable (idempotent replay or rejection);
  WAL + busy-timeout for concurrent writers; judge cache keyed by
  prompt version; alias lifecycle resolves to canonical.
- 9 regression tests (`TestExternalTrial20261229`); suite 64 → 73.

## Fixed rerun (2026-12-29)

`local-raytracer-fixed.json/.md`

- Calls excluding 40 verdict-replay judge calls: **248 model calls**
  (explorer 4, judge 140, splitter 52, triage 21, miner 31),
  203 embedding texts, 2,232s of phase time. Baseline was 323 calls,
  297 embedding texts, 2,742s.
- Split parents fell 31/32 → 9/32; sweep-1 atomic children fell
  106 → 22. Miner calls fell 50 → 31 because unchanged entities are
  no longer re-mined after work-status flips. Splitter calls rose
  47 → 52 because invalid splits retry in later sweeps; call count
  alone therefore understates the split-quality improvement.
- No lookalike merges. `Vector3D` → `Vector3d` and
  `KDTreeImpl` → `KDTree` canonical directions fixed; the false
  already-done rename work disappeared. Scoped commons-lang3 absence
  became verification work instead of false dependency removal.
- Reintroduced `RayCastArguments` produced separate generation-2
  removal work. Stale observation suppressed; concurrent writes
  32/32; concurrent claims exactly one winner; repeat sweep zero
  calls/stable; verdict replay 0/40 flips.
- New failure: two explorers agreed on the clamp defect and remedy
  but disagreed on the derived constant (`cosi` always `1` vs `-1`).
  The judge correctly saw a contradiction, and sweep blocked the
  shared fix. Contradiction existence was represented; contradiction
  materiality was not. The misspelled method also remained canonical
  because observation volume outweighed explicit rename evidence.

## V3 rerun: contradiction materiality + canonical rename evidence

`local-raytracer-v3.json/.md`

Fixes: contradiction verdicts carry `blocks_work` (true only when
resolving the dispute could change the maintenance action);
non-material derived-detail disputes remain visible but do not freeze
the shared remedy. Miner no longer converts a contradiction reason
into an unsatisfiable keyword precondition. Explicit current-rename
evidence outranks observation volume for canonical identity. Exact
duplicate normalization preserves numeric sign/decimal identity
(`always -1` is not `always 1`). Four regression tests; suite
73 → 77.

- Calls excluding replay: **251 model calls** (explorer 4, judge
  143, splitter 52, triage 21, miner 31), 207 embedding texts,
  2,235s. Versus baseline: calls -22%, judge -22%, triage -46%,
  miner -38%, embedding texts -30%, phase time -19%. Splitter calls
  remain the exception (+11%) due to retries.
- Entity merges were exactly the three true renames, all with
  current canonical identity: `Vector3D` → `Vector3d`,
  `KDTreeImpl` → `KDTree`, and `getCoordiateByName` →
  `getCoordinateByName`. No lookalike merges.
- Three contradictions: two non-material clamp derived-value
  disputes (shared fixes ready/claimed, not blocked) and one
  material PointLight remove-vs-keep dispute (only blocked work).
- Final graph: 38 entities, 96 observations, 31 work items,
  258 edges. Work: 28 ready, 1 claimed, 1 done (trial removal),
  1 blocked. Repeat sweep zero calls/stable; replay 0/40 flips;
  concurrent writes 32/32; claims exactly one winner; stale claim
  suppressed; generation-2 reintroduction work separate.
- Work adjudication against the independent audit: most ready work
  is real or safely investigative, but precision is not clean.
  Remaining duplicate/conflicting/questionable items include
  implement-vs-remove alternatives for `MengerSponge`, generation-1
  `RayCastArguments` removal remaining ready beside generation-2
  removal, stale-ish verification of the old method name, a fix for
  dead/disputed `PointLight`, and several scoped-evidence
  investigate/verify items. A conservative count is roughly
  24 distinct actionable items from 31, or ~10.5 model calls per
  distinct actionable item excluding replay. That is better than
  baseline but still expensive for a ~3k-LOC repository, and there
  is no cost-matched single-agent baseline.
- Misses remain material: dual SAH semantics, KD traversal
  parent-box pruning, matrix-convention trap, no-tests verification
  risk, and README-vs-code Fresnel contradiction (related, not
  contradicts). Explorers also missed several dead classes until
  probes supplied them. Recall is therefore partial, not proven.

## Standing simulations after external fixes

- local model longitudinal v3: **33/33, 82 calls** (judge 60,
  splitter 13, triage 1, miner 8), down from 109 calls, with
  no-change and repeat sweeps at zero model calls.
- Standing full simulation v3 then found two more architectural
  defects: qualified/unqualified field aliases
  (`legacy_status_code` vs `orders.legacy_status_code`) were rejected
  by the conservative entity guard, duplicating entities/work; and
  remove-vs-keep contradictions blocked prerequisite migration work,
  not just removal. Fixes: exact dot-suffix alias is plausible
  (differently qualified names remain distinct), and contradiction
  blocking is removal-scoped. Three regression tests; suite
  77 → 80.
- Full simulation v4 on final code: sync 5 entities/4 work,
  re-sync 0/0; explorers 6+6; sweep 1 judge 34 calls, 0 parse
  failures, qualified field merged once; triage 6/7 with trap
  skipped; miner 6 proposals → 3 created, 3 exact-merged, no
  duplicate migration; sweep 2 judge 5 calls (1 parse failure);
  migrations and dead-module removal ready, five removals blocked,
  JK-2005 completed by working agent with codebase tests 4/4;
  search ranks the single legacy-field removal first; sweep 3
  judge 2 calls (1 parse failure) splits/links the resolution with
  no work-state changes. Final work: 5 blocked, 3 ready, 1 done.
  Edge census: about 57, contradicts 3, duplicates 6, justifies 20,
  related 18, split_from 24. local model shutdown verified, no listener.
- Final-code reruns: local model longitudinal v4 **33/33, 82 calls**
  (judge 60, splitter 13, triage 1, miner 8), identical score/call
  count to v3; external v4 (`local-raytracer-v4.json/.md`)
  **251 model calls excluding replay** (explorer 4, judge 143,
  splitter 52, triage 21, miner 31), 207 embedding texts, same
  38-entity/96-observation/31-work/258-edge graph shape, same three
  true-rename merges, same three contradictions, only PointLight
  removal blocked, repeat sweep stable, replay 0/40 flips,
  concurrent writes 32/32, claims exactly one winner, stale
  suppressed, generation-2 work separate. local model shutdown verified:
  no listener, no model-server process.

## Verdict after v3/v4 fixes

Evidence **strengthened the architecture, weakened the unqualified
practicality claim**. Identity, contradiction materiality, stale
suppression, generation-scoped work, concurrent writes/claims,
repeat-sweep idempotence, and verdict replay survived a real,
non-planted codebase and adversarial probes. Economics improved
materially from baseline but remain high, work precision still needs
human cleanup, and explorer recall missed important semantic issues.
This is one small, single-author, single-language, test-free repo;
probes were authored after inspection and no cost-matched baseline
or ablations were run. Success is therefore weak evidence of
generality. The failures found were strong evidence and drove
general fixes, which is the main value of the trial.
