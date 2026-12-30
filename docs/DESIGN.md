# Ceres Lite design

Many agents notice maintenance issues while doing other work. Ceres
Lite preserves those observations and lets independent rediscovery
guide which issues reach a generic workflow system. It is the
stigmergic middle layer between discovery and investigation: agents
leave cheap traces, a strong consolidator clusters them and judges
whether a signal merits workflow capacity, and the workflow system
investigates and executes.

The design goal is not a general knowledge graph. It is the smallest
durable state that makes independent rediscovery useful without
creating duplicate work. See the authoritative
[architecture diagram](../README.md#architecture).

**Permanent design principle:** Ceres Lite stores observations,
cluster membership, and the minimum operational state necessary for
coordination. Semantic relationships between clusters are inferred by
intelligence when needed. Additional persistent relationship types
require explicit architectural justification and approval. This guard
prevents reinventing a knowledge graph one feature at a time.

## Core objects

Only two objects are domain concepts:

- **Observation** — a trace of something an agent or external
  producer noticed in the codebase or another authoritative source.
  The original report and its provenance are preserved.
- **Cluster** — the identity of one accumulating maintenance signal
  during one active lifetime. A cluster groups observations, carries
  their support, and tracks workflow ownership.

Decisions belong to the agent interface below. Dispatch epochs belong
to workflow integration. Dispatches, consolidation-operation
receipts, and events are supporting operational records, explained in
one place in the
[database guide](DATABASE.md#five-tables-two-concepts-three-operational-records).

### Observation

An observation is an immutable independent trace:

- stable observation ID;
- text and author;
- optional provenance;
- optional repository/revision/path and location extras;
- optional external identity;
- embedding and embedding-model name;
- cluster assignment after consolidation;
- creation/confirmation times and audit events.

Free-form embedded text is capped at 500 words. Longer text is
rejected rather than silently truncated; writers should split it
into atomic observations.

### Cluster

A cluster is the durable identity of one accumulating signal during
one active lifetime. It has:

- a GUID;
- representative text and representative embedding;
- member observations;
- reinforcement count and distinct-author count;
- member observations from which first/latest evidence can be derived;
- evidence/suppression deadlines and expiry;
- decision state and rationale;
- current workflow association, epoch, and idempotency key;
- cooldown and outcome state; `next_review_at` is only the workflow
  system's `not_yet` hint.

Reinforcement counts member traces. Distinct authors approximate
independence. Same-author repetition is visible as such and should
not be treated as several independent agents.

## Biological model

| Biological inspiration | How Ceres Lite applies it |
|---|---|
| Individual organisms | Independent observers report what they encounter without consulting earlier reports. |
| Pheromone traces | Agents leave inexpensive observations in a shared environment. |
| Accumulating signals | The consolidator groups matching observations into clusters. |
| Reinforcement | Independent corroboration strengthens a signal. Repeated reports from the same source deserve less weight. |
| Evaporation | Unreinforced signals expire once workflow protections end. |
| Collective response | The consolidator selects work. The workflow system investigates and acts. |

The analogy ends at consolidation. Discovery is distributed, while a
strong agent periodically consolidates the traces. Once a signal
expires, the consolidator loses access to it permanently; audit
readers retain the historical record.

## Roles

### Observers: write-only

An observer records an issue in its own words while doing other work:

> nothing appears to be reading `legacy_status_code`; we may be able
> to delete it

Only the observation text and author identity are substantively
required. Location metadata is optional and ideally auto-captured:
repository, revision, and path are the useful core; location kind,
line range, symbol, and task context are extras.

Observers do **not** read the observation or cluster store before
writing. There is no pre-write search. An ordinary new write returns
no information about other observations; idempotent replay and
externally linked producer writes return the existing
observation/cluster identity and refresh status needed for producer
reconciliation. This independence is load-bearing:

- repeated traces remain evidence rather than echoes;
- agents do not anchor on prior wording;
- a noisy early observation cannot recruit matching observations;
- deduplication belongs to the consolidator, which can see context.

Exact independent traces therefore stay active. They are not erased
as duplicates at write time; if the consolidator groups them, they
reinforce the cluster.

### Consolidator: strong, bounded, agentic

The consolidator has two jobs:

1. cluster unclustered observations;
2. decide per affected cluster whether to dispatch, defer, or leave
   the issue explicitly unresolved.

It is fully agentic within a bounded invocation. It consolidates
active clusters only. Prepared context states whether the
active-cluster context is complete, empty, or partial; expired
records are filtered before summaries, counts, ranking, totals,
limits, and completeness. The agent chooses retrieval strategy:

- if complete active summaries fit, group paraphrases directly;
- if the active set is large, use semantic or keyword retrieval to shortlist;
- if a match is unclear, inspect original traces and prior outcomes.

Embeddings retrieve candidates; they never decide equivalence.
Similarity is aboutness, not intent. Opposite claims can be highly
similar, and near-identical identifiers can refer to different
things. The agent must separately ask:

- same maintenance issue?
- do the claims agree, or do they oppose each other?
- how much independent support exists?
- what happened in prior workflow epochs of this active cluster?
- does this merit a workflow slot now?

Bias false splits over false merges. A false split can be corrected
by later evidence; a false merge contaminates reinforcement,
dispatch rationale, and outcome suppression.

Dispatch is judgment, not a count threshold. A severe singleton may
dispatch. A heavily repeated cosmetic signal may defer. Every
dispatch or deferral records a specific rationale.

### Workflow system: owns investigation and execution

Ceres Lite assumes a workflow system already exists. It owns deep
investigation, evidence collection, certification, diffs, tests,
rollout, monitoring of waiting work, and the final decision to act or
not act.

Ceres Lite owns only:

- observation traces;
- active cluster identity and reinforcement;
- dispatch/defer judgment;
- workflow association and epoch identity;
- cooldown, suppression, recurrence, and active outcome state;
- final expiry and explicit archive retention.

Matching, dispatch eligibility, and audit access are distinct. An
active terminal cluster can accept fresh matching evidence while
cooldown blocks dispatch. An expired cluster can be audited
explicitly but cannot match, dispatch, or influence consolidation.

## Agent interface: decisions, state, and receipts

A **decision** is an instruction telling the executor how to handle
one issue. It is not a domain object. One structured decision names:

- observation IDs;
- action: `create`, `join`, `existing`, or `unresolved`;
- summary for a new cluster;
- target cluster for `join`/`existing`;
- disposition: `dispatch`, `defer`, or `unresolved`;
- title when dispatching;
- a specific rationale.

The consolidator may send several decisions in one
`submit_decisions` call, reducing model turns. That is its only
write tool; every other tool is a read, and lower-level mutations
stay inside the executor. Structured JSON decisions and native tool
calls decoded into the same envelope are supported. There is no
legacy line protocol.

The executor first validates the whole submission structurally.
A structural error rejects the envelope before any mutation or
receipt is persisted. It then translates each decision into one or
two logical operations (for example, create then dispatch) and
commits each logical operation together with its receipt. Semantic
failures are per-operation: independent operations can succeed even
if another fails, while dependents of a failed create are rejected.
A rejected operation leaves no partial change—for example, a failed
two-observation create assigns neither observation.

Replaying a successful operation returns its durable receipt with
status `already_applied` and does not repeat the work. Replaying a
rejected or pending operation retries it under the same identity.
For dispatch, the local reservation and pending receipt commit
before the external workflow call; retry completes only the external
phase under the same epoch and idempotency key.

### Decision examples

Create a cluster from two paraphrases and dispatch it:

```json
{"ref":"legacy-status","observation_ids":["obs:1","obs:2"],
 "action":"create","summary":"legacy_status_code appears unread",
 "disposition":"dispatch","title":"Investigate legacy_status_code removal",
 "rationale":"Two independent traces found no readers."}
```

Join a new report to an existing cluster and defer:

```json
{"ref":"reader-report","observation_ids":["obs:3"],
 "action":"join","target":"cluster:example",
 "disposition":"defer",
 "rationale":"Reader claim needs migration evidence before dispatch."}
```

Dispatch an existing cluster after new evidence has returned it to
`awaiting`. `existing` performs no new assignment; its
`observation_ids` are descriptive context, not checked membership or
scope evidence:

```json
{"ref":"retry-signal","observation_ids":["obs:4"],
 "action":"existing","target":"cluster:example",
 "disposition":"dispatch","title":"Investigate recurring signal",
 "rationale":"New post-outcome evidence satisfies recurrence."}
```

Leave an observation unresolved when assignment would be a guess:

```json
{"ref":"unclear","observation_ids":["obs:5"],
 "action":"unresolved","disposition":"unresolved",
 "rationale":"Cannot tell which service this trace describes."}
```

### `decision_state`: scheduling state

| `decision_state` | Meaning for the next pass |
|---|---|
| `awaiting` | The cluster needs judgment. Include it in eligible pending work when it has no reservation or live workflow. |
| `decided` | The current judgment is complete. An unchanged deferred cluster does not need another model call. Terminal workflow closure also lands here. |
| `reserved` | Workflow creation is pending. Reconcile the existing epoch and key before attempting new work. |
| `dispatched` | A workflow has been dispatched. Consult workflow state for ownership. |
| `expired` | The lifetime has ended. Exclude the cluster from every consolidator tool. |

### Differences that affect scheduling

- **Unresolved observation**: only `action: "unresolved"` with
  `disposition: "unresolved"` is supported. It creates no assignment,
  operation, receipt, or durable rationale; the observation remains
  pending for a later pass while fresh. Other dispositions paired
  with `action: "unresolved"` are not dispatch or defer decisions.
- **Unresolved cluster judgment** (an assigned cluster with
  `disposition: "unresolved"`): the executor records a deferral whose
  rationale is prefixed `unresolved:`. The cluster becomes
  `decided`; fresh ordinary evidence can return it to `awaiting`.
- **Defer**: the consolidator chooses to wait. Deferral is not a
  scheduled retry and has no review deadline; an unchanged deferred
  cluster is not selected by later passes. Fresh ordinary evidence
  joining while the cluster is unreserved and has no live workflow
  returns it to `awaiting`. A routine external scanner refresh
  leaves decision state alone. Deferring a reserved or
  workflow-owned cluster records judgment but does not pause, cancel,
  or transfer ownership.
- **`no_action`**: the workflow system has closed its investigation
  with that disposition and cooldown applies.
- **`not_yet`**: the workflow system still owns the work and may
  resume it later. It is not a consolidator deferral and does not
  authorize a second workflow.

### Worked example: report to expiry

Dates are in 2027 at the same UTC time. Defaults are a 90-day
evidence TTL and a 30-day `no_action` cooldown.

| Step | Cluster `status` | `decision_state` | Workflow state | Workflow disposition | Cooldown / dispatch eligibility |
|---|---|---|---|---|---|
| Jan 1: first report is clustered and deferred | `open` | `decided` | none | none | No cooldown. A later eligible decision may dispatch. |
| Jan 3: independent report joins | `open` | `awaiting` | none | none | Reinforcement is 2; evidence deadline moves to Apr 3. |
| Jan 3: consolidator dispatches epoch 1 | `open`, then `dispatched` | `reserved`, then `dispatched` | dispatch row `reserved`, then `open`; cluster none, then `open` | none | Reservation/workflow ownership blocks a second dispatch and expiry. |
| Jan 5: workflow closes `no_action` | `dropped` | `decided` | `completed` | `no_action` | Cooldown until Feb 4; matching remains allowed, dispatch does not. |
| Feb 4: cooldown ends, no new evidence | `dropped` | `decided` | `completed` | `no_action` | Still not dispatchable: recurrence needs one ordinary observation confirmed strictly after Jan 5. |
| Apr 3: evidence deadline reached | `expired` | `expired` | `completed` (archive) | `no_action` (archive) | Never dispatchable or matchable again. A fresh report starts a new cluster. |

Which field controls what:

- effective expiry (status plus ownership and deadlines) controls
  whether the consolidator can see or match the cluster;
- `decision_state` controls whether a pass schedules judgment or
  reservation reconciliation;
- workflow state controls ownership and duplicate-dispatch
  suppression;
- disposition, `cooldown_until`, and post-outcome evidence control
  redispatch eligibility after terminal closure.

Only eligible work can start. Dispatch eligibility is enforced at
dispatch time: the cluster must be in the pass's decision scope
(selected for judgment, or created/joined with new evidence during
the pass), active, not in cooldown, and—after a completed
outcome—reinforced by enough post-outcome observations. Editing a
summary is not an operation and cannot make an unrelated cluster
eligible.

## Workflow integration: dispatch epochs

Each dispatch creates one supporting dispatch record for one cluster
epoch. The client ID/idempotency key is:

```text
cluster:<cluster-guid>:epoch:<n>
```

The epoch and key are reserved atomically on the cluster before any
remote workflow call. After a crash or restart, reconciliation reuses
the same reservation. The workflow system must treat the client ID
idempotently: creating the same client ID twice returns the existing
workflow.

At most one workflow is open per cluster. New observations during
investigation reinforce the cluster; they do not create another
workflow.

Workflow states are:

- `open` — investigating; duplicate dispatch is suppressed;
- `not_yet` — legitimate but waiting; association remains open for
  monitoring, with reason and optional next-review time;
- `completed[done]` — work was done;
- `completed[no_action]` — investigation decided not to act.

Outcome reasons are durable provenance on the dispatch/cluster. They
are not rewritten as new observations, because that would contaminate
independent reinforcement.

Supported sequence: reserve dispatch, create the workflow
idempotently, record workflow identity, then record `not_yet` or a
terminal outcome for that dispatch. Outcome callbacks must not
precede workflow-identity recording or follow cluster expiry.
`open` is not an outcome transition; the `apply_outcome` helper
treats it as a no-op poll result. Completed-epoch replay is
idempotent, but other out-of-sequence callbacks are outside the
supported contract. Cluster disposition/cooldown/outcome fields
describe the latest terminal epoch and may remain visible while a
later epoch is reserved or open; dispatch rows are authoritative per
epoch.

## Concurrency model

Many observers and external producers may write concurrently using
separate `LiteStore` instances/connections against the shared SQLite
database; a single store connection is not a thread-shared writer.
The workflow system can run many workflows in parallel, but
identity/outcome callbacks for one dispatch must be serialized by
the integration. Within a shared Ceres Lite instance, schedule
**one consolidation pass at a time**. Cadence can be periodic or
driven by backlog.

Serializing consolidation reduces competing assignments and duplicate
cluster creation. This is a **scheduling assumption**, not a runtime
guarantee: the reference implementation does not add a pass lock,
lease, sharding, or coordination protocol. A serialized pass still
needs durable reservations and idempotent remote creation to recover
from crashes. Intake and logical decision operations serialize through SQLite
write transactions. Concurrent consolidation passes and concurrent
callbacks for the same dispatch are outside the supported model.

## External identity

Structured producers may attach an optional composite key:

```text
external_namespace + external_link_id
```

Both fields are optional, but they are both-or-neither. At most one
**active** observation owns the pair. Observation insertion,
dedicated cluster creation, and assignment commit atomically. A
newly inserted linked observation starts as a cluster of one awaiting
judgment; independent unlinked traces can later join and reinforce it.

The producer supplies a stable source-confirmation time
(`confirmed_at`; `created_at` is accepted as that timestamp). A newer
verified scan of the same active key refreshes freshness only: it
advances `confirmed_at` and the cluster evidence deadline while
preserving original text, source, creation time, membership, support
count, author count, workflow state, suppression deadline, and
decision state. Duplicate or older deliveries change nothing.
Receipt time alone never makes an old scan fresh. Silence is normal:
no missed-run action is taken, and ordinary lifecycle expiry applies.

A rescan is not independent reinforcement and does not satisfy a
post-outcome new-observation requirement. Recurrence is judged from
the evidence side of closure: an ordinary observation counts only
when its source-confirmation time (falling back to creation time) is
strictly later than the terminal outcome. A report confirmed before
closure but delivered after cooldown contributes zero; equal-time
evidence also contributes zero. Tradeoff: a scanner that
keeps confirming the same fact can keep a closed cluster visible
indefinitely without triggering another workflow. That visibility is
intentional—it prevents a duplicate identity bypassing suppression—
but it is not dispatch evidence.

After expiry, a fresh confirmation after the prior cutoff starts a
new observation and dedicated cluster under the same key. Support,
workflow state, and dispatch epochs do not transfer. A delayed
delivery whose confirmation is at or before the prior expiry cutoff
is stale and creates nothing. The active read API traverses:

```text
namespace/link → active observation → active cluster → workflow
```

Explicit archive APIs can list every historical identity under the
key. External identity is a layer on top of arbitrary observations,
not a requirement for them and not the equivalence mechanism.

Weekly example: scans on January 1, 8, 15, and 22 produce one
observation, one cluster, and one source of support. January 29 is
missed. With no other activity the cluster expires April 22. A
delayed retry of January 22 changes nothing. A new June 1 scan
starts fresh.

## Active-only lifecycle, decay, suppression, and recurrence

Expiry is final. Once a cluster expires, the consolidator cannot see
it, reason over it, join it, dispatch it, defer it, or revive it.
There is no revival tool, archived-match fallback, include-expired
option, cross-cluster link, or planning layer. A returning issue
starts with a new observation and cluster identity. Old rows remain
for explicit historical review.

Active means available for matching. Dispatch has additional
conditions. A cluster can accept fresh observations while a workflow
owns it or while cooldown blocks further work.

| Situation | Can it expire? | Can it start a workflow? |
|---|---|---|
| Awaiting decision or deferred | Yes, when evidence TTL runs out. | Only on an eligible agent decision. A single strong report may suffice. |
| Dispatch reserved | No. Reconcile the outstanding request first. | Retry only the reserved request with its existing key. |
| Workflow `open` | No, even after months of silence. | No. Keep the existing workflow. |
| Workflow `not_yet` | No. Review date does not end ownership. | No. Workflow resumes or closes the same workflow. |
| `completed[no_action]` | After both TTL and 30-day cooldown. | While active, after cooldown and at least one new post-outcome observation, subject to judgment. |
| `completed[done]` | After both TTL and 90-day suppression. | While active, after suppression and two new post-outcome observations, subject to judgment. |
| Expired | Final. Archive only. | Never. Old ID is closed permanently. |

### Two clocks and ownership

- **Evidence clock:** first observation starts it; deadline is latest
  qualifying evidence time + 90 days. Joining fresh evidence or a
  valid external rescan can advance it. Reading, retrying, deferring,
  reserving, or closing work cannot reset it.
- **Workflow clock:** actual terminal outcome time + applicable
  suppression window. New arrivals and later polls do not move it.
- **Effective expiry:** with no reservation or live workflow, expire
  at or after the later of evidence and suppression deadlines. If
  both have passed, expiry wins before a new join. A timer never
  dispatches work by itself.

Reference defaults, configurable in the store:

| Parameter | Default |
|---|---:|
| Cluster TTL | 90 days from latest qualifying evidence |
| `completed[no_action]` cooldown | 30 days |
| `completed[done]` suppression | 90 days |
| Post-`done` recurrence evidence | 2 new observations |

Deadlines are effective without a sweep. Reads filter due records;
mutation checks reject stale joins/dispatches/defers without partial
change. A sweep records final state and member retirement, but
correctness does not depend on sweep timing. Retired members stay
assigned to their original cluster and never recycle as pending.

Pending unclustered observations have an explicit backlog rule: they
remain pending across restarts and deferred passes until clustered or
until their own evidence deadline (`confirmed_at + TTL`), at which
point they retire as archive rows with no cluster. They do not
silently become fresh again.

This is the authoritative cluster-lifetime diagram. It is a
derived-state summary, not a stored-state machine: “Deferred” means
an active cluster whose latest consolidator judgment is
defer/unresolved-as-defer, and “Cooling” means a terminal workflow
outcome whose suppression/recurrence gates still apply. Fresh
evidence may join while reserved, owned, deferred, or cooling
without creating another workflow. Externally linked observations
enter directly as an assigned cluster of one awaiting judgment.

```mermaid
stateDiagram-v2
    [*] --> Pending: fresh observation
    Pending --> Active: create or join
    Pending --> Expired: evidence deadline
    Active --> Deferred: defer / unresolved judgment
    Deferred --> Active: fresh ordinary evidence
    Active --> Reserved: eligible dispatch decision
    Reserved --> Owned: workflow recorded
    Owned --> Owned: open / not_yet
    Owned --> Cooling: completed done or no_action
    Cooling --> Active: fresh evidence joins (still matchable)
    Cooling --> Expired: later deadline reached
    Active --> Expired: later deadline reached
    Deferred --> Expired: later deadline reached
    [*] --> NewPending: returning report, new IDs
    NewPending --> NewActive: create or join new cluster
```

`NewActive` then follows the same lifecycle as `Active`, but it is a
different cluster identity with fresh support and epoch numbering.
Redispatch from `Active` after cooling still requires suppression to
have ended, recurrence evidence, and an eligible agent judgment.

A cooling cluster can still match evidence. With no live owner or
reservation, expiry takes effect at the later of the evidence
deadline and the suppression deadline. A clock alone never launches
a workflow. Expiry has no outgoing transition to an active state;
the returning report is a separate start with a new ID.

### Dated examples

Dates are in 2027 at the same UTC time.

**A. Original signal fades.** January 1: report forms C1 and
dispatches epoch 1; evidence deadline April 1. January 5:
`no_action`; no new dispatch before February 4. February 4: cooldown
ends, C1 remains active. April 1: C1 and members leave the working
set even if no sweep ran. May 10: identical fresh report creates C2,
support one, no inherited outcome, first dispatch epoch 1.

**B. Fresh evidence before expiry.** Same start, but March 10 a
second observer confirms the issue. The report joins active C1,
evidence deadline moves to June 8, cooldown has ended, recurrence is
satisfied, and dispatch uses epoch 2.

**C. Workflow waits beyond TTL.** C1 is `not_yet` in January. April 1
passes; C1 remains active and owned, and a missed review date cannot
authorize a second workflow. May 1 it closes `done`; suppression
lasts until July 30. With no new evidence, C1 expires July 30. The
elapsed April evidence deadline cannot cut suppression short.

Keeping a cooling cluster visible prevents an identical report from
creating a new ID and bypassing cooldown. It remains matchable until
it actually expires.

See [Database](DATABASE.md) for the authoritative five-table schema,
index catalog, row-level lifecycle walkthrough, and migration rules.

## Opposing claims are ordinary observations

Opposing claims remain separate ordinary clusters. There is no
stored relationship, contradiction flag, recall callback, or special
tool between them. For example:

- “`legacy_status_code` appears unread; remove it”
- “Billing still reads `legacy_status_code`”

The consolidator must not merge those traces or count either as
support for the other. Repeats reinforce only the claim they support.
The second trace may be deferred if it proposes no independent work;
it remains searchable evidence.

A dispatch payload contains the dispatched cluster and its supporting
traces at reservation time. It is not expanded with other clusters,
and a payload already delivered to a workflow does not change when
later evidence arrives. Before certification, and again before a
consequential action if evidence may have changed, workflow
investigators refresh live evidence themselves. Exact identifier
lookup (`search_identifier`) scans raw active observations across all
clusters and pending/unclustered records, matches the identifier as a
whole token, and returns truthful pagination. Semantic and keyword
search provide context, but nearest-neighbor ranking can miss a
counterexample. An empty identifier search is never proof of safe
removal; investigators verify readers and rollout state against
authoritative sources and pause/reassess if evidence invalidates
certification. Recall and cancellation policy belong to the workflow
system, not Ceres Lite.

Temporal evidence is preserved in member traces. A later migration
observation can join a cluster and change the dispatch rationale
without erasing the earlier reader claim.

Existing databases from before this simplification may contain a
legacy competition table. New schemas do not create it, current code
does not read or write it, and opening such a database leaves old
rows untouched. Prior observations, clusters, dispatches, and
workflow history are preserved. Historical results that mention the
removed relationship are pre-change evidence.

## Bounded passes and recovery

A consolidator invocation is bounded by configured limits such as
maximum unclustered observations, pending decisions, model calls,
tool calls, and approximate token budget. Bounds pause work; they do
not discard it.

Recovery rules:

- expiry is recorded before candidate selection, and context is
  rebuilt from live active records on every invocation/resume;
- pending decisions are handled before new observations;
- reserved dispatches reconcile before new model work;
- malformed model output applies nothing and receives a delivered
  correction on retry;
- accepted operations are durable and are not replayed;
- budget exhaustion leaves unclustered/awaiting/reserved counts
  explicit;
- an idle pass makes zero model calls;
- retrieval results state total, returned, cursor, and completeness;
- action history keeps complete records only and marks omissions.

## Query and observability

Consolidators read active records only:

- active clusters and observations by ID;
- filtered active cluster/observation lists;
- semantic and keyword search over active clusters;
- exact whole-token identifier search over raw active observations,
  including pending/unclustered records, with pagination;
- prior workflow outcomes for an active cluster, including
  suppression state;
- active external-link existence, namespace lists, and chain;
- outstanding unclustered, awaiting, and reserved counts.

Workflow investigators refresh active evidence through those reads.
Humans and audit tooling may additionally use explicit archive APIs
for expired clusters/observations, external-link identities, cluster
history events, and workflow epochs. Archive access is outside the
consolidator tool surface and cannot feed expired candidates back
into a prompt.

Observers are the exception: write-only with respect to Ceres Lite.

## Invariants versus substitutions

### Preserve discovery and judgment

- cheap, free-form observation writes;
- independent, write-only observers;
- exactly two domain objects: observations and clusters;
- first-class embeddings for retrieval, never as equivalence proof;
- agent-selected retrieval rather than a mandatory search stage;
- bounded, resumable consolidation;
- reinforcement counting member traces, with distinct-author count
  as the independence signal and same-source repetition visible;
- semantic relationships inferred when needed, with persistent
  cross-cluster links kept out of the design.

### Preserve lifecycle and ownership

- active-only consolidation and final expiry;
- at most one active owner per external key;
- at most one open workflow per cluster;
- cluster-owned dispatch epochs and idempotent recovery;
- separation of consolidation from investigation and execution;
- durable receipts for logical operations (not structural envelope
  rejections or unresolved observations), truthful
  completeness/pagination for the stated search total, and no
  partial change from a rejected logical operation.

### Allow substitutions

Python, SQLite, physical indexes, the runtime adapter, model
providers, retrieval strategy, scheduling cadence, TTLs, cooldowns,
budgets, and the dummy workflow are reference choices. The
[implementation guide](IMPLEMENTATION.md#what-to-retain-when-porting)
states the behavior each replacement must preserve.

## Timestamp requirement: normalize to UTC

A port must normalize timestamps to UTC before ordering or comparing
them. For example, `14:00+02:00` and `12:00Z` are the same instant;
neither qualifies as later evidence.

**Reference limitation:** the current implementation parses offsets
but does not consistently normalize every stored timestamp to UTC,
and some ordering/comparison paths compare timestamp text. Mixed
offsets can therefore order incorrectly. This documentation pass
flags the limitation without changing runtime behavior; the fix
needs a separately authorized code change. Until then, every
timestamp supplied to or stored by the reference implementation—
producer confirmation times, store clock, workflow outcome/review
times, and time filters—must use canonical UTC at second precision:
`YYYY-MM-DDTHH:MM:SS+00:00`. Do not rely on naive timestamps,
fractional seconds, `Z`, or non-zero offsets being normalized.

## Historical lessons: what was dropped, and why

An earlier exploratory design used a general knowledge graph:
entities, typed edges, claim splitting, fuzzy entity linking,
multiple fixed model roles, candidate-work derivation, and keyword
mining. That machinery was removed because it was not load-bearing
for the coordination problem:

- entity identity became a second hard problem beside clustering;
- edge types, including a stored opposing-claim link, encoded
  distinctions the consolidator and investigators can judge from
  traces, cluster state, and exact identifier retrieval;
- fixed pipelines spent model calls on predetermined stages even
  when complete summaries were already in context;
- candidate-work derivation duplicated workflow-system ownership;
- claim splitting and alias resolution created failure modes that
  arbitrary atomic observations avoid;
- runtime-specific output hacks obscured the canonical contract.

The retained design keeps identity where it matters — observation,
cluster, dispatch epoch, workflow, and optional external key — and
leaves semantic judgment to the consolidator and investigators.

## Non-goals

Ceres Lite does not provide:

- a general-purpose knowledge graph or stored semantic
  relationships between clusters;
- entity resolution or alias management;
- claim splitting;
- automatic candidate-work derivation;
- workflow execution, certification, or rollout;
- a hosted service or stable public API;
- proof that dispatch choices improve real maintenance outcomes.

Those limits are part of the specification. See
[Evidence and limits](EVIDENCE.md).
