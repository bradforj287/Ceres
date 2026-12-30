# Ceres Lite database

The reference store is SQLite with five tables. There is no entity
table, graph-edge table, cluster-relationship table, or candidate-work
table. The schema below is the actual schema created by
`poc/lite/core.py`; legacy databases may retain extra columns or a
legacy competition table, which current code neither reads nor writes.

## Active versus archive

`status` alone is not the whole active definition. The store computes
one active predicate from status, ownership, and deadlines:

- a cluster with a reserved dispatch or live `open`/`not_yet`
  workflow is active and cannot expire;
- otherwise a cluster is active only before the later of its evidence
  deadline (`expires_at`) and any terminal suppression deadline
  (`cooldown_until`);
- a clustered observation is active only while its cluster is active;
- a pending unclustered observation is active only before
  `confirmed_at + cluster TTL`.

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
CREATE TABLE observations(
  id TEXT PRIMARY KEY, text TEXT NOT NULL, author TEXT NOT NULL,
  author_kind TEXT NOT NULL DEFAULT 'agent',
  provenance_json TEXT NOT NULL DEFAULT '{}',
  embedding BLOB, embedding_model TEXT,
  status TEXT NOT NULL DEFAULT 'active', cluster_id TEXT,
  repository TEXT, revision TEXT, path TEXT, location_kind TEXT,
  line_range TEXT, symbol TEXT, task_context TEXT,
  external_namespace TEXT, external_link_id TEXT,
  created_at TEXT NOT NULL, confirmed_at TEXT, expired_at TEXT);

CREATE TABLE clusters(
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

CREATE TABLE dispatches(
  id TEXT PRIMARY KEY, cluster_id TEXT NOT NULL,
  epoch INTEGER NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL, rationale TEXT,
  observation_ids_json TEXT NOT NULL DEFAULT '[]',
  workflow_id TEXT, workflow_state TEXT NOT NULL DEFAULT 'reserved',
  disposition TEXT, outcome_reason TEXT, next_review_at TEXT,
  reserved_at TEXT NOT NULL, dispatched_at TEXT, outcome_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(cluster_id, epoch));

CREATE TABLE consolidation_operations(
  op_id TEXT PRIMARY KEY, batch_id TEXT, op_index INTEGER,
  kind TEXT, payload_json TEXT, status TEXT, result_json TEXT,
  created_at TEXT, updated_at TEXT);

CREATE TABLE events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  actor TEXT, object_type TEXT, object_id TEXT, action TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}');

CREATE INDEX idx_observations_cluster
  ON observations(cluster_id);
CREATE INDEX idx_observations_unclustered
  ON observations(status, cluster_id, created_at, id);
CREATE INDEX idx_clusters_decision
  ON clusters(decision_state, status);
CREATE INDEX idx_dispatches_cluster
  ON dispatches(cluster_id, epoch);
CREATE UNIQUE INDEX active_external_identity
  ON observations(external_namespace, external_link_id)
  WHERE status='active'
    AND external_namespace IS NOT NULL
    AND external_link_id IS NOT NULL;
```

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
| `created_at` | NOT NULL | Observation creation/source timestamp; preserved on external refresh. |
| `confirmed_at` | nullable in schema, backfilled | Latest qualifying source-confirmation time. Ordinary traces use creation time; external rescans advance only this freshness field. |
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
| `status` | nullable | `pending`, `applied`, `already_applied`, or `rejected`. |
| `result_json` | nullable | Durable receipt. Model-visible replay strips expired cluster/observation/workflow identity. |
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

- Evidence time is observation `confirmed_at` (or `created_at` for
  legacy rows). It is source time, not receipt time for external
  rescans.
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

## Migration

Opening a pre-lifecycle database:

1. adds `observations.confirmed_at`, `observations.expired_at`, and
   `clusters.expired_at` if missing;
2. backfills `confirmed_at` from `created_at`;
3. if the old lifetime `UNIQUE(external_namespace, external_link_id)`
   table constraint exists, rebuilds `observations` without it,
   preserving every row and legacy extra columns;
4. creates the active-only partial unique index;
5. leaves legacy tables/rows and historical dispatches/events intact.

A legacy expired cluster whose members still say `active` is cleaned
up by expiry/intake before key reuse, so the partial index cannot
block a fresh identity.
