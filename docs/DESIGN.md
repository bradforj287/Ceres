# Ceres Lite design

Ceres Lite is the stigmergic middle layer between independent
maintenance observations and a generic workflow system. Agents leave
cheap traces. A strong consolidator clusters those traces, judges
whether a signal merits workflow capacity, and records the decision.
The workflow system investigates and executes.

The design goal is not a general knowledge graph. It is the smallest
durable state that makes independent rediscovery useful without
creating duplicate work.

**Permanent design principle:** Ceres Lite stores observations,
cluster membership, and the minimum operational state necessary for
coordination. Semantic relationships between clusters are inferred by
intelligence when needed. Additional persistent relationship types
require explicit architectural justification and approval. This guard
prevents reinventing a knowledge graph one feature at a time. The
removed competing-claim link was architectural residue from the
original graph design's `contradicts` edge, preserved during cleanup;
keeping opposing claims separate does not require a persistent
bidirectional relationship.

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
writing. There is no pre-write search and the write result contains
no hint about other observations. This independence is load-bearing:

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

## Core objects

### Observation

An observation is an immutable independent trace:

- stable observation ID;
- text and author;
- optional provenance;
- optional repository/revision/path and location extras;
- optional external identity;
- embedding and embedding-model name;
- cluster assignment after consolidation;
- creation time and audit events.

Free-form embedded text is capped at 500 words. Longer text is
rejected rather than silently truncated; writers should split it
into atomic observations.

### Cluster

A cluster is the durable identity of one accumulating signal. It has:

- a GUID;
- representative text and representative embedding;
- member observations;
- reinforcement count and distinct-author count;
- first/latest evidence and expiry;
- decision state and rationale;
- current workflow association, epoch, and idempotency key;
- cooldown, next-review, and outcome state.

Reinforcement counts member traces. Distinct authors approximate
independence. Same-author repetition is visible as such and should
not be treated as several independent agents.

### Decision

The canonical decision is one structured record per issue:

- observation IDs;
- action: `create`, `join`, `existing`, or `unresolved`;
- summary for a new cluster;
- target cluster for join/existing decisions;
- disposition: `dispatch`, `defer`, or `unresolved`;
- title when dispatching;
- specific rationale.

Structured JSON decisions and native tool calls decoded into the
same envelope are supported. There is no legacy line protocol.

Whole-envelope structural validation happens before mutation.
`submit_decisions` is the consolidator's only write action; all
other tools are reads and lower-level mutations are
executor-internal. Each logical operation and its receipt commit
together in one transaction, so a rejected operation leaves no
partial change: a failed two-observation create assigns neither
observation. Semantic failures produce per-operation receipts.
Duplicate batch submission returns `already_applied` receipts and
does not replay side effects; a rejected or pending operation may
be retried with the same identity and completes exactly once.
Dependents of a failed create are rejected; independent operations
in the same batch can still apply.

Only eligible work can start. Dispatch eligibility is enforced at
dispatch time, not assumed from how a cluster was reached: the
cluster must be in the pass's decision scope (selected for
judgment, or created/joined with new evidence during the pass),
active, not in cooldown, and — after a completed outcome —
reinforced by enough post-outcome observations. Editing a summary
is not an operation and cannot make an unrelated cluster eligible.

### Dispatch and workflow epoch

Each dispatch creates one dispatch record for one cluster epoch. The
client ID/idempotency key is:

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

```text
pending observation ──cluster──► active cluster ──dispatch──► reserved
       │                              │  ▲                         │
       └────────────── expiry         │  │ fresh evidence          ▼
                                      │  │                    open/not_yet
                                      ▼  │                         │
                                   expired ◄── terminal + deadlines ┘
                                      │
                         fresh report └─► new observation/cluster ID
```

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

## What was dropped, and why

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
