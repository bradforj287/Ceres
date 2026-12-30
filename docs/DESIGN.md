# Ceres Lite design

Ceres Lite is the stigmergic middle layer between independent
maintenance observations and a generic workflow system. Agents leave
cheap traces. A strong consolidator clusters those traces, judges
whether a signal merits workflow capacity, and records the decision.
The workflow system investigates and executes.

The design goal is not a general knowledge graph. It is the smallest
durable state that makes independent rediscovery useful without
creating duplicate work.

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

It is fully agentic within a bounded invocation. Prepared context
states whether cluster history is complete, empty, or partial. The
agent chooses retrieval strategy:

- if complete summaries fit, group paraphrases directly;
- if history is large, use semantic or keyword retrieval to shortlist;
- if a match is unclear, inspect original traces and prior outcomes.

Embeddings retrieve candidates; they never decide equivalence.
Similarity is aboutness, not intent. Opposite claims can be highly
similar, and near-identical identifiers can refer to different
things. The agent must separately ask:

- same maintenance issue?
- do the claims agree, or are they competing?
- how much independent support exists?
- what happened in prior workflow epochs?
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
- cluster identity and reinforcement;
- competing-claim links;
- dispatch/defer judgment;
- workflow association and epoch identity;
- cooldown, suppression, recurrence, and outcome history.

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
- competing cluster links;
- current workflow association, epoch, and idempotency key;
- cooldown, next-review, outcome, and drop-count state.

Reinforcement counts member traces. Distinct authors approximate
independence. Same-author repetition is visible as such and should
not be treated as several independent agents.

### Decision

The canonical decision is one structured record per issue:

- observation IDs;
- action: `create`, `join`, `preserve_competing`, `existing`, or
  `unresolved`;
- summary for a new or competing cluster;
- target cluster for join/existing decisions;
- disposition: `dispatch`, `defer`, or `unresolved`;
- title when dispatching;
- specific rationale.

Structured JSON decisions and native tool calls decoded into the
same envelope are supported. There is no legacy line protocol.

Whole-envelope structural validation happens before mutation.
Semantic failures produce per-operation receipts. Duplicate batch
submission returns `already_applied` receipts and does not replay
side effects. Dependents of a failed create are rejected;
independent operations in the same batch can still apply.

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

Both fields are optional, but they are both-or-neither. The pair is
unique. Reinserting the same pair returns the existing observation
idempotently. A newly inserted linked observation starts as a
cluster of one awaiting judgment; independent unlinked traces can
later join and reinforce it.

The read API can traverse:

```text
namespace/link → observation → cluster → workflow state/disposition
```

and list a namespace so a structured producer can manage progress.
External identity is a layer on top of arbitrary observations, not a
requirement for them and not the equivalence mechanism.

## Decay, suppression, and recurrence

Decay is deliberately simple: timestamps and soft flags, not
continuous strength equations.

Reference defaults:

| Parameter | Default |
|---|---:|
| Cluster TTL | 90 days from latest member evidence |
| `completed[no_action]` cooldown | 30 days |
| `completed[done]` suppression/retention | 90 days |
| Post-`done` recurrence evidence | 2 new observations |

Expired, dropped, and completed clusters retain history. Expiry is a
soft flag; later evidence can revive a cluster. Physical deletion or
archival is a separate retention policy, not part of the stigmergic
core.

After `completed[no_action]`, redispatch waits for cooldown and new
post-outcome evidence. After `completed[done]`, recurrence requires
the configured number of post-outcome observations. A `not_yet`
workflow does not decay away while monitoring continues.

These defaults are reference values, not tuned constants.

## Competing claims

Competing or contradictory claims remain separate clusters linked by
explicit competition records. For example:

- “`legacy_status_code` appears unread; remove it”
- “`legacy_status_code` must be kept; billing reads it”

The dispatch payload includes competing clusters and their traces so
workflow investigators can resolve the conflict with evidence.
Ceres Lite does not merge opposing claims into one averaged signal
and does not let a keyword rule silently suppress the other side.

Temporal evidence is preserved in member traces. A later migration
observation can join a cluster, update its summary, and change the
dispatch rationale without erasing the earlier reader claim.

## Bounded passes and recovery

A consolidator invocation is bounded by configured limits such as
maximum unclustered observations, pending decisions, model calls,
tool calls, and approximate token budget. Bounds pause work; they do
not discard it.

Recovery rules:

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

Consolidators, workflow investigators, humans, and tooling can read:

- clusters and observations by ID;
- filtered cluster/observation lists;
- semantic and keyword search;
- cluster history and workflow epochs;
- prior workflow outcomes, including expired/suppressed clusters;
- external-link existence, namespace lists, and full chain;
- outstanding unclustered, awaiting, and reserved counts.

Observers are the exception: write-only with respect to Ceres Lite.

## What was dropped, and why

An earlier exploratory design used a general knowledge graph:
entities, typed edges, claim splitting, fuzzy entity linking,
multiple fixed model roles, candidate-work derivation, and keyword
mining. That machinery was removed because it was not load-bearing
for the coordination problem:

- entity identity became a second hard problem beside clustering;
- edge types encoded distinctions the consolidator can judge from
  traces and cluster state;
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

- a general-purpose knowledge graph;
- entity resolution or alias management;
- claim splitting;
- automatic candidate-work derivation;
- workflow execution, certification, or rollout;
- a hosted service or stable public API;
- proof that dispatch choices improve real maintenance outcomes.

Those limits are part of the specification. See
[Evidence and limits](EVIDENCE.md).
