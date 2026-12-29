# Evidence and gaps: is the approach working?

*Written 2026-12-29, in response to the direct question: is this
working, or do severe gaps remain? Short answer: the architecture
is proven to be internally coherent and mechanically sound on
scenarios we designed; it is not yet proven to work on reality.
Those are different claims, and this document keeps them separate.*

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

## (a) Proven by current simulations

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
- **Economics are measurable and bounded on this corpus.** Call
  counts by role, verdict distributions, and pruning counters are
  recorded per run; deterministic lanes (exact identity, exact
  text, obviously-atomic pre-filter, inactive-pair skipping)
  remove model calls without changing outcomes on the sim corpus.

## (b) Merely plausible

Reasonable extrapolations with indirect support only:

- **A cheap remote judge (small/cheap remote model) would outperform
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

1. **External validity.** All evidence comes from a planted
   codebase and checkpoints we designed, then tuned against.
   This is the single largest gap. A system can pass every
   self-written checkpoint and still fail on the first real
   repository, where issues are not planted, naming is
   inconsistent, and nobody wrote the ground truth.
2. **Judge reliability at scale.** Verdicts are sampled from a
   nondeterministic model. We measure checkpoint outcomes, not
   verdict error rates. A 2% false-duplicate rate is invisible in
   33 checkpoints and corrosive over 100k pairs: wrong merges are
   deletable assertions in principle, but nobody may notice to
   delete them. False-contradicts similarly blocks work silently.
   We have no calibration curve (confidence vs accuracy) and no
   inter-run variance measurement.
3. **Economics at scale.** Call counts are proven for ~90 days of
   one small scenario. Pair generation is shortlist-bounded per
   claim, but claim volume, entity fan-out, and re-judging after
   edits could make judge volume grow superlinearly in a real
   fleet. Cost per *correct* verdict — including the cost of
   wrong ones — is unmeasured.
4. **Semantic ambiguity and nondeterminism.** "Deprecated",
   "permanent", "still reads it" have context-dependent meanings
   the judge resolves by vibe. The same pair can flip verdicts
   across model versions or prompt edits, invalidating cached
   verdicts in ways we cannot detect. There is no verdict
   versioning/replay story yet.
5. **Entity identity under change.** Renames, moves, code
   generation, and copy-paste create entities that are the same
   thing with different IDs, or different things with the same
   name. Fuzzy linking (G2) handles description-only claims on
   the sim corpus; identity through refactors — the normal state
   of a real codebase — is untested. Identifier blindness
   (near-identical text differing only by ID scores ~0.99
   similar) makes this the easiest place to merge wrongly.
6. **Observation quality, trust, and poisoning.** The sim assumes
   honest, competent observers. A confused or adversarial agent
   can inject false "permanent, never remove" claims that block
   legitimate work, or false deprecations that generate harmful
   work. Trust weighting by source is designed-for but unbuilt;
   there is no quarantine, rate limit, or reputation mechanism.
7. **Concurrency and distributed consistency.** Claiming is atomic
   in one SQLite database. A real deployment has many writers,
   possibly many stores, clock skew, and partition behavior.
   Nothing here proves the invariants survive distribution; the
   executable spec only proves them single-node.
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

- **Real-codebase trial failure:** point the system at a real,
  messy repository with concurrent agents and no planted ground
  truth; if duplicate work, missed contradictions, or wrong
  merges appear at rates humans must constantly clean up, the
  core premise (agents can maintain this graph cheaper than
  humans) is falsified in its current form.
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

Working: the mechanisms, invariants, and failure behavior, on
designed scenarios, with measured economics. Not yet working —
because not yet tested — everything that depends on reality being
messier than our checkpoints: real codebases, real agent
observations, judge error rates, identity through refactors,
trust, scale, and safe execution. The next evidence that matters
is not another checkpoint; it is a trial the authors did not
design the answer to.
