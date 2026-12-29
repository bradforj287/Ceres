# Knowledge Graph for Agent Maintenance Work — Design

*Status: proof of concept, Dec 2026. Companion code: `constellation-lab/`
(embedding experiment) and `poc/` (working system demo).*

## Mission: executable specification (locked in Dec 29, 2026)

Ceres is a **validated reference implementation / executable
specification**. The P0 — and the point at which the mission
concludes — is an artifact that:

1. **Proves the architecture** end to end (structured golden path +
   fuzzy observation mining sharing one graph).
2. **Measures practicality**: inference economics by role, latency,
   failure behavior, idempotence — with dated simulation evidence,
   not assertions.
3. **Eliminates load-bearing ambiguities**: every design question
   that would change an implementer's decisions is answered in the
   docs or explicitly parked with the evidence for/against.
4. **Packages the evidence and design rationale** so a real
   implementer can rewrite the system for their own stack (the
   expected path: a hyper-customized internal stack will not run
   this code as-is, and is not asked to).

Explicitly **out of scope** unless separately approved: packaging,
installation, downloadable-library concerns, stable public APIs,
hosted-service/product polish, and making Ceres run as-is for
adopters. Optimize instead for invariants, algorithms, schemas,
simulations, failure modes, inference economics, and portability
rationale. Going further than the executable specification is not
opposed — it is simply outside the current mission.

## The golden example

> "The golden example is feature flags being added to the system. Then a
> generic observation database that can be mined for other maintenance
> ideas that generate additional work items."

The system has two halves, and they are deliberately different in kind:

1. **The golden / structured path.** Feature flags (feature-flag system) are added to
   the system through a structured sync: one entity per knob, keyed by its
   existing unique ID, plus a removal work item created by rule.
   Deterministic, ID-keyed, no judgment involved. This is the proven,
   well-defined workload, and the graph must serve it at least as well as
   today's bespoke flag database does.
2. **The generic / fuzzy path.** A generic observation database. Agents
   doing their daily work drop observations into it whenever they stumble
   on something — a deprecated field, a dead table, a stale config — in
   whatever words they happen to use. That database gets **mined**: an
   offline sweep dedupes, links, clusters, and judges the observations,
   and extracts additional maintenance work items beyond flag removal.
   The observation DB is ore; the sweep is mining/refining step; work
   items are the extracted value.

Everything below exists to make those two halves share one graph without
either compromising the other: the structured path keeps its determinism,
the fuzzy path keeps its flexibility, and the sweep reconciles them (an
agent observation "knob X is permanent" against a structured work item
"remove knob X" resolves to: abandon the work item, keep the knowledge).

## The problem

Today there is a bot with a bespoke database of rollout flags. Each flag
has a unique identifier; tools fetch flag information by that ID; agents
match flags against code, do the removal diff work, and the row goes away
when the flag does. That works because there is exactly one kind of work
and everything is keyed by a canonical ID.

The goal is a more generic knowledge graph that can be reused for that
well-defined work *and* for the long tail of maintenance work agents
discover incidentally. The hard part is not storing observations — it is
that multiple observations, written by different agents in different
words, often refer to the same thing. Two nodes that really mean the same
thing need to be recognized, linked, and eventually garbage-collected:
merged, pruned, kept clean. And the dangerous failure mode is merging
things that *don't* mean the same thing — above all, merging a
recommendation with its opposite.

## What the embedding experiment showed

`constellation-lab/` tested the obvious tool for duplicate detection:
embedding models. 100 invented findings across 20 initiatives, each with
an original, a paraphrase-duplicate (same change, same target, same
conditions, different words), a related task, a blocker, and an opposing
recommendation. For each of the 40 paired rows, rank the other 99 by
similarity and see where the true twin lands.

Headline results (full table in `constellation-lab/RESULTS.md`):

| Method | Rank 1 | Top 3 | Top 10 | Median partner rank |
|---|---|---|---|---|
| MiniLM-L6-v2 | 6/40 (15%) | 18/40 (45%) | 40/40 (100%) | 4.0 |
| BGE-small-en-v1.5 | 10/40 (25%) | 23/40 (57.5%) | 39/40 (97.5%) | 3.0 |
| TF-IDF (keyword) | 1/40 (2.5%) | 4/40 (10%) | 10/40 (25%) | 18.5 |

The telling detail: both embedding models put a same-initiative finding
at rank 1 in 40/40 queries — but that top hit is usually the *opposite*
(MiniLM 19/40, BGE 24/40). The opposite outranked the true duplicate in
roughly three quarters of queries. "Remove the disk fallback in
PreviewReader" and "Keep the disk fallback in PreviewReader" share almost
every word and concept; to an embedding model they are nearly the same
sentence. The paraphrase, which deliberately uses different words, looks
*less* similar despite meaning the identical thing.

**Similarity measures aboutness, not intent.** Negation and stance barely
move the vector. Keyword search is not even adequate for shortlisting
(true twin in top 10 only 25% of the time), so embeddings are doing real
work — just not final-decision work.

### Candidate generator vs dedup decider

That distinction is the load-bearing conclusion:

- A **dedup decider** — similarity above a threshold, automatically merge
  — is ruled out. You would regularly merge a node with its opposite.
  For a knowledge graph that is catastrophic: the graph would then assert
  both "do X" and "don't do X" as one node, and garbage collection would
  delete the wrong thing.
- A **candidate generator** — similarity search produces a shortlist of
  ~10 nodes that *might* be duplicates, and something smarter makes the
  call on those 10 — is essentially perfect at its job here (100% top-10
  recall) and nearly free (~2 ms/query locally).

So the pipeline is two-stage: **embeddings for recall, a judge for
precision.** And the judge's verdicts are richer than a merge bit: typed
edges — *duplicates*, *contradicts*, *blocks*, *related* — which is
exactly what garbage collection needs, because a contradiction edge and a
duplicate edge call for opposite cleanup actions.

### Which embedding model?

The model is pluggable (`--model`) everywhere in this repo. Extended
comparison across additional small public models is in
`constellation-lab/RESULTS.md`; the short version is recorded there with
a recommendation. The architectural point does not depend on the winner:
any of these models is a fine candidate generator, none is a decider, and
the choice is a speed/quality knob to revisit as models improve.

One hard constraint from the 500-word cap (below): the chosen model must
natively cover ~670 tokens. That rules the classic 512-token models
(MiniLM, BGE-small/base, mpnet, e5-small) in only if the cap drops to
~350 words. The bake-off therefore includes a long-context model
(BGE-M3, 8192 tokens) and the recommendation logic is: pick the
best-ranking model whose window covers 500 words natively; fall back to
350-word cap + 512-token class only if long-context models rank poorly.

**Extended run (2026-12-24, full table in RESULTS.md): the 500-word-cap
branch holds.** BGE-M3 — the only long-context model tested — ranks
near the top of the slate (R@1 12/40, R@3 24/40, R@10 39/40, median
partner rank 3.0), essentially tied with BGE-base and clearly ahead of
MiniLM, so there is no ranking penalty for keeping the 500-word cap.
**Recommendation: BGE-M3** (1024-dim, 8192-token window, ~71 texts/s
encode and ~39 ms warm query on a local machine — irrelevant costs for an
offline sweep). The one better ranker was mxbai-embed-large-v1
(R@3 32/40, median rank 2.0, opposite-outranks down to 21/40), but its
window is 512 tokens: adopting it means dropping the cap to ~350 words,
and it is also the slowest model tested (~8 texts/s). That trade is
available if ranking quality ever matters more than the cap; at n=40
the BGE-M3-vs-mxbai R@3 gap (24 vs 32) is large enough to be probably
real, while differences among BGE-small/base/M3/e5 at R@3 (23–26) are
within noise. Even mxbai does not separate duplicate from opposite
(opposite still outranks in 21/40), so the candidate-generator/judge
split is unchanged by any of these choices.

#### Decision record: the two finalists (2026-12-24)

The bake-off boiled down to exactly two models in contention. Recorded
here so the reasoning survives for future reference:

| | mxbai-embed-large-v1 | BGE-M3 (chosen) |
|---|---|---|
| Window | 512 tokens (~385 words) | 8192 tokens (~6,100 words) |
| Cap it allows | ~350 words | 500 words (our cap) |
| Twin at rank 1 | 14/40 (35%) | 12/40 (30%) |
| Twin in top 3 | 32/40 (80%) | 24/40 (60%) |
| Twin in top 10 | 40/40 (100%) | 39/40 (97.5%) |
| Median twin rank | 2.0 | 3.0 |
| Opposite outranks twin | 21/40 | 26/40 |
| Encode speed (mini) | ~8 texts/s | ~71 texts/s |

**Why the window matters.** The 500-word cap on embedded free-form
text (observations, entity descriptions, work-item text) is ~670
tokens at ~1.3 tokens/word. A model whose window is smaller than the
text silently truncates the tail — the embedding then represents only
the beginning of the observation, and anything stated late (often the
condition or the identifier that matters) is invisible to search. So
the model's window must cover the cap with headroom; this is a hard
constraint, not a preference. 512 tokens is the industry norm for
this model class (MiniLM 256, mpnet 384, BGE-small/base and e5-small
512); long-context embedders like BGE-M3 are the newer exception.

**How much better mxbai actually is.** The rank-1 gap (14 vs 12) is
noise. The real gap is top-3 shortlist quality (80% vs 60%): mxbai
packs the true duplicate into a shorter shortlist, so a judge
reviewing top-3 catches more duplicates per call. At top-10 the two
are tied (40 vs 39), so mxbai's edge is judge-call *efficiency*
(roughly 2–3x fewer calls at equal catch rate with a tight
shortlist), not final-decision accuracy — the judge decides either
way. Neither model separates duplicate from opposite reliably
(both >50% opposite-outranks), so the candidate-generator/judge
split holds regardless.

**Why BGE-M3 was chosen.** The sweep is an offline batch process, so
judge calls are nearly free and shortlist efficiency is worth little;
the 500-word observation room is worth more. BGE-M3 keeps the cap
with 10x window headroom at negligible ranking cost.

**When to revisit.** If real observations turn out to run well under
350 words, or judge calls become the bottleneck (much larger graph,
tighter sweep cadence), flip to mxbai and drop the cap to ~350
words: it is a one-line config change plus re-embedding everything.
Also revisit when a long-context model with mxbai-class ranking
appears — that would dissolve the trade entirely.

**Judge deployment note (2026-12-24).** The PoC judge is
a local model, but in a production deployment,
the final judge will be a cheap remote model,
not a local one. The judge interface is pluggable (`--judge`) for
exactly this reason. Implications: judge-call cost becomes a real
(but small) line item, which strengthens the case for verdict
caching, clustering before judging, and tight shortlists — and
slightly weakens the "judge calls are free" argument in the
BGE-M3-vs-mxbai decision above. Revisit that trade if/when the remote
judge lands. Latency remains irrelevant (offline sweep).

**Technical-text note (probed 2026-12-24).** The bake-off findings
were already codebase-flavored, so the ranking above is the
technical-terminology ranking. Two probes: same claim with identifier
spelled differently (`legacy_user_id` vs `legacyUserId`) scored
0.85–0.92 across models (recognized); identical text differing only
in ID (`JK-1003` vs `JK-1004`) scored 0.97–0.995 (not recognized —
embeddings are nearly blind to identifiers/values). Identity must
come from structured IDs and the judge reading the text, never from
similarity. Candidate guardrail for production: if both observations
name IDs and they differ, never auto-merge regardless of score.

## Architecture

Three paths, with the judge placed deliberately:

### Structured ingestion (the golden path)

Deterministic sync processes for well-defined domains — feature flags
today; schemas, configs, service catalogs tomorrow — read a structured
source of truth and upsert entities by canonical ID, creating/refreshing
work items by rule. No judge, no dedup problem: identity is authoritative
because IDs are canonical. Re-running a sync is a no-op (idempotent by
construction; verified in the PoC).

The structured system remains the source of truth for its domain. The
graph is a unifying layer over it, not a replacement database. What the
graph adds is context: agent observations attach knowledge to those
entities ("this knob is a permanent kill switch", "checkout latency
spiked after this rollout"), and the sweep reconciles the two feeds.

Work-item creation authority differs by path, and that is intentional:
structured sync **auto-creates** work items (deterministic trigger, e.g.
"rollout complete → removal work, blocked until +30 days"), while the
sweep only **proposes** work items mined from fuzzy observations.

### Write path (fuzzy observations): cheap, no judge

An agent makes an observation → embed it (milliseconds, local) → store
node + embedding + provenance. If the nearest neighbor is extremely
similar, return a "possible duplicate of #123" hint — but accept the
write regardless. Keep the working agent fast and dumb about graph
hygiene; prevention is nice, blocking is not.

### Read path: shortlist, consuming agent judges inline

When an agent queries the graph for context, embedding search pulls the
shortlist and the agent itself reads them — it is an LLM, it can tell
duplicate from opposite while using the results. No separate judge call;
the judgment rides along with work already happening. Exact lookup by
entity ID (the golden path's tools) works alongside fuzzy text search.

### Offline sweep / compaction: the garbage collector

Periodically — nightly, say — the sweep mines the observation ore:

1. Cluster/shortlist observations by embedding similarity (top-k per
   observation above a floor).
2. Judge candidate pairs with an LLM (see judge economics below),
   classifying duplicate / contradicts / related / unrelated.
3. Write typed edges with confidence and provenance. Mark duplicates
   (canonical view; data never deleted), flag contradictions for
   resolution, detect entity duplicates (`duplicates`).
4. Derive/propose work items from entities + canonical observations
   where rules apply.
5. Evaluate work-item preconditions; flip blocked → ready when satisfied.
6. Abandon work items whose intent was superseded (e.g. permanent
   determination), recording the reason as an edge.
7. Log every decision. Idempotent: a second run makes no new decisions
   (verdicts cached by pair hash).

Why not judge inline only, at write time? Hot-path cost and latency on
every observation; inconsistency across agents/prompts/moments (dedup
wants one consistent, versioned policy); no global view (an agent sees
its shortlist, not the graph — it cannot notice three nodes across three
teams referring to the same thing, and garbage collection is inherently
a whole-graph operation); and write-time-only dedup misses duplicates
that *emerge* later when two initiatives converge. Why not batch only?
Staleness — duplicates sit in the graph between sweeps, and an agent
might act on a node a sweep would have merged or contradicted. Hence
both: inline hints and read-path judgment for freshness, batch sweep as
the authority for merges.

Efficiency: naive dedup is O(n²) pair comparisons. Embeddings collapse
that to O(n·k) judge calls (each node judged only against its top-k
neighbors), clustering skips pairs inside already-merged clusters,
verdicts are cached by pair hash so unchanged pairs are never re-judged,
and only pairs touching changed nodes need fresh judgment. At plausible
agent-observation volumes (hundreds to thousands a day) this is trivially
cheap. At millions of nodes you add an ANN index (FAISS/HNSW) — same
architecture, faster shortlist.

### Judge economics

The judge does pairwise classification of short texts into four classes.
That does not need a frontier model: a small/cheap remote model is more than
enough, a Haiku-grade model probably is too, and offline batch processing
means latency doesn't matter and batch APIs halve the price. The judge
interface is pluggable, same as the embedding model.

The PoC tests the cheapest possible judge: **a local model**, the local model
served locally — free, private, and slow is fine offline.
Scorecard against the seed ground truth is in `poc/README.md` (filled in
from the actual run). If a local model is accurate enough on
duplicate-vs-opposite, the sweep costs nothing; if not, swap in a cheap
API model behind the same interface. A cross-encoder reranker is the
other candidate judge — purpose-built for pairwise relevance, milliseconds
locally — with the open question of whether relevance training has the
same aboutness bias (see open questions).

## Data model

One graph, two kinds of things: **things the world contains, and claims
about them** — plus the work derived from both. The current flag system
fuses all three into one row (the flag, its state, the removal task),
which is why facts like "permanent" and "wait 30 days" feel awkward
there: they are knowledge and scheduling facts living in a work-tracking
row. Separating them is what buys the flexibility.

### Entities

Durable things with identity: a feature flag/knob, a service, a schema
field, a config, a table, an endpoint. Each has a canonical ID; for
knobs it is the existing unique identifier, so tools that fetch by ID
keep working. Entities carry name + description, embedded so that
entity duplication can be detected (below). Entities are anchors: they
don't get duplicated, they get *referred to*.

**Entity duplication** happens anyway, one level up: one agent creates
`field:UserProfile.legacy_user_id`, another creates
`schema-field:legacyUserId` — same thing, two nodes. Same fix as
observations: embed name+description, shortlist suspiciously similar
entities, judge, write a `duplicates` edge designating one canonical.
Observations and work items pointing at the loser are redirected in
views, not rewritten — provenance preserved. Well-known entities with
stable IDs (knobs) mostly avoid this because agents look them up by ID;
fuzzy entities discovered by agents are where it bites. The sweep never
merges two structured-sync entities: identity there is authoritative.

### Observations

Claims made by an agent, human, or tool at a point in time: text, author,
timestamp, provenance (which agent run, what evidence — a diff link, a
log query), embedding, and optional `about` links to entities.
**Append-only and immutable.** This is the layer where duplicates happen,
and therefore the layer mining sweep cleans up. Immutability matters:
you never edit history, you supersede it. A duplicate observation drops
out of default views via a `duplicates` edge to the canonical one; it is
not deleted, so the audit trail survives.

### Work items

Units of actionable work: type (`flag-removal`, `field-removal`,
`migration`, `cleanup`, `investigation`, …), status lifecycle
(proposed → ready → claimed → in-progress → done / blocked / abandoned),
claimer, structured preconditions, links to entities and to the
observations that justify them.

Work items are **derived from** entities + observations (by structured
sync rules or sweep mining), not created by observing agents. One
observation might spawn three work items; three observations might
justify one. They are **cheap and disposable**: creating one, abandoning
one, creating another later are all normal and all logged. The durable
asset is the observation history on the entity.

Structured preconditions are what make "wait 30 days" and "blocked on
migration" first-class instead of polling: `not_before` dates,
`depends_on` other work items, `observation_condition` ("billing
migrated off this field"). A work item simply isn't *ready* — isn't
claimable — until its preconditions are satisfied, so agents only ever
claim actionable work. The 30-day rule itself becomes data (policy
applied uniformly by sync/sweep) instead of logic buried in each agent's
prompt.

### The 500-word cap on free-form text

Design decision: **500-word cap on everything free-form.**
It applies to all text that gets embedded — observation text, entity
name+description, work-item title+description — enforced at write with a
clear rejection, never silent truncation. Structured fields (IDs, status,
timestamps, provenance references) are exempt; they are not embedded.

The cap is a property of the embedding pipeline, not just of observations:
everything embedded must fit the model's window natively. 500 words is
roughly 670 tokens, which is why the embedding-model choice is constrained
(see below): the model must cover ~670 tokens without truncating, or the
cap must shrink to fit a 512-token-class model (~350 words). Three
rationales:

- **Atomicity.** One observation should assert one claim. A 2,000-word
  observation is a report, not a claim; it cannot be cleanly duplicated,
  contradicted, or superseded. The cap forces splitting into atomic
  observations that the sweep can actually reason about. The cap alone
  did not deliver atomicity in practice (2026-12-25 e2e: explorers
  bundled claims well under the cap, duplicate merges were zero,
  contradictions never edged), so since 2026-12-29 the sweep also
  *enforces* it: a split pass decomposes bundled observations into
  atomic child claims before judging. Write path stays cheap;
  decomposition is garbage collection, like dedup. Children are
  materialized nodes (not pairwise sub-claim verdicts) so a partial
  contradiction can be resolved without invalidating true sibling
  claims.
- **Dilution.** An embedding is an average over the text. Long texts
  average away the signal — a deprecated-field claim buried in three
  paragraphs of unrelated context will not shortlist against its twin.
- **Truncation.** Text past the model's window is invisible to similarity
  search. Silent truncation would make the graph lie about what it
  contains; rejection at write makes the limit explicit and actionable.

Entity descriptions should normally be a sentence or two — the cap there
is a blob-catcher, not a target. Same for work-item titles.

### Edges

Typed, directed, and carrying provenance. **Edge policy (2026-12-25):
a minimal core + free-form descriptive overflow.** The intuition: either
keep the typed vocabulary tiny, or make it all free-form. We do both,
split by whether code branches on the type:

- **6 core types** — fixed vocabulary, deterministic behavior hangs off
  these: `about` (observation/work → entity), `justifies`
  (observation → work), `duplicates` (alias → canonical; same kind on
  both ends — observation, entity, or work), `contradicts`
  (observation → observation), `depends_on` (work → work), and
  `affects` (observation → work; the state-change edge, evidence carries
  `effect: abandoned|unblocked|completed` plus the reason, so
  why-abandoned vs what-unblocked stays queryable). Core endpoint kinds
  are validated at write, so a descriptive assertion cannot spoof a
  behavioral edge.
- **Descriptive types** — free-form names agents invent as needed
  (`owned_by`, `part_of`, `introduced_in`, `related`, …), stored with
  the same provenance and validity window, searchable and visible in
  the UI, but **no code path branches on a descriptive type string**.
  This avoids synonym sprawl in the behavioral vocabulary (the duplicate
  problem one level up) without forcing a schema change for every
  relationship an agent notices. A descriptive type that proves
  load-bearing is **promoted to core deliberately**: add it to
  `CORE_EDGES`, branch on it, test it.

Every edge records who asserted it (agent, structured sync, sweep
judge, rule, human), when, and with what confidence. Contradiction
resolution needs no separate `supersedes` edge: the closed
`contradicts` edge carries the resolution record (winner, loser,
resolved_by, resolved_at) in its evidence, alongside the loser's closed
validity window — fully reconstructable, one less type.

Judge verdicts land as edges — which means **a wrong merge is just a
wrong edge you can delete, not destroyed data.** That safety property is
what makes automated garbage collection acceptable.

## Worked examples

### (a) Deprecated field: `UserProfile.legacy_user_id`

An agent working on something unrelated notices the field is deprecated,
still read by billing-service, removable once billing migrates to
`account_id`. It writes one observation (O1), linked `about` the field
and the service, and goes back to its actual job. A week later another
agent notices the same thing in different words (O2) — a duplicate,
neither agent aware of the other. A third observation (O3) argues the
field must be kept indefinitely for audit joins — a contradiction.

The mining sweep shortlists O1/O2/O3 together (embeddings find the
cluster; they cannot rank it), the judge classifies O1↔O2 duplicate,
O1↔O3 contradicts, and the sweep writes those edges, marks O2
duplicate-of O1, and flags the contradiction rather than silently
picking a winner. It also catches that O2's author invented a second
entity for the field (`schema-field:legacyUserId`) and writes `duplicates`
to the canonical entity.

Then work derivation: entity + canonical observation (deprecated,
removable after billing migrates) + no existing work item → propose
"Remove deprecated field UserProfile.legacy_user_id", born **blocked**
on the precondition "billing-service migrated off legacy_user_id". No
agent wastes a turn claiming it early. When billing migrates and an
observation lands saying the field has zero readers, the next sweep
flips the work item to **ready**. An agent claims it, does the diff, and
completion writes a resolution observation. The entity's history reads
as a clean story: deprecated → duplicates merged → contradiction flagged
→ work proposed → blocked → unblocked → removed. Every step auditable,
every automated decision reversible.

### (b) Permanent knob

The structured sync creates knob entity JK-1002 and, rollout being
complete, a removal work item. An agent determines it is a permanent kill
switch, confirmed with the owning team, and writes that observation.
The sweep abandons the removal work item with an `affects` edge (`effect: abandoned`) to
the determination observation. The work item closes; the *knowledge*
persists on the entity, so the next agent to look at JK-1002 sees the
permanent determination with provenance instead of rediscovering it.
"Permanent" means "until a newer observation supersedes the
determination" — the right semantics, because permanent knobs
occasionally stop being permanent. (A knob the registry itself marks
permanent never gets a work item at all.)

### (c) Wait-30-days knob

JK-1003's rollout completes Dec 10. Policy: knobs are removable 30 days
after rollout completes. Sync creates the removal work item blocked with
`not_before: 2027-01-09`. It is not claimable, nobody polls it, nobody
has to remember. The first sweep on or after Jan 9 flips it to ready.
The rule is data applied uniformly, not prompt logic.

### (d) Blocked on migration

JK-1005 (old_billing_api) finished rolling out long ago, but two internal
clients still call the old endpoints. Its removal work item carries a
`depends_on` edge to the "migrate internal clients" work item. When that
migration completes, the sweep readies the knob removal automatically.
Dependency chains, not calendar reminders.

## Proof of concept

`poc/` implements the whole loop in SQLite (embeddings as blobs, cosine
in numpy — PoC scale): schema, library + CLI (add-entity, observe with
duplicate hint, query by ID and by text, propose/claim/complete/abandon,
sync-flags, sweep, stats), the seed scenario above plus knob scenarios
arriving via structured sync, entity duplicates, ~26 entities / ~46
observations / ~14 work items with cross-topic lookalikes, ground-truth
labels kept outside the DB for judge scoring, mining sweep with
pluggable judge (a local model first), and an offline `graph.html` UI with a
before/after-sweep toggle. `poc/README.md` has run instructions and the
measured scorecard.

Honest limitations: synthetic seed authored by the same author as the
evaluation (duplicates deliberately paraphrased, contradictions
deliberately vocabulary-sharing — absolute numbers will move on real
observations); one-sentence observations; precondition satisfaction is
keyword-grade; work derivation is one hand-written rule (deprecated
field), not a general miner; single-writer SQLite; no auth; timings are
single-run.

At production scale: ANN index or pgvector for shortlists; batch-API
judge with verdict caching (already in the design); multi-writer store
with the same schema; judge policy versioning and decision audit UI;
threshold calibration (below) to shrink judge volume; observation
retention/decay policies.

## Adopted from prior art (2026-12-24)

Reviewed against Mem0 and Zep/Graphiti (the established
embedding-shortlist + LLM-judge memory systems). Three features
adopted into the design. **Implemented in the PoC 2026-12-24:**
temporal validity and hybrid search, built and demo-verified;
entity summaries explicitly not built, deferred post-v1 as
documented in item 3:

1. **Temporal validity on edges/facts** (from Graphiti). Edges carry
   valid-from / valid-until timestamps; contradictions invalidate the
   old assertion rather than deleting it, so "what did we believe in
   March?" is answerable. Complements immutable observations and
   closed `contradicts` edges carrying the resolution record. Implementation: two timestamp columns on edges,
   set by the sweep when a contradiction resolves. Worked example:
   "checkout_v2 is dead code, remove it" (Dec 12) vs "checkout_v2 is
   a permanent kill switch, do not remove" (Dec 18) — same entity,
   high similarity, judge verdict contradicts (not supersession:
   neither claim is time-bounded); removal work blocks on the
   contradiction; resolution closes the loser's validity window and
   abandons/derives work with a reason edge, so the decision becomes
   durable knowledge that stops the argument recurring. Detection is
   the judge's pair classification (PoC: 9/9 contradictions caught,
   precision 0.75); resolution policy remains open question 2/5.
2. **Hybrid search: embeddings + BM25 keyword** (both systems).
   Embeddings are nearly blind to identifiers (JK-1003 vs JK-1004
   scored 0.97+); keyword search is exact on identifiers and weak on
   paraphrase. Fuse both signals for candidate generation and read
   path, so each covers the other's blind spot. Especially important
   for technical observations full of IDs, field names, and versions.
   Read-path only: no data-model change. Both indexes are derived
   over existing text and rebuildable; the feature can be added,
   tuned, or removed without migrating the graph. Primary caller is
   the explorer agent checking "has this been noted?" before writing
   — search quality at write time is dedup load at sweep time.
   *PoC implementation:* `kg.search()` / CLI `search` over
   observations + entities + work items; embedding cosine ranking and
   BM25 ranking fused by reciprocal rank fusion (k=60), per-signal
   ranks/scores returned. BM25 backend is SQLite FTS5 with
   `tokenchars '_'` so identifiers (`legacy_status_code`) are single
   exact tokens; pure-Python BM25 fallback if FTS5 is unavailable.
   The FTS index is derived/rebuildable (`rebuild_search_index()`),
   no data-model change. Demo feature checks assert the identifier
   case: exact-identifier observation first (BM25 rank 1), paraphrase
   without the identifier surfaces, `legacy_region_code` lookalike has
   no BM25 match and is demoted below the exact hit.
3. **Maintained entity summaries** (from Graphiti) — **deferred,
   not v1** (nice to have, not critical; documented as a feature
   that could be added later). Each entity would get a short running summary
   regenerated by the sweep from its live observations/edges — the
   thing a consuming agent reads instead of forty observations. The
   summary is a derived view, never source of truth: observations
   remain canonical, the summary is a cache with provenance, and a
   stale or wrong summary is fixed by regeneration, not editing.
   Text/embedding roles stay separate: entity name+description is
   embedded for identity/dedup (stable); the summary is UI/read-path,
   optionally embedded as a second search-only vector (regenerated
   text must never feed identity matching, or entity coordinates
   drift as situations change). Add when consuming agents feel the
   pain of reading raw observation lists.

Explicitly not adopted: inline write-time judging (sweep is better
for batch engineering data), delete-on-contradiction (append-only
wins on auditability), decay-by-neglect (engineering facts do not
expire from inattention; staleness is supersession).

## Open questions

Decisions has not made yet, with current leanings:

1. **Work-item creation authority.** Partially answered by the golden
   example: structured sync auto-creates (deterministic), sweep proposes
   from fuzzy observations. Open: which mined work types, if any, graduate
   to auto-create once their trigger conditions prove reliable?
2. **Observation trust weighting.** Do all sources enter equal, or do
   tool-verified observations outrank agent inference in contradiction
   resolution? Leaning: provenance-weighted.
3. **Threshold calibration.** Is there a similarity score above which
   pairs are almost always duplicates (safe auto-merge zone) and below
   which they are never related (safe ignore zone), leaving only a middle
   band for the judge? That determines how much judging you actually buy.
   The constellation data suggests the auto-merge zone, if it exists, is
   narrow — opposites score high too.
4. **Cross-encoder as judge.** Purpose-built pairwise scorer, milliseconds
   locally, far cheaper than an LLM judge. Open: does relevance training
   fix the duplicate-vs-opposite problem, or inherit the aboutness bias?
   Directly testable on the constellation shortlists.
5. **Contradiction resolution.** The sweep flags; who resolves, and does
   resolution write a superseding observation (preferred) or an edge
   annotation? What happens to work items justified by the losing side?
6. **Decay.** When do observations go stale enough to leave default views
   without being duplicates or superseded? Per-entity-type half-lives?

## Work generation: two-tier miner (2026-12-24)

"We need to figure out how work generation works.
Maybe we can have a stronger agent in a separate pass mine entities
and observations looking for maintenance? Maybe the dumb models can
flip a bit or something." Implemented in `poc/miner.py`, exercised by
`poc/scripts/04-triage.py` + `05-mine.py`:

1. **Cheap tier — triage bit-flip.** A dumb classifier pass over
   every entity with live observations flips a boolean
   `worth_mining` bit (entity attrs, logged). PoC classifiers:
   keyword heuristics (free) or a local model answering one yes/no question
   per entity. High recall, false positives allowed; its only job is
   deciding where the stronger tier spends attention.
2. **Strong tier — miner pass.** A stronger agent reads only flagged
   entities, each with its full live observation set, and proposes
   concrete work items with justification edges and preconditions
   (blocked when it states a blocking reason; contradictions must be
   respected). PoC: a local model with a rich prompt. In production: a
   small/cheap remote model behind the same `propose(entity, observations)`
   interface.
3. **Authority unchanged.** The miner *proposes*, never auto-creates
   ready work from the fuzzy lane. Structured sync still auto-creates
   deterministic work; sweep rules still derive; mined proposals land
   as proposed/blocked and go through the same precondition
   evaluation and claiming as everything else.

This complements, not replaces, sweep rule derivation (R1
deprecated-field): rules catch the well-understood patterns cheaply;
the miner catches the long tail a rule registry hasn't encoded yet.

### Work-item dedup: hard vs soft identity (2026-12-24)

The first end-to-end run showed the miner re-proposing work that
structured sync / sweep rules had already cut. Fix
("the soft ones get deduped like anything else") and implemented in
`poc/kg.py` (`propose_work_deduped`, sweep `_work_dedup_pass`):

**Uniform dedup principle:** every text-bearing object in the graph —
entities, observations, work items — gets the same treatment:
shortlist, judge, merge-by-pointer, nothing deleted. They differ only
in how much identity they arrive with.

- **Hard identity:** structured-lane work is born with a precise key,
  (type + canonical target entity) — e.g. (`flag-removal`, `knob:JK-2005`).
  One open item per key, by construction.
- **Soft identity:** mined work arrives in the miner's own words —
  maybe a vague type ("cleanup" for a flag removal), maybe an alias
  entity link, maybe none.
- **Exact check (prevention, at proposal time):** normalize the soft
  identity — resolve the entity link through `duplicates` aliases to
  canonical, normalize the type (including removal-of-knob/field
  called "cleanup") — and check for existing open work with the same
  key. Collision is the same job deterministically, no judge: the
  proposal is not created; its justification observations attach to
  the existing item as additional evidence, and its blocking
  preconditions carry over so a blocked proposal cannot leave
  canonical work claimable.
- **Fuzzy check:** hybrid search (embedding + BM25) over existing
  open work by draft title+description; top candidates judged
  duplicate / depends_on / related / unrelated. Duplicate merges as
  above; depends_on keeps both and records the blocking precondition
  + edge; related keeps both with a `related` edge.
- **Merge semantics:** canonical survives (structured lane beats
  mined/rule; claimed beats blocked/ready beats proposed; older beats
  newer), loser gets a `duplicates` edge to canonical, justifications
  reattach, preconditions carry over, loser leaves default views
  (`status='duplicate'`, excluded from entity view and search),
  nothing deleted. If the canonical is later abandoned, duplicates
  resurface as proposed for revalidation — unmerging is exact because
  nothing was rewritten.
- **Both places:** the miner checks before proposing (prevention)
  and the sweep runs a work-dedup lane alongside the observation and
  entity lanes (cure — catches duplicates created by different paths
  at different times). Rule derivation (R1) exact-checks too.

**Policy fix from the same run (JK-2001):** abandon-on-permanent must
not fire while a live `contradicts` edge involves the permanence
observation or any active observation about the target entity. A
disputed permanence claim is not a determination. Removal work on an
entity whose removal is actively disputed stays blocked-on-
contradiction — including structured-lane work with no justifying
observation — until resolution; only then may the permanent rule
abandon it. Regression-tested (`TestPermanentPolicy`).

Pipeline scripts (`poc/scripts/`, numbered, each `--help`):
01-sync-flags → 02-explore → 03-sweep → 04-triage → 05-mine →
06-work → 07-search, chained by `run-all.py`. The integration test
drives these same scripts against `poc/testcodebase/` (planted
ground truth in `GROUND_TRUTH.md`, never shown to agents); unit
suite in `poc/tests/test_suite.py`.
