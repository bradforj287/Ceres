# Ceres Lite database

This is the authoritative database guide for the reference store.
The store is SQLite with five tables. There is no entity table,
graph-edge table, cluster-relationship table, or candidate-work
table. The schema below is the actual schema created by
`poc/lite/core.py`; legacy databases may retain extra columns or a
legacy competition table, which current code neither reads nor writes.

## Five tables, two concepts, three operational records

The agent reasons about two concepts: **observations** and
**clusters**. The other three tables are operational state:
**dispatches** freeze workflow attempts, **consolidation_operations**
make decision replay idempotent, and **events** preserve audit
history.

| Table | One row represents | Key detail |
|---|---|---|
| `observations` | One reported trace, optionally assigned to one cluster. | Nullable `cluster_id`; at most one active owner of an external key. |
| `clusters` | One maintenance signal during one lifetime. | Tool `id` plus stable `guid`; freshness, workflow ownership, and final expiry. |
| `dispatches` | One workflow attempt for a cluster and epoch. | Unique `(cluster_id, epoch)`, retry/idempotency key, reservation snapshot. |
| `consolidation_operations` | One durable operation receipt. | `op_id` identifies replay; `batch_id` groups a submission; receipt commits with its operation. |
| `events` | One audit entry for a change. | `object_type` + `object_id` identify the subject; history remains after expiry. |

This is the authoritative database-schema diagram:

```mermaid
flowchart LR
    OBS["observations<br/>id PK<br/>cluster_id nullable<br/>external key nullable"]
    CLU["clusters<br/>id PK, guid UNIQUE<br/>status, decision_state<br/>workflow ownership, expiry"]
    DIS["dispatches<br/>id PK<br/>cluster_id, epoch<br/>idempotency_key UNIQUE"]
    OPS["consolidation_operations<br/>op_id PK<br/>batch_id, status<br/>durable receipt"]
    EVT["events<br/>id PK<br/>object_type + object_id<br/>one conditional reference"]

    OBS -->|"each observation: 0..1 cluster<br/>each cluster: 0..many members<br/>logical cluster_id"| CLU
    DIS -->|"each dispatch: exactly 1 cluster<br/>each cluster: 0..many epochs<br/>logical cluster_id"| CLU
    EVT -.->|"one conditional logical reference:<br/>object_type selects exactly one<br/>observation, cluster, or dispatch"| SUBJECT["audited subject"]
    OPS -.->|"payload/result JSON may name a cluster<br/>for audit/replay; no cluster column"| CLU
```

SQLite enforces the primary keys, `clusters.guid` uniqueness,
`dispatches.idempotency_key` uniqueness,
`UNIQUE(dispatches.cluster_id, dispatches.epoch)`, and the partial
unique active-external-identity index. It does **not** enforce the
logical references above with foreign keys.

Store transactions and invariants enforce assignment, ownership, and
receipt atomicity. Expired IDs in durable receipts are stripped from
model-visible replay results. Architecture, bounded-pass, and
cluster-lifetime diagrams live in the
[README](../README.md#architecture),
[implementation guide](IMPLEMENTATION.md#consolidator-loop), and
[design](DESIGN.md#active-only-lifecycle-decay-suppression-and-recurrence)
respectively; this page is authoritative only for schema.

## Active versus archive

`status` alone is not the whole active definition. The store computes
one active predicate from status, ownership, and deadlines:

- a non-expired cluster with a reserved dispatch or live
  `open`/`not_yet` workflow is active and cannot expire;
- otherwise activity ends at the later of the effective evidence
  deadline—the later of stored `expires_at` and latest member
  evidence plus TTL—and any applicable terminal suppression deadline
  (`cooldown_until`);
- a clustered observation is active only when its own status is
  active and its cluster is active;
- a pending unclustered observation is active only before
  `confirmed_at` (falling back to `created_at`) plus cluster TTL.

At the deadline, expiry is already effective even if no sweep has
recorded it. `expire_due()` records `status='expired'`,
`decision_state='expired'` for clusters, member observation status,
and `expired_at` equal to the effective deadline. Expired rows are
archive/audit records only. Model-facing reads filter them before
ranking, limits, totals, pagination, and completeness.

Explicit archive APIs are `get_cluster_archive`,
`list_clusters_archive`, `get_observation_archive`,
`list_observations_archive`, `list_by_external_namespace_archive`,
`get_external_link_archive`, `list_cluster_history`, and
`list_workflow_epochs`. They are not consolidator tools.

## Schema

```sql
CREATE TABLE IF NOT EXISTS observations(
  id TEXT PRIMARY KEY, text TEXT NOT NULL, author TEXT NOT NULL,
  author_kind TEXT NOT NULL DEFAULT 'agent',
  provenance_json TEXT NOT NULL DEFAULT '{}',
  embedding BLOB, embedding_model TEXT,
  status TEXT NOT NULL DEFAULT 'active', cluster_id TEXT,
  repository TEXT, revision TEXT, path TEXT, location_kind TEXT,
  line_range TEXT, symbol TEXT, task_context TEXT,
  external_namespace TEXT, external_link_id TEXT,
  created_at TEXT NOT NULL, confirmed_at TEXT, expired_at TEXT);

CREATE TABLE IF NOT EXISTS clusters(
  id TEXT PRIMARY KEY, guid TEXT NOT NULL UNIQUE,
  representative_text TEXT NOT NULL, embedding BLOB,
  embedding_model TEXT,
  reinforcement INTEGER NOT NULL DEFAULT 1,
  distinct_authors INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'open',
  decision_state TEXT NOT NULL DEFAULT 'awaiting',
  decision_pending_since TEXT,
  dispatch_decision TEXT, dispatch_decision_reason TEXT,
  dispatch_decided_at TEXT, dispatch_id TEXT,
  workflow_id TEXT, workflow_state TEXT, disposition TEXT,
  dispatch_epoch INTEGER NOT NULL DEFAULT 0, idempotency_key TEXT,
  dispatch_reserved_epoch INTEGER, dispatch_reserved_key TEXT,
  dispatch_reserved_at TEXT, cooldown_until TEXT, expires_at TEXT,
  expired_at TEXT,
  next_review_at TEXT, outcome_at TEXT, outcome_reason TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS dispatches(
  id TEXT PRIMARY KEY, cluster_id TEXT NOT NULL,
  epoch INTEGER NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL, rationale TEXT,
  observation_ids_json TEXT NOT NULL DEFAULT '[]',
  workflow_id TEXT, workflow_state TEXT NOT NULL DEFAULT 'reserved',
  disposition TEXT, outcome_reason TEXT, next_review_at TEXT,
  reserved_at TEXT NOT NULL, dispatched_at TEXT, outcome_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(cluster_id, epoch));

CREATE TABLE IF NOT EXISTS consolidation_operations(
  op_id TEXT PRIMARY KEY, batch_id TEXT, op_index INTEGER,
  kind TEXT, payload_json TEXT, status TEXT, result_json TEXT,
  created_at TEXT, updated_at TEXT);

CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  actor TEXT, object_type TEXT, object_id TEXT, action TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}');

CREATE INDEX IF NOT EXISTS idx_observations_cluster
  ON observations(cluster_id);
CREATE INDEX IF NOT EXISTS idx_observations_unclustered
  ON observations(status, cluster_id, created_at, id);
CREATE INDEX IF NOT EXISTS idx_observations_active_created
  ON observations(created_at, id)
  WHERE status='active';
CREATE INDEX IF NOT EXISTS idx_observations_external_history
  ON observations(external_namespace, external_link_id,
                  created_at, id)
  WHERE external_namespace IS NOT NULL
    AND external_link_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_clusters_decision
  ON clusters(decision_state, status);
CREATE INDEX IF NOT EXISTS idx_clusters_active_updated
  ON clusters(updated_at DESC, id)
  WHERE status!='expired';
CREATE UNIQUE INDEX IF NOT EXISTS active_external_identity
  ON observations(external_namespace, external_link_id)
  WHERE status='active'
    AND external_namespace IS NOT NULL
    AND external_link_id IS NOT NULL;
```

The same index definitions are applied on fresh creation, migration,
and reopening. Migration also executes
`DROP INDEX IF EXISTS idx_dispatches_cluster`: that ordinary index
duplicated the automatic index backing
`UNIQUE(cluster_id, epoch)`. The uniqueness constraint and separate
`idempotency_key` uniqueness are preserved.

### Index catalog

Constraint-backed indexes are created by SQLite for primary keys and
unique constraints; their `sqlite_autoindex_*` names are not part of
the porting contract. The named indexes below are explicit.

| Index | Ordered columns | Predicate | Unique? | Supported query / purpose | Kind |
|---|---|---|---|---|---|
| `idx_observations_cluster` | `cluster_id` | — | No | Cluster membership, evidence deadline, member retirement. | Performance |
| `idx_observations_unclustered` | `status, cluster_id, created_at, id` | — | No | Pending work: `status='active' AND cluster_id IS NULL ORDER BY created_at,id`. | Performance |
| `idx_observations_active_created` | `created_at, id` | `status='active'` | No | Ordered active-observation reads/searches without scanning retired rows or temp-sorting. Routine SQL names it with `INDEXED BY`, because SQLite otherwise prefers the pending index on `status` plus a temp sort. | Performance |
| `idx_observations_external_history` | `external_namespace, external_link_id, created_at, id` | both key columns `IS NOT NULL` | No | One key's complete history, stale-delivery cutoff, archive chain, reuse checks. | Performance |
| `idx_clusters_decision` | `decision_state, status` | — | No | Awaiting-judgment prefilter (`decision_state='awaiting' AND status!='expired'`). | Performance |
| `idx_clusters_active_updated` | `updated_at DESC, id` | `status!='expired'` | No | Cluster listing/summaries in stored order without retired rows or temp sort. | Performance |
| `active_external_identity` | `external_namespace, external_link_id` | `status='active'` and both key columns `IS NOT NULL` | Yes | Enforces at most one active owner per external key; also supports active-owner lookup. | Constraint |

Table constraints additionally enforce observation/cluster/dispatch/
operation primary keys, `clusters.guid` uniqueness,
`dispatches.idempotency_key` uniqueness, and
`UNIQUE(dispatches.cluster_id, dispatches.epoch)`. That last
constraint-backed index is the dispatch-by-cluster/epoch access path;
no redundant ordinary index is kept.

Stored `status` is only a prefilter. Ownership, suppression, and
elapsed-deadline checks still run before ranking, limits, counts,
pagination, and completeness, including when no sweep has recorded
expiry. A scan of the active set is acceptable; retired history is
kept out of routine queries. No speculative per-field indexes, search
infrastructure, or extra tables are introduced.


SQLite reports primary-key columns as nullable in `PRAGMA table_info`
for historical reasons; the primary-key constraint still applies.
There are no declared foreign keys in the reference schema. Identity
relationships are enforced by store transactions and invariants:
observation `cluster_id` names a cluster, dispatch `cluster_id` names
its owning cluster, and event `object_id` names the audited object.

## Data dictionary

### `observations`

| Column | Null/default | Meaning |
|---|---|---|
| `id` | PK | Stable observation identity; immutable. A returning issue after expiry needs a new ID. |
| `text` | NOT NULL | Observer's arbitrary claim, capped at 500 words. |
| `author` | NOT NULL | Writer identity used for distinct-author evidence. |
| `author_kind` | NOT NULL, `'agent'` | Writer category. |
| `provenance_json` | NOT NULL, `'{}'` | Optional writer provenance object. |
| `embedding` | nullable | Vector blob for retrieval; never an equivalence decision. |
| `embedding_model` | nullable | Embedding space identity; mixing models is refused. |
| `status` | NOT NULL, `'active'` | `active` or `expired`. Effective expiry can precede the recorded status change. |
| `cluster_id` | nullable | Assigned cluster; null means pending. Retired members keep their original cluster ID. |
| `repository`, `revision`, `path` | nullable | Optional location core. |
| `location_kind`, `line_range`, `symbol`, `task_context` | nullable | Optional location/context extras. `line_range` may be JSON text. |
| `external_namespace`, `external_link_id` | nullable, both-or-neither | Optional composite producer identity. Unique only among active rows. |
| `created_at` | NOT NULL | Row creation/receipt timestamp unless the writer supplied a creation time; preserved on external refresh. Delivery time alone does not prove post-outcome evidence. |
| `confirmed_at` | nullable in schema, backfilled | Source-confirmation time. Ordinary traces fall back to `created_at` when no confirmation is supplied; external rescans advance only this mutable freshness field and never count as recurrence evidence. |
| `expired_at` | nullable | Effective expiry deadline when retirement is recorded. |

### `clusters`

| Column | Null/default | Meaning |
|---|---|---|
| `id` | PK | Cluster identity used by tools. |
| `guid` | NOT NULL UNIQUE | Stable GUID embedded in dispatch idempotency keys. |
| `representative_text` | NOT NULL | Summary set at creation; no summary-edit operation. |
| `embedding`, `embedding_model` | nullable | Representative/member-centroid retrieval vector and space. |
| `reinforcement` | NOT NULL, `1` | Active member trace count at last refresh. External rescans do not increment it. |
| `distinct_authors` | NOT NULL, `1` | Distinct member authors; rescans do not increment it. |
| `status` | NOT NULL, `'open'` | `open`, `dispatched`, `dropped`, `completed`, or `expired`. Terminal rows can still be active for matching. |
| `decision_state` | NOT NULL, `'awaiting'` | `awaiting`, `decided`, `reserved`, `dispatched`, or `expired`. |
| `decision_pending_since` | nullable | When current judgment became pending; preserved across restarts. |
| `dispatch_decision` | nullable | Latest `dispatch`/`defer` judgment. |
| `dispatch_decision_reason` | nullable | Specific rationale. |
| `dispatch_decided_at` | nullable | Judgment time; does not reset evidence TTL. |
| `dispatch_id` | nullable | Current/latest dispatch row. |
| `workflow_id` | nullable | Generic workflow system's identity. |
| `workflow_state` | nullable | `open`, `not_yet`, or `completed`; reservation is represented by reserved fields plus a dispatch row. |
| `disposition` | nullable | Terminal `done` or `no_action`. |
| `dispatch_epoch` | NOT NULL, `0` | Latest recorded workflow epoch; fresh cluster starts at epoch 1 on first dispatch. |
| `idempotency_key` | nullable | Latest recorded workflow client ID. |
| `dispatch_reserved_epoch` | nullable | Epoch frozen before remote workflow creation. |
| `dispatch_reserved_key` | nullable | Idempotency key frozen before remote creation; presence protects from expiry. |
| `dispatch_reserved_at` | nullable | Reservation time; retry does not reset evidence TTL. |
| `cooldown_until` | nullable | Terminal suppression deadline: outcome + 30 days for `no_action`, +90 for `done` by default. |
| `expires_at` | nullable | Evidence deadline: latest qualifying member confirmation + TTL. |
| `expired_at` | nullable | Effective final expiry deadline when recorded. |
| `next_review_at` | nullable | Workflow-owned `not_yet` review hint; does not end ownership or authorize dispatch. |
| `outcome_at` | nullable | Latest workflow outcome time. Terminal value starts suppression clock. |
| `outcome_reason` | nullable | Workflow outcome provenance. |
| `created_at`, `updated_at` | NOT NULL | Cluster creation and last mutation times. Reads do not update them. |

### `dispatches`

| Column | Null/default | Meaning |
|---|---|---|
| `id` | PK | Dispatch identity for outcome callbacks. |
| `cluster_id` | NOT NULL | Owning cluster. Unique with `epoch`. |
| `epoch` | NOT NULL | Per-cluster workflow epoch. |
| `idempotency_key` | NOT NULL UNIQUE | `cluster:<guid>:epoch:<n>`. |
| `title` | NOT NULL | Workflow title frozen at reservation. |
| `rationale` | nullable | Dispatch rationale frozen at reservation. |
| `observation_ids_json` | NOT NULL, `'[]'` | Supporting member IDs frozen at reservation. |
| `workflow_id` | nullable | Remote workflow identity once recorded. |
| `workflow_state` | NOT NULL, `'reserved'` | `reserved`, `open`, `not_yet`, or `completed`. |
| `disposition` | nullable | `done` or `no_action` when completed. |
| `outcome_reason` | nullable | Latest outcome reason. |
| `next_review_at` | nullable | `not_yet` review hint. |
| `reserved_at` | NOT NULL | Local reservation time. |
| `dispatched_at` | nullable | Remote identity recording time. |
| `outcome_at` | nullable | Terminal outcome time; replay does not move it. |
| `created_at`, `updated_at` | NOT NULL | Row creation/update times. |

### `consolidation_operations`

| Column | Null/default | Meaning |
|---|---|---|
| `op_id` | PK | Stable operation receipt identity. |
| `batch_id` | nullable | Submission identity. |
| `op_index` | nullable | Operation position in submission. |
| `kind` | nullable | Executor-internal `create`, `join`, `dispatch`, or `defer`. |
| `payload_json` | nullable | Submitted operation payload for audit/retry. |
| `status` | nullable | Stored `pending`, `applied`, or `rejected`; replay returns `already_applied` for an applied receipt. |
| `result_json` | nullable | Durable receipt. Model-visible replay strips expired cluster/observation/workflow identity from receipts and the returned local-ref map; the durable row remains for audit/idempotence. |
| `created_at`, `updated_at` | nullable | Receipt creation/update times. |

### `events`

| Column | Null/default | Meaning |
|---|---|---|
| `id` | PK autoincrement | Audit order. |
| `ts` | NOT NULL | Event recording time from store clock. |
| `actor` | nullable | Writer, consolidator, workflow, or system. |
| `object_type`, `object_id` | nullable | Audited observation/cluster/dispatch identity. |
| `action` | nullable | Created, joined, reserved, dispatched, outcome, refreshed, expired, etc. |
| `detail_json` | NOT NULL, `'{}'` | Structured audit detail, including effective expiry and member IDs. |

## Timestamp sources

**Porting requirement:** normalize timestamps to UTC before ordering
or comparing them. `14:00+02:00` and `12:00Z` are the same instant;
neither qualifies as later evidence. The reference implementation
parses offsets but does not consistently normalize stored timestamps
to UTC, and some SQL/text ordering and comparison paths can therefore
misorder mixed offsets. This is a flagged limitation for a separately
authorized code fix, not a schema behavior to preserve. Until then,
every supplied/stored timestamp—producer confirmation, store clock,
workflow outcome/review, and filters—must use canonical UTC second
precision (`YYYY-MM-DDTHH:MM:SS+00:00`); do not rely on naive,
fractional, `Z`, or non-zero-offset normalization.

- Evidence time is observation `confirmed_at`, falling back to
  `created_at` for ordinary/legacy rows without a confirmation. It
  is source time, not delivery/receipt time.
- Post-outcome recurrence counts only ordinary, non-externally-keyed
  member observations whose evidence time is **strictly later** than
  terminal `outcome_at`: one after `no_action`, two after `done`.
  Earlier or equal confirmation contributes zero even if delivered
  after cooldown. An external rescan advances mutable freshness only
  and contributes zero.
- Cluster `expires_at` is latest qualifying member evidence + TTL.
- Terminal suppression is actual dispatch `outcome_at` + window.
- Effective expiry is the later deadline when unprotected.
- `expired_at` is that effective deadline, even if the sweep records
  it later.
- Reads, retries, deferrals, reservation reconciliation, and outcome
  polls do not reset either clock.

## Transaction boundaries and row changes

| Operation | Rows changed atomically |
|---|---|
| Ordinary observation | One observation + event. Already-stale evidence is inserted expired. |
| First external identity | Observation + dedicated cluster + assignment + events. |
| External refresh | Existing observation `confirmed_at`, cluster `expires_at`/`updated_at`, refresh event. Text, source, creation, membership, support, authors, workflow, cooldown, and decision state are preserved. |
| Duplicate/older external delivery | No observation/cluster change. |
| External reuse after expiry | Due owner retired first in the same transaction; then new observation + new dedicated cluster + assignment + events. |
| Create/join decision operation | Observation assignment, cluster counts/embedding/evidence deadline/decision state, event, and receipt. |
| Defer | Cluster decision fields/state, event, and receipt. No clock reset. |
| Dispatch reservation | Dispatch row, cluster reserved epoch/key/state, event, and pending receipt before remote call. |
| Record workflow identity | Dispatch workflow fields and cluster ownership fields + event. |
| `not_yet` outcome | Dispatch/cluster workflow state, reason, review hint + event. Ownership continues. |
| Terminal outcome | Dispatch/cluster disposition, outcome time/reason, suppression deadline + event. Evidence deadline unchanged. |
| Expiry sweep | Cluster status/decision/`expired_at`, member observation status/`expired_at`, expiry events. Dispatches and membership are preserved. |
| Pending expiry | Observation status/`expired_at` + event; `cluster_id` remains null. |

Each logical `submit_decisions` operation and its receipt commit
together. A rejected operation leaves no partial assignment,
reservation, or workflow; only its rejected receipt is durable.
Receipt rows in the table above apply to `submit_decisions`;
direct executor-internal calls do not create
consolidation-operation receipts. Duplicate/older external delivery
may still retire a due owner or repair an orphan before deciding not
to refresh.

## Lifecycle walkthrough: one knob

Dates are in 2027 at the same UTC time. The external key is
`knob-removal` + `enable_legacy_scheduler`.

| When | Rows and timestamps that change | What does not change |
|---|---|---|
| Jan 1 intake | One keyed `observations` row (`created_at=confirmed_at=Jan 1`, `status='active'`), one dedicated `clusters` row (`decision_state='awaiting'`, evidence `expires_at=Apr 1`), assignment `observations.cluster_id`, creation events. | No dispatch or workflow yet; support is one. |
| Jan 1 dispatch | One `dispatches` row epoch 1 with frozen member IDs/title/rationale/idempotency key; cluster reserved fields, then workflow ownership when the remote ID is recorded; reservation/dispatch events. | Observation text, confirmation, and evidence deadline. |
| Jan 3 scanner refresh | Keyed observation `confirmed_at` advances Jan 1 → Jan 3; cluster evidence `expires_at` advances Apr 1 → Apr 3; refresh event. | Original text/source/`created_at`, membership, reinforcement, distinct authors, workflow, and decision state. Refresh is freshness, not support. |
| Jan 5 closure | Dispatch and cluster record `completed[no_action]`, `outcome_at=Jan 5`, reason, and `cooldown_until=Feb 4`; outcome event. | Evidence deadline remains Apr 3. The cluster remains matchable during cooldown. |
| Feb 10 late delivery | An ordinary observation confirmed Jan 3 is inserted with receipt/creation time Feb 10 and joins the cluster; membership, reinforcement/authors, and awaiting decision state update; join event. | Recurrence credit remains zero because Jan 3 is not strictly after Jan 5. Dispatch is rejected with no new reservation, despite delivery after cooldown. |
| Apr 3 expiry | Effective expiry is Apr 3, the later of evidence deadline Apr 3 and cooldown Feb 4. Reads exclude the cluster/members immediately; a sweep records cluster/member `status='expired'`, decision state, and `expired_at=Apr 3`, plus expiry events. | IDs, text, membership, dispatch epoch 1, outcome, receipts, and events remain as archive history. |
| May 10 reappearance | A fresh keyed confirmation after the Apr 3 cutoff inserts a **new** observation and dedicated cluster under the same external key, with new events and `decision_state='awaiting'`. | Old support, outcome, cooldown, and epoch do not transfer; first dispatch of the new cluster is epoch 1. |

Why scanner refresh never adds support: the scanner is reconfirming
the same source item, not supplying an independent trace. Counting
each rescan would let one producer manufacture reinforcement and
post-outcome recurrence by repeating itself. Refresh therefore keeps
the signal visible while the condition is reconfirmed, but only
independent ordinary observations can reinforce or satisfy recurrence.

## Migration

Opening a pre-lifecycle database:

1. adds `observations.confirmed_at`, `observations.expired_at`, and
   `clusters.expired_at` if missing;
2. backfills `confirmed_at` from `created_at`;
3. if the old lifetime `UNIQUE(external_namespace, external_link_id)`
   table constraint exists, rebuilds `observations` without it,
   preserving every row and legacy extra columns;
4. creates the active-only partial unique index and the performance
   indexes in the catalog above, with identical definitions on
   migration and every reopening;
5. drops redundant `idx_dispatches_cluster` if present, preserving
   `UNIQUE(cluster_id, epoch)` and idempotency-key uniqueness;
6. leaves legacy tables/rows and historical dispatches/events intact.

A legacy expired cluster whose members still say `active` is cleaned
up by expiry/intake before key reuse, so the partial index cannot
block a fresh identity.
