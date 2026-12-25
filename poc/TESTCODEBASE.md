# End-to-end test on a planted-issue codebase (2026-12-24)

## Rule: full simulation on every change (2026-12-25)

Every change to Ceres — schema, edge vocabulary, sweep/miner/judge
logic, prompts — requires a full end-to-end simulation run before it
counts as tested: the local model filling **all** model roles
(explorer, sweep judge, triage bit-flip, miner, working agent) over
this planted test codebase, scored against `GROUND_TRUTH.md`, with a
second sweep for idempotence and an edge-type census. Unit tests +
stub demo are necessary but **not sufficient**. (Origin: the Dec 25
edge-vocabulary reduction initially shipped with the local-model e2e
skipped; this rule closes that gap.) Record each run dated below
with scores vs ground truth and vs the previous run. The 2026-12-25
run at the end of this file is the first under the rule.


"Can we test our demo on an actual codebase... script a local model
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
  `worth_mining` bit per entity (keyword heuristic or a local model yes/no);
  stronger miner (a local model rich prompt in PoC, small/cheap remote model interface
  in production) proposes work with justification edges + preconditions.
  Miner proposes only; never ready directly from the fuzzy lane.
- `poc/tests/test_suite.py` — 9 deterministic tests (hash embedder,
  stub judge/miner): sync states+idempotence, word cap, intake,
  derivation blocked→ready, sweep idempotence, temporal resolution +
  as-of, hybrid-search identifier case, triage+mine, lifecycle.
  One command: `python3 poc/tests/test_suite.py`. `demo.py` unchanged
  alongside.

## Run it

```sh
pip install -r requirements.txt   # from repo root
python3 poc/tests/test_suite.py   # unit suite, no LLM needed
# end to end (needs an OpenAI-compatible LLM endpoint):
export CERES_LLM_BASE_URL=http://127.0.0.1:11434/v1
export CERES_LLM_MODEL=llama3.1
python3 poc/scripts/run-all.py
# or step by step:
PY=python3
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

## Results (local machine, 2026-12-24, BGE-M3 + a local model, ~8.5 min wall)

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

## Re-run with work dedup + policy fix (local machine, 2026-12-24 late)

Work-item dedup (exact identity key + fuzzy search/judge, miner
prevention + sweep lane) and the abandon-on-permanent policy fix
built in; suite now 14 tests. Full pipeline re-run (BGE-M3 +
a local model, ~13.7 min; sweep judge calls 49 + 24, 0 parse failures):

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

a local model shut down after; verified no listener/process. 

## Full simulation run (local machine, 2026-12-25, first under the rule)

A local model in **all** model roles against the new 6-edge vocabulary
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
   worth-mining (high recall), `llm_ask` None-guarded.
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
- **Triage (local-model bit-flip)**: 6/9 flagged. Correct skips: trap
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

Local model shut down after; verified no listener/process.
