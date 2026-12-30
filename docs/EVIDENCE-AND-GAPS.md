# Evidence and gaps: is the approach working?

*Written 2026-12-29 and updated after the first external-validity
trial the same day. Short answer: the architecture is internally
coherent, mechanically sound on designed scenarios, and survived
first contact with one real, non-planted codebase after several
general bugs were found and fixed. It is not yet proven practical
or general: economics and work precision remain weak, and one small
repository cannot establish field performance. Those claims stay
separate below.*

## How to read the scores

A 33/33 longitudinal score means: on a 90-day scenario whose
checkpoints we wrote, with planted issues we chose, judged by a
model whose prompts we tuned against earlier failures of the same
scenario, the system now behaves as intended. That is real
evidence of internal consistency and of the mechanisms working
together. It is weak evidence about any codebase, agent fleet, or
observation stream we did not design. Every fix below was driven
by a checkpoint failing; the checkpoints are the specification we
wrote for ourselves. Treat scores as regression tests, not as
field results.

## (a) Proven by current simulations and first external trial

These have direct, dated, reproducible evidence in
`docs/SIMULATION.md`, `poc/TESTCODEBASE.md`, and
`poc/longitudinal-results/`:

- **The two halves coexist.** Structured ID-keyed sync (golden
  path) and fuzzy observation mining share one graph; an agent
  observation ("knob X is permanent") correctly abandons
  structured removal work without corrupting the structured lane.
- **Embeddings are a candidate generator, not a decider.** Measured:
  similarity ranks the opposite recommendation above the true
  duplicate often enough that embedding-only dedup would merge
  contradictions. Judge-on-shortlist is necessary, not decorative.
- **Duplicate/contradiction handling at claim level.** Bundled
  observations split into atomic claims; shared sub-claims merge,
  unique sub-claims survive, bundled contradictions edge at claim
  level and block work, resolution invalidates only the keep
  claims. (G4, 2026-12-29.)
- **Temporal behavior.** Stale documents do not resurrect completed
  work; genuine reintroduction creates fresh episode work;
  as-of queries distinguish then-belief from now-belief.
- **Claiming safety.** Blocked work cannot be claimed; double-claim
  is rejected with the first claimer kept; leases expire.
- **Idempotence and zero-cost no-change cycles.** Repeat sweeps
  make no decisions and no model calls; unchanged entities cost
  zero triage/miner inference (dirty tracking).
- **Model-outage behavior (G6, 2026-12-29).** Judge/miner/triage
  unavailability defers loudly, preserves pending state, never
  caches transport failure as a verdict, and a recovery sweep
  completes the deferred work. Fault-injection tests, not just
  code inspection.
- **Economics are measurable and bounded on these corpora.** Call
  counts by role, verdict distributions, and pruning counters are
  recorded per run; deterministic lanes (exact identity, exact
  text, obviously-atomic pre-filter, inactive-pair skipping,
  signal-first triage, dirty-tracked mining) remove model calls
  without changing designed-scenario outcomes.
- **First external contact did not collapse the mechanisms.**
  On `maintainers-java-raytracer` (97 commits, 41 Java files, ~3,054 LOC,
  no tests; detail in `poc/external-results/README.md`), four
  concurrent explorers found real defects, lookalike entities did
  not merge, true renames merged to current canonical identity,
  material remove-vs-keep contradiction blocked removal while
  non-material derived-detail disagreement did not freeze the
  shared fix, stale claims were suppressed, reintroduction created
  generation-2 work, concurrent writes were 32/32, concurrent
  claims had exactly one winner, repeat sweep cost zero calls, and
  fresh replay flipped 0/40 sampled verdicts. This proves the
  mechanisms can operate outside the planted corpus; it does not
  prove recall, precision, or economics at field scale.
- **External failures were architectural, not checkpoint-shaped.**
  Baseline over-splitting, description-similarity entity merging,
  wrong canonical rename direction, scoped-evidence generalization,
  generation-blind work identity, contradiction-materiality
  blindness, qualified/unqualified alias rejection, and
  migration-blocking contradictions each produced a general fix
  plus regression tests. Suite 64 → 80.

## (b) Merely plausible

Reasonable extrapolations with indirect support only:

- **A cheap remote judge (Sonnet-grade or below) would outperform
  the local model** on verdict quality and probably on cost per
  correct verdict. Plausible from general model capability; never
  measured here. Prompt sensitivity could also invert it.
- **The similarity floor (0.6, BGE-M3) generalizes** to other
  corpora of similar maintenance text. Calibrated on one corpus;
  duplicate/contradicts similarity distributions elsewhere are
  unknown.
- **Entity partitioning keeps dedup tractable** as entity count
  grows, because most claims carry or acquire an entity link.
  Depends on link recall in the wild (see below).
- **Agents will write observations of roughly the quality the sim
  assumes** — specific, entity-naming, claim-shaped. Real agent
  notes are often vaguer, longer, and more hedged.
- **`justifies` edges earn their keep** at larger scale. Current
  evidence favors keeping them (family resolution and
  contradiction blocking use them), but the counterfactual —
  prose-only justification with claim-level blocking done another
  way — has never been built and compared.

## (c) Severe unproven risks

Each of these could materially weaken or kill the approach in a
real deployment. None is answered by current evidence.

1. **External validity beyond one small repo.** The raytracer
   trial removes the "only planted evidence" objection, but it is
   one small, single-author, single-language, test-free codebase.
   Probes were authored after inspecting it, explorers were given
   territories, and no cost-matched single-agent baseline or formal
   ablations were run. Larger, multi-author, multi-language,
   actively changing repositories remain untested. Success here is
   weak evidence; the failures found were stronger evidence.
2. **Judge reliability and calibration at scale.** External
   replay flipped 0/40 sampled verdicts in each of three runs, and
   no lookalike merges occurred, but that is stability on a small
   sample, not an error-rate measurement. We still lack hand-labeled
   pair sets, confidence-vs-accuracy calibration, inter-run variance
   over larger corpora, and false-duplicate/false-contradicts rates.
   A 2% false-duplicate rate would be corrosive over 100k pairs even
   though wrong merges are deletable assertions in principle.
3. **Economics and work precision.** External model calls fell
   323 → 251 excluding verdict replay after fixes, but that is still
   roughly 10.5 calls per conservatively adjudicated distinct
   actionable item on a ~3k-LOC repo, with duplicate/conflicting/
   questionable work remaining. Judge volume dominates; splitter
   retries offset split-quality gains. Claim volume, entity fan-out,
   and re-judging after edits could still grow superlinearly.
   Cost per *correct* verdict, including wrong ones and human
   cleanup, is not yet competitive evidence.
4. **Semantic ambiguity and nondeterminism.** "Deprecated",
   "permanent", "still reads it" have context-dependent meanings.
   Prompt-versioned judge cache keys and replay sampling now exist,
   and contradiction materiality is explicit, but README-vs-code
   contradiction recall still failed in the external trial
   (related, not contradicts), dual-SAH semantics were missed, and
   model/prompt changes can still invalidate cached beliefs in ways
   only replay audits would catch.
5. **Entity identity under change.** External rename probes and
   history-derived aliases now merge correctly, and distinct exact
   identifiers are guarded against description-only merging.
   Qualified/unqualified aliases merge; differently qualified names
   do not. Still unproven: moves with simultaneous semantic change,
   copy-paste divergence, generated code, same-name entities across
   modules, and identity through long refactor chains. Identifier
   blindness remains the easiest place to merge wrongly.
6. **Observation quality, trust, and poisoning.** The sim assumes
   honest, competent observers. A confused or adversarial agent
   can inject false "permanent, never remove" claims that block
   legitimate work, or false deprecations that generate harmful
   work. Trust weighting by source is designed-for but unbuilt;
   there is no quarantine, rate limit, or reputation mechanism.
7. **Concurrency and distributed consistency.** Concurrent
   observation writes and claims now have external-trial evidence in
   one WAL-mode SQLite database. A real deployment may have many
   stores, clock skew, and partitions; nothing proves the invariants
   survive distribution. The executable spec remains single-node.
8. **GC / archive (G7) and roll-ups (G8).** Nothing is ever
   deleted, by design — which means unbounded growth of
   observations, edges, and judge cache. No archive policy, no
   compaction proof, no measurement of query degradation over
   years. `part_of` roll-ups (entity hierarchies) are unbuilt, so
   "everything under service X" questions have no answer yet.
9. **Safe work execution.** The graph proposes and blocks work; it
   does not prove the work is safe to *do*. A ready work item
   means "no known contradiction", not "removal is correct".
   Blast-radius analysis, canary/rollback integration, and
   human-approval policy are entirely outside current evidence.
   The failure mode that matters most — an agent confidently
   executing wrong work the graph blessed — is untested.

## What would falsify or materially weaken the approach

Concrete evidence that should change our minds, in rough order of
decisiveness:

- **Real-codebase trial failure at larger scale:** the first
  raytracer trial did not falsify the architecture, but duplicate/
  conflicting work and economics were above the desired gate before
  fixes and remain imperfect after. If larger real repositories show
  wrong merges, missed contradictions, or cleanup rates humans must
  constantly service, the core premise is falsified in current form.
- **Judge error-rate measurement:** hand-label a few hundred
  real pairs; if false-duplicate or false-contradicts rates at
  operating confidence exceed ~1–2%, or confidence is
  uncalibrated, the judge-on-shortlist design needs a different
  decider (human review queue, ensemble, structured evidence).
- **Economics blow-up:** if judge calls per new observation grow
  with corpus size instead of staying ~constant, or cost per
  resolved work item exceeds the human triage it replaces, the
  mining sweep is not practical as designed.
- **Identity collapse:** if rename/move-heavy history fragments
  entities faster than fuzzy linking rejoins them, dedup
  partitioning fails and duplicates return — the original problem
  reappears inside the solution.
- **Poisoning/trust incident:** a single bad observer materially
  blocking or generating work, with no mechanism to contain it,
  would show the trust model is load-bearing and missing.
- **Verdict instability:** re-running the same corpus after a
  model/prompt change flipping a material fraction of cached
  verdicts would mean the graph's beliefs are not stable enough
  to build work on without versioning.

## Bottom line

Working: mechanisms, invariants, temporal behavior, identity
guards, contradiction materiality, and failure behavior on designed
scenarios plus one real codebase. Weakened: the practicality claim.
External economics improved 323 → 251 model calls excluding replay,
but work precision and explorer recall still need human cleanup and
important semantic issues were missed. Not yet proven: larger real
codebases, judge error rates/calibration, cost-matched advantage
over a single agent, trust/poisoning, distributed consistency,
GC/roll-ups, and safe execution. The next evidence that matters is
a larger held-out trial with cost-matched baselines and ablations,
not another self-designed checkpoint.

## Ceres Lite (2026-12-29)

Direction change: full Ceres is done as a direction, retained as
lessons learned (`LESSONS-LEARNED.md`). Ceres Lite (`poc/lite/`,
`LITE-DESIGN.md`, `LITE-ONE-PAGER.md`, `LITE.md`) is the
stigmergic-core candidate. Headline LocalModel/BGE-M3 evidence:
arbitrary-observation pairs 29/30 with 0 false merges/splits;
raytracer replay 136 non-explorer consolidation calls excl. replay
vs full Ceres 247 on identical explorer input, comparable candidate
noise; standing full sim clean-ish at 49 calls with idempotent
second consolidation; longitudinal v1/v2 exposed uncached work-fuzzy
judging, temporal-supersession, and mined-precondition bugs (fixed;
v3 rerun pending at writing). Observation writers must never read
Ceres data (feedback-loop lock-in); decay is simple TTL/cooldown,
soft-flag only. Remaining gaps unchanged in kind: larger held-out
validity, judge calibration, precision, trust/poisoning, distributed
consistency. Next evidence: longitudinal v3, shortlist-vs-agent-only
clustering economics, larger realistic trial with dummy workflow
outcomes in the loop.

## Agentic consolidator + Task D (2026-12-29)

- Fully agentic consolidator is the primary Lite path; fixed-sequence
  pipeline retained as comparison baseline only.
- Acceptance A fixtures (small summaries-first zero semantic search;
  large buried match + opposing claim + high-impact singleton + repeated
  weak defer) pass scripted; local-model runs pass large fixture and
  usually small (one run deferred instead of dispatching — variance
  recorded, playbook tightened).
- Acceptance B: six atomic observations, cap two/pass, restart between
  passes, unclustered 4/2/0, fourth pass zero model work — regression test.
- Acceptance C: cluster-owned dispatch reservation, crash-after-remote
  reuse, two work rows one cluster, not_yet, cooldown, epoch-2 —
  regression test.
- Acceptance D: overlapping-observer frozen replay, raw vs pipeline vs
  agentic, blind review. Agentic local-model economics poor at this
  scale (21.6k tokens/verified issue vs raw 305); coverage 15/23 vs raw
  23/23. See docs/LITE.md. Stronger model / larger volume unmeasured.
- Composite external link (`external_namespace` + `external_link_id`,
  both optional, composite-unique, idempotent insert, namespace list,
  observation→cluster→workflow chain query, cluster of one until
  reinforced) implemented with tests/demo.
