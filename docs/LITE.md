# Ceres Lite

Status: evaluated beside full Ceres, 2026-12-29. Stigmergic-core
design doc: [`LITE-DESIGN.md`](LITE-DESIGN.md); one-pager:
[`LITE-ONE-PAGER.md`](LITE-ONE-PAGER.md). Porting walkthrough:
[`LITE-REFERENCE-IMPLEMENTATION.md`](LITE-REFERENCE-IMPLEMENTATION.md)
(core / canonical contract / removable runtime adapter). Direction:
the edge types were overkill; simplify while keeping the load-bearing
invariants. Mission unchanged: validated reference implementation /
executable specification. No packaging, library, or product work.

## The one-sentence difference

Full Ceres stores relationships as a general graph (six core edge
types plus free-form descriptive edges) and runs four model roles
(splitter, triage, miner, sweep judge). Lite stores the same
information as fields on the rows it belongs to and runs one periodic
consolidator. Everything else — entities, atomic observations, work,
provenance, generations, leases — is deliberately the same.

## Storage

Four tables plus two bookkeeping tables. No `edges` table; a read-only
derived `edges` view exists only so existing harnesses/reports can
project the old shape. It is never source of truth.

| Full Ceres edge | Lite field |
|---|---|
| `about` | `observations.entity_id` (+ `secondary_entity_ids_json`) |
| `justifies` | `work_items.justified_by_json[]` |
| `duplicates` | `canonical_id` pointer on observation / work / entity |
| `contradicts` | `observations.disputed_with_json[]` + `work_items.blocked_by_json[]` |
| `depends_on` | `work_items.depends_on_json[]` |
| `affects` | append-only `events` log |

- `entities`: canonical pointer, `aliases_json`, structured ID,
  lifecycle state, generation, removed/reintroduced timestamps.
  Identity is explicit: renames merge only on alias/rename evidence,
  never on description similarity (the external-trial lookalike bug).
- `observations`: primary entity FK, secondary entity IDs, duplicate
  canonical pointer, status, parent ID (split children), split
  state/attempts, disputed-with list, provenance + source date.
  IDs are immutable: exact replay is idempotent, conflicting reuse
  is rejected.
- `work_items`: deterministic `identity_key`
  (normalized type | canonical entity | generation), justified-by,
  depends-on, blocked-by, generation, atomic claim lease
  (ready-only, one claimer, 14-day expiry), dispatch/outcome fields
  (below).
- `events`: append-only audit log of every state transition.
- `judge_cache`: prompt-versioned verdict cache.
- `consolidation_state`: dirty tracking / pending state.

## Work is candidate work for the workflow system

Design context (2026-12-29): an existing generic workflow system
is assumed. It dispatches agents, is evidence-based (agents
collect evidence/rationale), a certifier agent double-checks, and it
handles work decided against as well as rollouts — even a permanent
knob is sent to the workflow system and its agents figure it out.

**Boundary: Ceres Lite is the stigmergic core only.** Anything
conceivably handled by the workflow system stays there; duplicating
evidence collection, certification, deployment safety, or rejection
investigation in Ceres is a distraction. Ceres owns: arbitrary
observation traces, clustering / reinforcement / decay / thresholds,
candidate dispatch, and only the minimal dispatch/outcome state
needed to avoid duplicate dispatch. Ceres does not build deep
contradiction resolution, certification, deployment safety, or
evidence adjudication: competing/uncertain signals are dispatched
(with their disputes attached) for the workflow system to figure out.

- The consolidator creates and deduplicates **candidate** work
  (`status=ready`, `dispatch_state=candidate`).
- `dispatch_work(work_id, external_workflow_id)` atomically claims
  the candidate for the workflow system.
- The workflow system investigates asynchronously and returns an
  outcome via `record_external_outcome`:
  - `not_yet` — legitimate work, wait for something else;
    association stays open, optional `next_review_at`.
  - `completed` + disposition `done` — agents acted/fixed it;
    cluster resolves (removal tombstones the entity).
  - `completed` + disposition `no_action` — decided not to do
    the work for a reason; cooldown, reason feeds back as an
    observation.
- **Dropped suppression:** equivalent candidate work (same
  `identity_key`) is not recreated after a drop unless there is
  new evidence (a supporting observation created after the drop),
  cooldown has passed or reinforcement materially grew, or a new
  entity generation changes the identity key.
  Suppression is itself an event, so it is auditable, never silent.
- **Post-dispatch contradiction:** if a material contradiction or
  keep claim arrives while work is dispatched, consolidation sets
  `recall_requested_at` / `recall_reason` / `blocked_by_json` and
  emits a `recall_requested` event/decision. Dispatched work is
  never silently unclaimed; the workflow system decides whether to
  stop, update, or proceed, and its outcome closes the loop.

Typical observation shape (example): "nothing appears to be
reading `legacy_status_code`; we may be able to delete it" — a
candidate-generating absence claim, not primarily "billing still
reads it". That phrasing is a deterministic removal signal in the
consolidator. The contradiction case ("must be kept; billing still
reads it") is what blocks or recalls the candidate.

## Observation write path

- **No pre-write search (lock-in, 2026-12-29).**
  Observation-writing agents write purely from codebase/system-of-
  record reality; they must not read the observation/cluster
  database or base observations on other agents' observations.
  That prevents a self-fulfilling feedback loop/runaway noise and
  preserves independent reinforcement. Only the consolidator,
  workflow investigator agents, and humans/observability tooling
  may read Ceres data. Deduplication belongs to the consolidator.
- `observe(...)` — records provenance, returns the near-duplicate
  hint, and immediately marks an exact normalized duplicate about
  the same entity as `duplicate` of the canonical claim, so an
  already-existing observation never becomes a second active claim.
- Paraphrase duplicates and races remain the serialized
  consolidator's job: it is the authoritative dedup.

## Arbitrary observations first

Design priority (2026-12-29): arbitrary agent observations are
the hard problem; structured predicates/types must not be the
load-bearing equivalence mechanism. If arbitrary observations work,
structured enhancements can be layered later; the converse position
is wrong. Concretely:

- Ultimately the consolidator **agent** clusters; embeddings and
  mechanical retrieval are tools in its tool belt, not mandatory
  architecture. At low volume a large-context consolidator may
  cluster unclustered observations against active cluster
  representatives directly, without embeddings. At higher volume
  embeddings shortlist candidates for agent judgment. Equivalence
  is decided by agent judgment over raw claim text either way;
  entity links, types, and fields are metadata/evidence/scope.
  Evaluation compares agent-only vs embedding-shortlist clustering
  by volume/cost/accuracy (`poc/lite/arbitrary_eval.py --mode`).
- Candidate pairs are not entity-gated: unlinked or cross-entity
  observations are judged at high similarity, because agents may
  link wrongly or not at all.
- Candidate work generation has no keyword/structured-signal gate:
  any dirty entity with live observations gets one proposal-model
  call (dirty-hash makes repeats free). Deterministic derivation
  rules are a fallback for when no model is available, not a gate.
- **False splits over false merges:** duplicate verdicts below 0.8
  confidence are downgraded to related (observations and work);
  entity merges require explicit alias/rename evidence at ≥0.85;
  the judge prompt instructs scope/condition/subset differences and
  numeric/identifier differences to be related, not duplicate, and
  to choose related when unsure. A false split costs an extra
  candidate the workflow system can reject; a false merge silently
  destroys a distinct claim.
- Bundled/multi-entity observations are split into atomic claims
  (bounded splitter fallback); sibling claims never pair.
- Stale handling is by source date + generation, not by type:
  later state changes supersede, opposite recommendations always
  contradict, post-removal evidence is suppressed, reintroduction
  starts a new generation.
- Evaluation: `poc/lite/arbitrary_eval.py` — 30 labeled pairs
  (paraphrase, related-distinct, scope, material/non-material
  contradiction, stale supersession, lookalikes, numeric detail,
  bundled-vs-atomic, normative-vs-factual), scored with the same
  0.8 duplicate gate, reporting false merges vs false splits.

## Nature / stigmergy lens

Guiding principle (2026-12-29): think about how nature solves
distributed coordination — ant/bee colonies, stigmergy, local traces,
reinforcement/decay, thresholds/quorum, emergent coordination — and
evolve toward the most efficient, compact fundamental components.
Full Ceres growing complicated is a warning sign, not a feature.

Assumed already existing: an existing structured agentic workflow system
dispatches high-thinking investigators, double/triple-checks, creates
diffs/PRs, lands code. Ceres must not rebuild that. The missing
piece is the organic front end: agents write down arbitrary
maintenance observations the way an engineer writes down things they notice
in a codebase; related observations cluster; candidate work emerges;
the existing workflow investigates and lands or rejects it.

Mapping, mechanism by mechanism:

| Nature | Ceres Lite |
|---|---|
| Pheromone trace left in the environment | Cheap independent observation write (`observe` only, writers never read Ceres data); no central coordination at write time |
| Trace reinforcement by repeated traffic | Redundant/paraphrase observations merge into a canonical claim; the duplicate count is signal strength (`signal_strength`), not waste |
| Pheromone decay | Source-date staleness, supersession, generation tombstones; old traces stop attracting work |
| Local sensing, no global map | Embedding-neighborhood candidate generation; judge only local ambiguous pairs; no general graph/edge machinery |
| Threshold / quorum response | Candidate work emerges from clustered signal; material contradiction blocks dispatch; rejection suppresses re-emergence absent new evidence |
| Colony-level emergence | One periodic consolidator (the environment's chemistry), not a central planner; deterministic state transitions, model only where ambiguity is real |
| Tolerance of imperfect dedup | False splits biased over false merges: an extra trace is cheap, a destroyed distinct claim is not; the workflow system's investigation/certification is the final filter |

Limits of the analogy — where software must exceed nature:

- **Auditability:** ants don't need provenance; we do. Every claim
  carries author/source/date, every transition is in the event log,
  rejection reasons feed back as observations.
- **Contradiction handling:** colonies tolerate contradictory
  traces and waste; deleting live code on a disputed claim is not
  acceptable waste. Material contradictions block or recall work.
- **Safety:** no irreversible action from emergent signal alone —
  dispatch goes to the workflow system, which investigates, certifies, and
  can reject; Ceres itself never lands code and does not duplicate
  the workflow system's evidence/certification/safety machinery.
- **Identity:** nature has no rename/alias problem; software does,
  so identity stays explicit rather than emergent.

Design test for every future addition: does it make writes cheaper,
signals more local, reinforcement/decay cleaner, or thresholds
sharper — or is it central machinery evidence hasn't demanded?

## Stigmergic core, concretely

- **Cheap writes or agents won't do it.** `observe` is one insert +
  embedding. Writers never read Ceres data (no pre-write
  search); no coordination, no schema ceremony, arbitrary text.
- **Redundancy is reinforcement.** Duplicate/paraphrase traces merge
  into a canonical claim; `signal_strength` reports reinforcement
  (1 + merged duplicates, distinct authors) per claim.
- **Clustering** is embeddings (candidate generation) + consolidator
  judge pass (ambiguous pairs only), false-split biased.
- **Decay as TTL.** Traces decay by source date: supersession by
  later state changes, stale suppression after removal, generation
  tombstones, and dropped-cluster cooldown (below). Decay is
  explicit state, not silent fading, for auditability.
- **Dispatch judgment, not a count.** Reinforcement is evidence,
  not a rigid threshold: a single-observation cluster may be
  important because few agents worked that area. The consolidator
  judges dispatch from reinforcement, severity, evidence quality,
  freshness, area traffic, competing observations, prior
  outcomes/cooldown, and dispatch budget, and records a brief
  `dispatch_rationale` (audit trail, not certification evidence).
  Material disputes attach to the payload rather than triggering
  deep in-Ceres adjudication.

### Cluster / workflow association model

A **cluster is a thin formal database row** (`clusters` table), not
merely emergent linked observations. Observations carry
`cluster_id`; the cluster row holds representative text/embedding,
entity, reinforcement, distinct authors, TTL/expiry (90 days),
status (`open|dispatched|completed|dropped|expired` + `workflow_state` `open|not_yet|completed`), workflow ID, dispatch epoch, idempotency key, and cooldown. The
consolidator creates clusters and associations (each active claim
anchors a cluster; duplicates inherit their canonical claim's
cluster and raise its reinforcement). The candidate work row links
to its cluster (`work_items.cluster_id`) and carries the
deterministic dispatch identity
(`identity_key` = normalized type | canonical entity | generation):

- The consolidator creates/dispatches workflows;
  `dispatch_payload` attaches justifying traces, disputes, and
  reinforcement. The workflow system owns evidence/certification/decision.
- **At most one open workflow per cluster** (atomic claim).
- The cluster records `workflow_id`, `dispatch_state`,
  `dispatch_epoch`, and `idempotency_key`
  (`identity_key|epochN`): consolidator retries with the same
  workflow ID are no-op successes and cannot create duplicates.
- Outcome callback/poll (`record_external_outcome`) updates the
  cluster (contract below).
- **Dropped clusters are not redispatched immediately:**
  fixed `cooldown_until` (POC default 30d); recreation requires
  cooldown elapsed + post-drop evidence. A new entity generation
  is a new cluster.
- Contradiction after dispatch sets a minimal recall signal;
  The workflow system decides. Ceres does not adjudicate.

### Workflow interface contract (generic)

**Dispatch request** (`dispatch_payload` + `dispatch_work`):
`idempotency_key`, `cluster_id`, representative observation,
cluster summary (title/type/entity/generation/status), supporting
observation references (id/text/author/date), reinforcement +
distinct authors, freshness (latest observation, cluster expiry),
and any disputes/blockers attached honestly. Retrying a dispatch
with the same workflow ID / idempotency key is a no-op; at most one
open workflow per cluster.

Creating a workflow item spawns agents to investigate thoroughly
whether something truly needs to happen. The workflow has its own
identifier; `client_id` (cluster GUID + epoch) is the idempotency
key for creation.

**Workflow states** (callback or poll,
`record_external_outcome(work_id, outcome, actor, disposition=?,
reason=?, next_review_at=?)`):

1. **`open`** — still working/investigating.
2. **`completed`** — investigation finished, disposition
   `done` (work done; longer suppression, strong recurrence may
   open a new epoch) or `no_action` (decided not to do the work
   for a reason; cooldown, only post-completion observations
   count toward re-dispatch).
3. **`not_yet`** — legitimate work, but wait for something else
   before maintenance can proceed; association stays open
   (optional `next_review_at`), never decays, prevents duplicate
   dispatch, eventually transitions to completed.

**Cluster state transitions:**
`open → dispatched(open) → not_yet → completed(done|no_action)`.

**Query API / observability:** rich read API (`get_cluster`,
`list_clusters`, `search_clusters`, `get_observation`,
`list_observations`, `search_observations`,
`list_cluster_history`, `list_workflow_epochs`) for investigator
agents poking around in Ceres data, consolidator tooling, UI, and
debugging. Decay/removal is **soft-flag only** — the core never
physically deletes observations, clusters, work, or events;
history is retained for observability, audit, investigator
context, and revival.
**Cooldown / re-dispatch:** simple TTL/cooldown model below.

### Decay: simple TTL/cooldown model (POC)

Simple decay for the proof of concept; a final implementer can go
fancy. No continuous strength math unless simulation proves it
needed. Configurable parameters (`LiteKG.DECAY_PARAMS`, POC
defaults, **not tuned values**):

| Parameter | Default | Meaning |
|---|---|---|
| `cluster_ttl_days` | 90 | Active cluster expires if not reinforced within TTL; reinforcement extends expiry (latest trace + TTL) |
| `dropped_cooldown_days` | 30 | Fixed cooldown after a drop; only post-drop observations count toward re-dispatch, and only after cooldown |
| `completed_retention_days` | 90 | Completed cluster suppressed for retention window |
| `recurrence_new_observations` | 2 | Strong recurrence threshold for a new epoch after retention |

Rules:

- **Active:** expires if not reinforced within TTL; each new
  supporting observation extends expiry.
- **Dropped:** fixed cooldown; re-dispatch requires cooldown
  elapsed + post-drop evidence. Observations keep accumulating as
  reinforcement meanwhile.
- **Completed:** resolves immediately; suppressed for the retention
  window; strong later recurrence (≥ threshold new observations)
  after retention creates a new epoch.
- **Not yet:** association does not expire while the workflow
  owns it, however long that takes.
- **Expired:** inactive, history retained; a new observation
  revives the cluster to open with extended expiry.

Options considered and set aside for the POC: exponential backoff
and continuous inhibitory-strength decay — both plausible for a
final implementer, neither justified by simulation evidence yet.

## One consolidator

A single periodic pass replaces splitter/triage/miner/sweep:

1. Lease expiry.
2. Bounded splitter fallback for bundled observations (atomic write
   contract is primary; a valid one-claim answer marks atomic
   immediately so no-change sweeps stay free).
3. Lifecycle: stale suppression, generation-scoped reintroduction.
4. Exact then fuzzy linking of unlinked observations.
5. Explicit alias/rename entity merging.
6. Observation duplicate/contradiction judging — judge only
   ambiguous cases; exact duplicates, inactive pairs, and cached
   verdicts cost zero calls. Material normative-vs-removal pairs are
   judged even below the similarity floor.
7. Deterministic work derivation (removal/migration/investigation/
   cleanup shapes the rules can prove), with scoped absence evidence
   producing investigation rather than removal.
8. Optional one proposal-model call per dirty signal-bearing entity
   (replacing triage+miner), skipped when deterministic derivation
   already produced open work for that entity.
9. Deterministic work-status recomputation: material contradictions
   block removal work but not migration/investigation prerequisites;
   post-dispatch contradictions request recall (above).

Model outage: circuit opens, pending operations are recorded,
status reports degraded loudly, and blocked work is not promoted
while consolidation is pending. No silent state corruption.

Search is embedding-based with an exact-token boost; Lite drops
BM25/RRF as a core requirement.

## Invariants preserved from full Ceres

Atomic claims; provenance/source date; stale suppression; entity
generations; materiality-aware contradiction blocking; atomic claim
leases; idempotent sweeps (no-change/repeat = zero model calls);
prompt-versioned verdict caching; loud model-outage degradation;
immutable observation IDs; lookalikes never merge on similarity.

## What Lite deliberately drops

- General graph + edge vocabulary as source of truth (descriptive
  relationships become fields, arrays, or event-log entries; nothing
  branches on them).
- Separate triage and miner roles (one consolidator; at most one
  proposal call per dirty entity).
- Fuzzy entity merging by description similarity.
- Hybrid BM25/RRF search requirement.

## Evaluation

All final evidence local model + BGE-M3 on the Mac mini,
2026-12-29, unless labeled stub. Full Ceres numbers are the prior
reference implementation on identical scenarios.

### Arbitrary-observation pair eval (30 labeled pairs)

- Agent-only clustering (judge every pair): **29/30 correct,
  0 false merges, 0 false splits.** Only miss: numeric timeout
  30s vs 300s judged contradicts (expected related).
- Embedding-shortlist mode (BGE-M3 floor 0.6): 28/30 pairs
  judged, same **29/30, 0 false merges/splits** — shortlist
  saved 2 judge calls here; at scale it bounds judge volume
  while agent-only is simpler at low volume.
- Stub judge (plumbing only): 11/30, 8 false merges — lexical
  judging is not a substitute for the agent.

### Longitudinal (90-day, 33 checkpoints, same scenario)

- Full Ceres: 33/33, 82 calls (judge 60, splitter 13, triage 1,
  miner 8).
- Lite v1 local model: 30/33, 134 calls — judge 112 (uncached work-
  fuzzy lane re-judging every sweep), day-75 migration blocked by
  judge-called contradiction.
- Lite v2 local model: 29/33, 89 calls (judge 52, splitter 17,
  proposal 20) — temporal guard + verdict cache fixed economics;
  mined-precondition justification bug blocked day-16/75 unblocking;
  ungated proposal calls cost 20 vs full miner 8.
- Fixes after v2: state-change evidence no longer attached as
  removal justification and satisfies preconditions even if
  attached; proposal threshold is dirty + no open candidate (new
  traces reinforce the existing cluster).
- Lite v3 local model: **33/33, 70 calls** (judge 48, splitter
  17, proposal 5) vs full Ceres 33/33, 82 — same checkpoints,
  fewer calls, one consolidator instead of four roles.
- Lite stub/hash: 33/33, 37 calls (plumbing only).

### Standing full simulation (planted codebase)

- Full Ceres V4: clean; sweep-1 34 judge calls; triage 6/7;
  miner 6 proposals → 3 created; JK-2005 completed, tests 4/4.
- Lite local model: 49 total model calls (consolidate-1 judge 26,
  splitter 12, proposal 7; consolidate-2 zero calls — idempotent;
  working agent completed JK-2005, tests 4/4; consolidate-3
  1 splitter call). 8 work items, 41 observations, 10 entities.

### Raytracer external trial replay (identical explorer batches)

- Full Ceres V4: 247 non-explorer calls excl. replay; 31 work
  items, ~24 distinct actionable (~10.5 calls/distinct).
- Lite replay: **136 non-explorer calls excl. 40-call verdict
  replay** (judge 44 + splitter 54 + proposal 38; embedding texts
  214); 33 work items; repeat sweep zero calls/no changes;
  verdict replay 0/40 flips; material PointLight contradiction
  blocked removal; concurrent writes/claims held. Work precision
  similar noise profile: duplicate generation-1/2 RayCastArguments
  removal, implement-vs-remove MengerSponge alternatives, several
  scoped investigate/verify items. Roughly 45% fewer consolidation
  calls than full Ceres on identical discovery input, comparable
  candidate quality — not obviously better precision.

### Ablations / baseline (same replay input, not cost-matched)

- No-judge Lite (deterministic only): 8 work items from the same
  input (vs 33 with judge+proposals) — the judge/proposal layer is
  load-bearing for candidate generation, not just dedup.
- Stateless single-agent baseline: 24 model calls (one per entity),
  24 proposals, exact-title dedup only; no persistent state,
  contradiction blocking, rejection memory, or decay. Cheaper per
  pass, but it re-derives everything every time and cannot
  suppress duplicates across time. Not cost-matched to Lite
  consolidation; included as a floor, not a verdict.

### Demo

`python3 poc/lite/demo.py [--judge local --model BAAI/bge-m3]` —
cheap independent writes (writers never read Ceres data),
consolidation, dispatch judgment with rationale, dummy workflow
system (`poc/lite/dummy_workflow.py`: client_id = cluster GUID +
epoch, states open/completed[done|no_action]/not_yet, idempotent
creation), query API. Stub run: 2 candidates dispatched and
completed/done, idempotent retries verified. local-model/BGE-M3 run:
paraphrase traces merged (reinforcement 2, 2 authors), 5 clusters,
2 dispatched/completed, idempotent retries verified; note
`search_clusters('legacy_status_code unused')` ranked keep-claim
clusters first — embedding aboutness, not intent, again.

## Bugs found by building Lite

Stub longitudinal started at 29/33; each failure became a fix:

1. Exact linking missed unique identifier suffixes
   (`legacy_user_id` → `user_profile.legacy_user_id`).
2. Migration evidence attached as removal justification blocked
   precondition satisfaction.
3. Reader regex missed "reads again".
4. Material normative-vs-removal pairs fell below the similarity
   floor and were never judged.
5. Family-aware contradiction resolution failed when the loser was
   a split parent with normative children.
6. Reintroduction paraphrases ("brought … back") missed.
7. Valid one-claim splitter answers were retried, breaking
   zero-call no-change sweeps.
8. Material blockers were not auditable in work preconditions.
9. "Must be kept" keep claims missed by the keep regex (recall path).
10. realistic absence phrasing derived no candidate work.

## Remaining gaps

Same open list as full Ceres (see EVIDENCE-AND-GAPS.md): larger
held-out external validity with cost-matched baseline, judge
calibration at scale, contradiction recall (docs-vs-code,
same-name/different-semantics), identity through long refactor
chains, observation trust/poisoning, distributed consistency beyond
single-node SQLite, GC/roll-ups, safe-execution policy (now partly
externalized to the external workflow by design), `justifies`-vs-prose
(evidence favors claim-level justification records — edge or array).

## Consolidator strength recommendation

Use a **strong consolidator agent**, not a cheap judge (2026-12-29). Consolidation runs infrequently and work is bounded to
unclustered/new observations plus dirty clusters, so inference cost
is amortized over the whole observation stream while clustering and
dispatch quality determine everything downstream. local model (local,
low effort) is fine for this POC and already reaches 29/30 pair
accuracy and 33/33 longitudinal; medium/high effort and stronger
hosted agents are drop-in replacements behind the same judge/
proposal interface. Experiment: `arbitrary_eval.py --effort
low|medium|high` (results in evaluation notes); quality/cost/
latency tradeoff favors strength because the pass is rare and
bounded, and false merges are the expensive error.

## Realistic-codebase trial (local-model explorers, real code)

Four explorer agents got random task framings and random file subsets of a
real ~59MB JavaScript bridge codebase on the local machine (excluded:
dependencies, VCS, media, tests). Each read only code excerpts — never Ceres
data, never each other (observer independence). 12 observations written
(one explorer found nothing worth recording in its files — correct
restraint, not a failure). Consolidation: 23 model calls (judge 2, splitter
12, proposal 9), 15 clusters, 9 candidate work items dispatched to the dummy
workflow, all completed/done by the dummy's simple policy.

Qualitative vetting (read every observation/cluster/dispatch):

- Observations were grounded and specific, naming exact functions, fields,
  and failure modes: an unbounded `package.json` upward search loop, async
  send counts that miss failures, a control silently coercing a missing
  required flag to "off", `positiveInt` defined but unused while env parsing
  yields NaN, a per-camera cache with no idle eviction, bridge-id error
  swallowing that can silently regenerate identity, double-installable
  console redaction, an empty catch on mkdir. No invented identifiers seen.
- Splitter correctly atomized bundled observations (config parsing split
  into helper-unused + NaN + empty-string claims; redaction into
  idempotency + missing-method claims). Candidate work attached to one
  subclaim cluster; sibling subclusters stayed open — acceptable false-split
  bias, though a richer cluster-merge step could fold them.
- Dispatch judgment behaved: 9 of 12 observations produced candidates; the
  three config-parsing subclaims produced one candidate, not three.
- Honest limits: random disjoint file subsets meant no cross-agent
  duplicates occurred, so reinforcement/dedup was not exercised here (it was
  in the demo, longitudinal, and replay). Dummy workflow outcomes are
  keyword policy, not investigation. One explorer returning zero
  observations is realistic and desirable.

## Observation metadata: cheap, optional, auto-captured

Only observation text is required. Location/context metadata is optional
and lightweight, ideally auto-captured by the harness, never a form or
taxonomy the agent must fill: `{repository, revision, path, kind: file|directory|module|service,
line_range?, symbol?}` — stored as repository/revision/file_path/
directory_path (auto-derived)/location_kind/line_range/symbol, plus
optional `task_context`. When an observation is not
tied to one file, directory/module/service location suffices. Metadata is
clustering context and investigator evidence, never the equivalence
mechanism and never a tax on writing.

## Retrieval strategy is an example, not the architecture

Any embedding-first sequence in these docs is **one example** of a
consolidator strategy. Equally valid: load all active cluster summaries
into context and reason directly (zero semantic searches — the agent-only
pair eval grouped paraphrases 29/30 this way), keyword search, history
inspection, or any combination. The consolidator decides; the architecture
mandates the boundary and outcome, not the retrieval algorithm.

## Bounded work per invocation

Consolidation is bounded: configurable `max_unclustered` (oldest
unclustered observations processed per pass) and `model_call_budget`.
When a limit is reached, completed decisions persist, unfinished
observations are deferred to the next pass (`deferred_unclustered` in the
summary), and verdict caching plus clustered-pair skipping prevent
double-processing on resume. Tested: 6 observations, cap 2 → 4 deferred,
resume completes, third pass spends 0 model calls.

## Consolidator strength: effort experiment (local model)

Arbitrary-pair eval at three local-model effort settings: **low 29/30,
0 false merges** (the setting used for all evidence above); medium crashed
the local server (HTTP 500 mid-run); high returned unparseable/truncated
verdicts (confidence 0.00, counted as unrelated) — higher reasoning effort
exceeds the judge token budget and degrades structured output. Lesson:
for a small local judge, low effort + strict JSON is the sweet spot; the
strong-consolidator recommendation applies to a hosted frontier model
where effort buys judgment quality without breaking the output contract,
and consolidation is infrequent and bounded so its cost is amortized.

## Fully agentic consolidator (primary path, Dec 29 2026)

Review finding: the fixed-sequence pipeline chose retrieval/judging
order in Python; the model only judged selected inputs. Pair accuracy
did not prove an agent can find candidates itself, and demo/trial
dispatch-every-ready with fixed rationale hid dispatch judgment.

Primary path is now `poc/lite/agentic.py`: a strong model with a
persistent playbook and bounded batch of unclustered observations
chooses the next tool, inspects results, and revises approach until
the batch completes or a bound pauses it. Tools: counts, list cluster
summaries, search by meaning/keyword, inspect cluster/observation
traces, prior workflow outcomes including expired/suppressed,
join/create cluster, preserve competing claims, update summary,
dispatch/defer with specific reason. Code enforces atomic writes,
eligibility, cooldowns, one open workflow per cluster, and workflow
identity. Observers remain write-only; workflow system owns
investigation/execution. Pipeline Consolidator remains comparison
baseline only (`demo.py --path pipeline`).

Playbook: summaries fit -> read together; unclear match -> another
search/inspect evidence; same issue and agreement are separate
questions; independent support counted separately from repeats;
before dispatch check existing investigation and explain why the
cluster merits a slot now.

Acceptance fixtures (`poc/lite/agentic_eval.py`): small fixture reads
summaries and groups paraphrases with zero semantic searches; larger
fixture locates a buried match among 60+ clusters via agent-chosen
retrieval, preserves opposing claim separately, dispatches a
high-impact singleton, defers a heavily repeated weak signal.
Embeddings available in both. Playbook/tool calls/selected cluster
IDs/decisions/rationales saved in results JSON.

Deferred preservation: bounded passes leave unfinished observations
unclustered in storage across restarts (six observations, cap two:
4/2/0 unclustered, fourth pass zero model calls). `ensure_clusters`
no longer visits every active observation.

Cluster-owned dispatch retries: epoch/idempotency key are reserved
atomically on the cluster before the remote workflow call and reused
after crash/restart. Two work rows for one cluster cannot create two
workflows. `not_yet` keeps association open; legitimate second epoch
requires cooldown elapsed plus post-outcome evidence.

Consolidation value measurement (`poc/lite/taskd_trial.py`):
overlapping independent observers on a realistic codebase, frozen
observation replay through raw review vs pipeline vs agentic arms,
blind reviewer maps anonymized candidates to gold distinct actionable
issues; report tokens/calls per verified issue. Dummy completions do
not establish usefulness.

## Optional unique linked identifier (2026-12-29)

Arbitrary observations need no identity beyond their own ID. Structured
workflows (e.g. a knob-removal flow that enumerates knobs) may attach an
optional composite external link (`external_namespace` +
`external_link_id`, both optional, both-or-neither) to an observation:

- `(external_namespace, external_link_id)` is composite-unique; the
  same link ID under different producer namespaces never collides.
  Unlinked observations (`NULL`) never collide.
- Insert is idempotent: re-inserting the same composite link returns the
  existing observation with `already_inserted: true`, never a second row.
- Query API: `observation_by_linked_id(linked_id)`, `has_linked_id(...)`,
  and `list_observations(linked_id=...)` let a structured workflow check
  whether its linked observation is already inserted and manage it that way.
- A unique linked observation is a cluster of one by definition, until
  independent unlinked observations reinforce the same issue and the
  consolidator joins them to its cluster.
- This is a simple layer on top, not load-bearing for arbitrary
  observations: write-only independence and consolidator clustering are
  unchanged for unlinked traces.

Query chain: `exists_by_external_link(namespace, link_id)`,
`list_by_external_namespace(namespace)`, and
`get_observation_by_external_link(namespace, link_id)` return
`{exists, observation, cluster, workflow:{workflow_id, workflow_state,
disposition, dispatch_epoch, dispatch_decision, cooldown_until, linked}}`,
so a producer can go from its linked ID to the resulting cluster and
whether it is linked to a workflow and in what state. Namespace linked
IDs by producer (`make_linked_id("knob-removal", "JK-3003")` →
`knob-removal:JK-3003`) to avoid collisions across structured workflows.

## Task D measurement (2026-12-29, local model)

Overlapping independent observers (8 observers, 12 files, each file seen
by exactly 2 observers, different task framings) produced 31 frozen
observations from a realistic JS bridge snapshot (SHA-256 manifest
recorded at snapshot time). The same frozen inputs were replayed through
three arms; a blind reviewer (anonymized/shuffled candidates, same local
model) built 23 gold distinct actionable issues.

| Arm | Candidates | Distinct gold covered | Misses | Duplicates | False | Consolidation tokens | Tokens / verified issue |
|---|---|---|---|---|---|---|---|
| Raw stateless review (1 call, all observations in context) | 23 | 23 | 0 | 13 | 0 | 7,020 | 305 |
| Existing pipeline (56 model calls; token count covers proposal calls only, judge calls uncounted) | 18 | 17 | 6 | 10 | 0 (+1 unverifiable) | 11,710 counted | 689 counted |
| Fully agentic consolidator (78 calls, 4 bounded passes of 8) | 16 dispatched | 15 | 8 | 10 | 0 | 324,467 | 21,631 |

Honest reading: at this scale (31 observations fit in one context) and
with this local model, the agentic consolidator is **not** token-efficient
and covered fewer distinct issues than raw review; it split some
paraphrase pairs into duplicate clusters and deferred some real issues.
Its value is not raw consolidation economics here — it is persistent
state, bounded resumable passes, cluster-owned dispatch identity,
cooldowns, and dispatch/defer rationales that a stateless review cannot
provide. A stronger consolidator model and larger-than-context
observation volumes are the conditions under which the agentic path is
expected to pay; that remains to be measured. Dummy workflow completions
were not used as usefulness evidence.

Bugs found by this trial and fixed: pipeline `Consolidator.run()` closes
the judge it was given (server had to restart for later arms); a single
31-observation agentic batch exhausted its token budget before
disposition (bounded batches of 8 with repeated passes fixed it);
full-transcript prompts grew quadratically (compact action log + recent
results only).

## Batch action and recovery (2026-12-29, external review round)

The agentic consolidator remains primary. One model turn may request
information, apply one operation, or submit `apply_consolidation([...])`
with several independent create/join/preserve-competing/update-summary/
dispatch/defer decisions. Local refs resolve to durable cluster IDs in
code; a failed create blocks dependent operations; eligibility, scoped
batch membership, conflicting assignments, required reasons, and workflow
state are validated before commit. Every operation has a stable receipt
identity persisted in `consolidation_operations`; receipts report
applied / already_applied / rejected / pending with resolved IDs.
Duplicate submission never replays a side effect. Dispatch reservations
commit locally before any external workflow call and reuse the
cluster-owned epoch/idempotency key after interruption. The
single-action loop remains available (`batching=False`) as comparison
mode with identical recovery logic.

Recovery is durable state, not transcript memory. Clusters carry
`decision_state` (`awaiting|decided|reserved|dispatched`),
`decision_evidence_hash`, and `decision_pending_since`. Joining new
evidence to a decided cluster returns it to awaiting judgment; deliberate
deferrals persist until new evidence. Each invocation reconciles
reserved dispatches first (same key, zero model calls), then selects a
bounded unclustered batch plus bounded awaiting-judgment clusters, even
when the unclustered queue is empty. `finish` is validated against
scoped outstanding work (remaining selected observations, awaiting
clusters, reserved dispatches); premature finish is rejected with
pending counts, and bounds/malformed output pause with a specific reason
and durable pending state. An idle invocation uses zero model calls.

Retrieval results are compact envelopes
`{total, returned, next_cursor, complete, items}` with short summaries,
independent support, and workflow/decision status; details expand on
demand via inspect tools. Truncated results never imply completeness.
Prompts carry remaining observations, scoped awaiting summaries, compact
receipts/action log, and outstanding counts rather than replaying verbose
tool results.

### Fair frozen rerun and recommendation (2026-12-30)

The identical 31 frozen observations (SHA-256
`f87c26d3492ff1183ae5e7c8f03adefbe49b07feabf29c5e1555c68db6869574`)
were rerun with recognition scored separately from prioritization.
Deferred and pending clusters are included in recognition. The
reference labels are the frozen prior model-generated set, so scores
are model agreement, not independent human ground truth. Full
sanitized evidence, per-issue rows, pass pause reasons, tool counts,
token breakdowns, and disclosed failed iterations are in
`poc/lite/results-batching-recovery.json`.

| Arm | Candidates | Recognized /23 | Misses | Duplicates | Decisions | Gold dispatched | Calls | Tokens | Tokens/recognized |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|
| Raw one prompt | 23 | 23 | 0 | 0 | no dispatch policy | n/a | 1 | 7,082 | 307.9 |
| Fixed pipeline | 30 | 23 | 0 | 7 | 15 ready, 15 recognized/no candidate | 0 | 56 recorded* | 42,597 | 1,852.0 |
| Single-action cap 8, recovery, batching disabled | 28 | 23 | 0 | 5 | 26 dispatched, 2 deferred | 21 | 135 | 513,161 | 22,311.3 |
| Batch cap 8 | 23 | 23 | 0 | 0 | 20 dispatched, 3 deferred | 20 | 136 | 398,076 | 17,307.7 |
| Batch all 31 | 23 | 23 | 0 | 0 | 21 dispatched, 2 deferred | 21 | 83 | 296,277 | 12,881.6 |
| Batch cap 8 repeat | 26 | 23 | 0 | 3 | 24 dispatched, 2 deferred | 21 | 104 | 337,350 | 14,667.4 |

\* Pipeline usage records `calls=56` while its judge/splitter (43)
and proposal (14) subcounts sum to 57. The inconsistency is preserved
in the evidence file; token accounting is marked complete.

No arm produced a false merge or collapsed competing claim in the
final rerun. Batching therefore preserved recognition and decision
quality in the final protocol, and batch-all-31 reduced calls by
39% and tokens by 42% versus corrected single-action. Batch cap 8
was not reliably cheaper in calls because repeated context and read
tools dominate; completion tokens are a small fraction. Raw review
remains overwhelmingly cheaper when all observations fit one context.
The largest remaining cost is repeated prompt context across model
turns. The next question is many days and more history than fits in
context, not a model change based on this round.

The path to the final protocol matters. JSON batch operations
repeatedly truncated with the local model: early batch arms
recognized only 6/23, 16/23, 9/23, or 0/23 depending on run, with
durable pending state but incomplete work. Compact operations,
pending-decisions-first scheduling, a line protocol for batch turns
(`create|ref|O1,O2|summary|reason`, etc.), and a duplicate-read
guard fixed completion without weakening receipts, validation, or
recovery. All failed iterations are disclosed in the evidence file.

The original eight apparent agentic misses are accounted as a
scoring/recovery artifact: corrected export includes deferred and
pending clusters, and every final agentic arm recognizes 23/23. The
exact identities of the original eight are unrecoverable because the
original report did not retain candidate-to-reference mapping; they
are marked unknown rather than reconstructed.

Runner identification: restart/recovery tests exercise
`AgenticConsolidator` directly; acceptance fixtures exercise the
agentic runner with scripted and local-model action selection;
longitudinal and planted-codebase simulations exercise the Lite
pipeline consolidator unless explicitly labeled agentic. The frozen
trial's single/batch arms exercise `AgenticConsolidator`; raw and
pipeline arms are comparison baselines.

Standing local-model simulations after the batching/recovery changes:
agentic acceptance fixtures all checks pass (small 6 model calls;
large 11 model calls, buried match found, opposing claim preserved,
singleton dispatched, weak signal deferred); longitudinal 33/33
checkpoints, 75 model calls (Lite pipeline runner); planted-codebase
full simulation completed with 45 model calls, working-agent removal
tests passing (Lite pipeline runner). Local model server was verified
stopped afterward.

### Reference-implementation cleanup and truncation correction (2026-12-30)

The word "truncated" above is corrected on the record. Retained
per-arm completion-token totals make client `max_tokens` cap hits
arithmetically impossible in four failing batch arms and allow at
most one cap-hit call in the others, while each arm had many
unparseable replies averaging roughly 200-500 completion tokens
against 5,000/8,000 caps. The old client discarded `finish_reason`,
reasoning tokens, and raw text, and computed a parse-retry notice
without inserting it into the retry prompt; at temperature 0 the
retry was therefore near-identical. Likely mechanism: early stop or
special-token/recipient cut with incomplete/malformed
prompt-embedded JSON at low reasoning strength. Exact mechanism is
unknown because original responses were not preserved. Raising caps
was not the fix. (The raw arm did use 1,992/2,000 tokens and parsed;
that cap was genuinely at its boundary.)

The cleanup separates durable core, canonical agent contract
(`poc/lite/contract.py`), and removable runtime adapter
(`poc/lite/runtime_adapter.py`). Removed from shared behavior:
batches of at most 3 operations, 8-word summaries/titles, 6-word
reasons, canonical line protocol, 6,000-character history slicing,
summary formatting that exposed 10 items while claiming
completeness, and a duplicate-read guard that never recovered after
context eviction. The legacy line decoder remains adapter-only.
Structured decisions carry observation IDs, summary/target,
disposition, and rationale, including competing and unresolved
evidence; whole envelopes validate before mutation.

Clean-contract frozen-31 repeats (same input hash, 23 frozen
model-generated reference labels, model agreement):

| Arm | Recognized /23 | Duplicates | False merges | Decisions | Calls | Tokens | Elapsed |
|---|---:|---:|---:|---|---:|---:|---:|
| Clean31 | 23 | 0 | 0 | 10 dispatched, 13 deferred | 2 | 15,917 | 152.7s |
| Clean31 repeat 2 | 23 | 0 | 0 | 10 dispatched, 13 deferred | 2 | 15,407 | 127.2s |
| Clean31 repeat 3 | 23 | 0 | 0 | 10 dispatched, 13 deferred | 2 | 15,415 | 128.1s |

Versus batch-all-31 (83 calls, 296,277 tokens, 21 dispatched), the
clean path preserves recognition at about 5% of the tokens, but
dispatch prioritization is more conservative (10 vs 21). That is a
judgment difference, not a usefulness score. Raw one-prompt review
(1 call, 7,082 tokens, no durable state or dispatch policy) remains
cheaper at context-fitting scale.

Diagnosis experiments and per-turn diagnostics are sanitized in
`poc/lite/results-reference-implementation.json`: historical JSON
reconstruction parsed at cap 5,000 (2,540 completion tokens, finish
`stop`); 8k/16k/32k produced identical parsed output (2,618
completion); structured decisions parsed 23 decisions; legacy line
parsed 44 operations; native tool schema initially exposed an
adapter bug (accompanying prose hid the tool call), fixed and
rerun parsed 23 decisions with finish `tool_calls`; clean-contract
prompt repeats parsed 3/3. Scripted small-workload results are
executor evidence only; local-model acceptance fixtures all checks
pass (small 3 calls, large 5 calls). See
`docs/LITE-REFERENCE-IMPLEMENTATION.md` for the porting walkthrough.

Standing simulations after the cleanup: longitudinal 33/33
checkpoints, 75 model calls (Lite pipeline runner); planted-codebase
full simulation 45 model calls, 9 work items, working-agent removal
tests passing (Lite pipeline runner). Local model server verified
stopped afterward.
