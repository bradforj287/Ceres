# Ceres Lite implementation guide

This guide maps the design to code and shows what to retain or
replace when porting Ceres Lite to another stack.

## Boundary

Three layers are deliberately separate:

1. **Durable core** — storage, identity, eligibility, receipts,
   dispatch reservation, outcomes, and recovery state.
2. **Canonical agent contract** — playbook, prepared-context
   semantics, read tools, and structured decisions.
3. **Runtime adapter** — model endpoint, request limits, sampling,
   native tool-call decoding, diagnostics, and stop metadata.

Porting rule: keep the core semantics and contract; replace the
runtime adapter and workflow integration. Do not encode one model's
output quirks or token limits into consolidation meaning.

The permanent design principle and invariants are defined in
[Design](DESIGN.md#invariants-versus-substitutions). In short: store
observations, cluster membership, and minimum operational state;
infer semantic relationships when needed rather than persisting new
relationship types.

## Code map

| File | Responsibility |
|---|---|
| `poc/lite/__init__.py` | Explicit public interface; `LiteStore` and `AgenticConsolidator` are the entry points |
| `poc/lite/core.py` | SQLite durable store: active lifecycle, observations, clusters, dispatches, receipts, events, active/archive read APIs, outcomes |
| `poc/lite/contract.py` | Runtime-neutral playbook, tool specs, decision schema, envelope validation, truthful result/history compaction |
| `poc/lite/agentic.py` | Consolidator tools and bounded agent loop; atomic grouping/dispatch operations and recovery |
| `poc/lite/runtime_adapter.py` | OpenAI-compatible model adapter; structured JSON and native tool-call decoding; diagnostics |
| `poc/lite/embeddings.py` | Lite-owned embedder interface, offline hash embedder, optional sentence-transformers embedder, vector codecs |
| `poc/lite/dummy_workflow.py` | Runnable generic workflow example with idempotent client IDs and keyword-policy outcomes |
| `poc/lite/demo.py` | Offline scripted quickstart; optional configured model mode |
| `poc/lite/agentic_eval.py` | Small/large acceptance fixtures; scripted by default, model mode optional |
| `poc/lite/evidence.json` | Compact sanitized evidence numbers |
| `poc/tests/test_ceres_lite.py` | Retained behavior tests |

There is no fixed consolidation pipeline, graph schema, entity
registry, claim splitter, miner, or legacy line decoder in the
current checkout.

## Storage schema

The SQLite schema has five tables: the two domain concepts
(`observations`, `clusters`) and three supporting operational records
(`dispatches`, `consolidation_operations`, `events`). Their
responsibilities are explained in one place in the
[database guide](DATABASE.md#five-tables-two-concepts-three-operational-records),
which is authoritative for the diagram, exact schema, columns,
defaults/nullability, index catalog, status values, timestamp
sources, transaction boundaries, row-level lifecycle walkthrough,
and migration. Routine queries prefilter retired rows in SQL; stored
status never replaces effective ownership/suppression/deadline
checks.

New databases have no cluster-relationship table. Opening a
pre-simplification database leaves any legacy competition table and
rows untouched; current code neither reads nor writes them. Opening a
pre-lifecycle database adds confirmation/expiry columns and replaces
lifetime external-key uniqueness with an active-only partial unique
index while preserving history.

Opening a database with embeddings from a different model than the
configured embedder is refused. Mixing embedding spaces silently
would make retrieval scores meaningless.

## Worked trace: two paraphrases to one workflow

The offline demo seeds five arbitrary observations and one externally
linked observation. The important path is:

1. `agent:a` writes “nothing appears to be reading
   `legacy_status_code`”.
2. `agent:b` independently writes “`legacy_status_code` looks unread
   now”.
3. Neither writer reads the store or receives a duplicate hint.
4. A linked `knob-removal:JK-3003` observation creates a cluster of
   one awaiting judgment. Reinserting the same composite key without
   a newer source confirmation returns the existing observation and
   refreshes nothing.
5. The first consolidator pass decides the pending linked cluster:
   defer, because the structured flow owns the next step.
6. The second pass receives the five unclustered observations plus
   complete active-cluster context. It submits structured decisions
   together:
   - create one `legacy_status_code` cluster from both paraphrases
     and dispatch;
   - create and dispatch the dead-code singleton;
   - create and defer the permanent-keep claim;
   - create and defer the cosmetic signal.
7. Before the dummy workflow is called, each dispatch reserves its
   epoch and idempotency key locally.
8. The dummy workflow creates one workflow per client ID. Replaying
   the same payload returns the existing workflow.
9. Investigation outcomes are recorded against dispatch IDs. Both
   dispatched clusters become `completed[done]`, remain matchable
   through suppression, and eventually expire finally. Their rows
   then remain archive-only.

Run it:

```bash
python3 poc/lite/demo.py
```

Use `--out <directory>` to retain `lite.db` and `demo-report.json`.
Without `--out`, the demo uses an in-memory store.

## Consolidator loop

`AgenticConsolidator.run()`:

1. records expiry already effective, then reconciles reserved
   dispatches with the workflow system, without model calls;
2. selects active awaiting-judgment clusters before new observations;
3. otherwise selects a bounded batch of active unclustered
   observations;
4. prepares context from live records with explicit completeness:
   - selected observations;
   - awaiting clusters;
   - reserved dispatch cluster IDs;
   - active-cluster context: complete, empty, or partial;
   - outstanding counts and remaining budgets;
5. asks the model for exactly one JSON action per turn;
6. executes active read tools or structured decisions through
   `ConsolidatorTools`;
7. rejects premature `finish` while scoped work remains;
8. pauses explicitly on model, tool, token, batch, pending, or parse
   limits.

Resume rebuilds context from live active records. No saved prompt,
cached result, or prior tool history is reused across invocations,
so retired candidates cannot re-enter through resume state. Within a
pass, context is rebuilt each turn; mutation checks still evaluate
deadlines at write time.

This is the authoritative bounded-pass diagram:

```mermaid
flowchart TD
    START["Start one scheduled pass"]
    EXP["Record expiry already effective"]
    REC["Reconcile reserved dispatches<br/>same epoch + idempotency key"]
    PEND{"Awaiting judgments?"}
    SELECTP["Select pending judgments first"]
    SELECTN["Select bounded new observations"]
    WORK{"Any new scoped work<br/>or reserved dispatch?"}
    CTX["Prepare live active context<br/>complete / empty / partial"]
    MODEL["Consolidator chooses next action"]
    RETRIEVE["Optional active read<br/>retrieval only if needed"]
    SUBMIT["submit_decisions<br/>one or many decisions"]
    VALIDATE{"Whole submission<br/>structurally valid?"}
    REJECT["Reject envelope<br/>no mutation or receipt"]
    EXEC["Execute logical operations<br/>each commits with its receipt"]
    DISPATCH["Reserve epoch/key locally<br/>then create workflow idempotently"]
    OUT{"Scoped work decided<br/>or explicitly unresolved?"}
    BOUND{"Bound reached or<br/>dispatch still pending?"}
    FINISH["Finish pass"]
    PAUSE["Resumable pause<br/>pending work preserved"]

    START --> EXP --> REC --> PEND
    PEND -->|"yes"| SELECTP --> CTX
    PEND -->|"no"| SELECTN --> WORK
    WORK -->|"yes"| CTX
    WORK -->|"no: idle, zero model calls"| FINISH
    CTX --> MODEL
    MODEL -->|"need evidence"| RETRIEVE --> MODEL
    MODEL -->|"decide"| SUBMIT --> VALIDATE
    VALIDATE -->|"no"| REJECT --> MODEL
    VALIDATE -->|"yes"| EXEC
    EXEC -->|"dispatch operation"| DISPATCH --> OUT
    EXEC -->|"create / join / defer"| OUT
    OUT -->|"yes"| FINISH
    OUT -->|"no"| BOUND
    BOUND -->|"yes"| PAUSE
    BOUND -->|"no"| MODEL
    PAUSE -.->|"next scheduled pass"| START
```

Embedding search is one optional retrieval choice, not a mandatory
stage. Reservation recovery happens before model work, and pending
judgments are selected before new reports. A pass is idle with zero
model calls only when there is no selected awaiting work, no selected
unclustered work, and no reserved dispatch. Reserved-only work that
reconciliation cannot complete is reported in outstanding counts; it
is not by itself scoped model work, although the current runner may
enter the model loop and accept `finish` with the reservation still
outstanding.

Scope restricts create/join observation IDs and existing-cluster
disposition targets. A cluster created or joined during the pass
becomes in scope for its accompanying disposition. Read tools remain
active-only but are not limited to decision scope. Unresolved-action
and `existing` observation IDs are not scope-checked.

### Read tools

- `counts`
- `outstanding_work`
- `list_cluster_summaries`
- `search_meaning`
- `search_keyword`
- `search_identifier` — exact whole-token raw-observation lookup
  across clustered and pending records, paginated
- `inspect_cluster`
- `inspect_observation`
- `prior_workflow_outcomes`

All read tools are active-only and filter expired records before
ranking, limiting, totals, pagination, and completeness. There is no
include-expired option. Direct inspection of an expired ID returns
unavailable without content. Paginated reads return `total`,
`returned`, `cursor`, `next_cursor`, and `complete`. A partial page
is never presented as the whole active set.

### Write interface

`submit_decisions` is the only model-facing write. The agent chooses
its reads and submits one or many structured decisions; every other
tool is a read. Canonical decisions translate to executor-internal
operations (`create`, `join`, `dispatch`, `defer`) that are not
tools and cannot be invoked by the model. There is no summary-edit
operation: a cluster's representative text is set at creation, and
later evidence joins as observations. Decision examples,
`decision_state` scheduling meanings, and unresolved/defer
distinctions are defined in
[Design](DESIGN.md#agent-interface-decisions-state-and-receipts).

## Restart and retry semantics

### Malformed model output

Structured JSON and native tool calls are supported. Malformed JSON,
missing tool names, malformed native-tool arguments, and legacy line
input are rejected before mutation.

On parse failure, the next prompt includes the error category, offset,
correction instruction, and an explicit “do not replay accepted
operations” notice. Bounded parse retries pause the pass with pending
work preserved.

### Batch replay

Receipt identity is the executor-internal `op_id` when supplied,
otherwise a hash of batch ID, operation index, and normalized
operation content. Model decisions do not set `op_id`. Stored
receipt statuses are `pending`, `applied`, and `rejected`;
`already_applied` is returned when an applied receipt is replayed.
Each logical operation and its receipt commit together in one
transaction: a rejected operation leaves no partial change (a
failed two-observation create assigns neither observation).
Re-submitting an applied batch returns `already_applied` receipts
and replays no side effect. Local reference resolution stays inside
the executor; the returned ref map contains only mappings to
currently active clusters, so replay after expiry cannot leak a
retired cluster ID through receipts or the model-facing summary. Re-submitting a rejected or pending
operation retries it only on resubmission under the same identity.
Pending dispatch recovery may repeat the external creation call with
the same epoch and idempotency key; exactly one workflow requires
the workflow system to honor that key. A failed create blocks its
dependents without
blocking independent operations.

Dispatch eligibility is checked at dispatch time: decision scope
(selected awaiting cluster, or one created/joined with new evidence
in the pass), active lifecycle, cooldown, post-outcome recurrence,
and one open workflow per cluster across retries. Recurrence counts
ordinary evidence confirmed strictly after the terminal outcome
(one after `no_action`, two after `done`); late delivery of
earlier/equal evidence and external rescans contribute zero. An expired or
out-of-scope cluster cannot launch work. Stale join/dispatch/defer
operations fail without partial mutation and must be replanned
against the active set; receipts and reservation recovery remain
intact.

### Crash after remote workflow creation

Dispatch is two-phase:

1. reserve epoch/key and commit locally;
2. call the workflow system with the idempotency key;
3. record the returned workflow ID.

If the process crashes after remote creation but before recording,
restart reconciliation reuses the same key. An idempotent workflow
system returns the existing workflow, so exactly one workflow exists
for the epoch.

### Budget pause

If a pass creates a cluster and then exhausts its model-call budget,
the cluster remains awaiting judgment. The next pass selects pending
decisions before new observations. Pending unclustered observations
also survive restarts until clustered or until their evidence
deadline, when they retire archive-only and never recycle. If
nothing active is outstanding, the runner returns idle with zero
model calls.

## Workflow integration

A workflow adapter needs one creation operation:

```python
create_workflow_item(payload) -> {
    "workflow_id": "...",
    "state": "open",
    "client_id": payload["idempotency_key"],
    "idempotent_replay": False,
}
```

The payload contains:

- idempotency key, cluster ID/GUID, dispatch ID and epoch;
- title and dispatch rationale;
- representative text;
- supporting observations with author and location;
- reinforcement and distinct-author counts;
- freshness and cluster expiry.

The payload is a reservation-time snapshot of the dispatched cluster;
it does not expand to other clusters and does not mutate when later
evidence arrives. A reservation freezes epoch, idempotency key,
title, rationale, and supporting observation IDs. It does not freeze
the cluster against fresh matching evidence or workflow outcomes.
On retry, epoch/key/title/rationale/member IDs are reread from the
dispatch row; cluster ownership and outcome state are reread from
the cluster. Investigators refresh evidence through active reads,
especially `search_identifier(identifier, limit, cursor)`, which
scans raw active observations across clustered and pending records
and reports total/returned/next_cursor/complete truthfully.

Outcomes return through `apply_outcome(store, dispatch_id, outcome)`
or `LiteStore.record_workflow_outcome(...)`:

```python
{"state": "not_yet", "reason": "...", "next_review_at": "..."}
{"state": "completed", "disposition": "done", "reason": "..."}
{"state": "completed", "disposition": "no_action", "reason": "..."}
```

Completed-epoch callback replay is idempotent and cannot move a
dispatch backwards to `not_yet` or change its disposition.

`DummyWorkflowSystem` is only a runnable example. Its keyword policy
is not evidence that real investigations choose well.

## Embeddings

`get_embedder("hash")` returns a deterministic bag-of-words embedder
for offline tests and demo. It is explicitly non-semantic.

For semantic retrieval:

```bash
python3 -m pip install -r requirements-optional.txt
```

then pass a sentence-transformers model name such as `BAAI/bge-m3`.
The dependency is imported lazily only when requested.

Embeddings are stored for observations and cluster representatives.
Cluster representative embeddings are member centroids, refreshed on
join. Search scores retrieve candidates; the consolidator decides
equivalence, opposition, and dispatch.

## Model runtime adapter

`OpenAICompatibleAdapter` requires explicit configuration:

```python
adapter = OpenAICompatibleAdapter(
    base_url="https://api.example.com/v1",
    model="<served-model-id>",
    max_tokens=8000,
)
```

Optional API keys are passed explicitly by the caller; demo and
fixture commands read the key from an environment variable named by
`--api-key-env`.

The adapter records diagnostics including finish reason, token usage,
latency, prompt hash/size, requested output limit, and native tool
call count. Effective server limits remain `unknown` unless the
endpoint reports them.

Native tool calls take precedence over accompanying prose. The first
native call is decoded into the canonical action envelope; additional
calls are counted in diagnostics because the contract is one action
per turn.

## What to retain when porting

The invariant/substitution boundary is defined in
[Design](DESIGN.md#invariants-versus-substitutions). A replacement
must preserve the behavior in the right-hand column:

| Reference choice | Behavior the replacement must preserve |
|---|---|
| Python | Same contract, state transitions, receipt and recovery semantics; language is not semantic. |
| SQLite | Atomic logical operation + receipt, active-only filtering before ranking/limits/totals, one active external-key owner, one dispatch row per cluster epoch, archive separation. |
| Physical indexes | Retired history stays out of routine work; stored status remains only a prefilter and effective deadlines still decide activity. |
| Runtime adapter / model provider | Canonical playbook and structured decisions stay runtime-neutral; malformed output mutates nothing; native/structured decoding reaches the same envelope. |
| Retrieval strategy / embedding model | Embeddings retrieve candidates only; agent-selected retrieval, truthful completeness/pagination, no mandatory semantic search, no equivalence by similarity. |
| Scheduling cadence | One consolidation pass at a time per shared instance; pending judgments before new reports; reserved dispatches reconcile before model work; bounds pause rather than discard. |
| TTLs, cooldowns, budgets | Final expiry, ownership protection, suppression/recurrence gates, bounded resumable passes, and explicit outstanding counts. |
| Dummy workflow | Idempotent creation by cluster-owned client ID, one open workflow per cluster, `open` / `not_yet` / `completed[done|no_action]` outcomes, outcome reasons as provenance rather than observations. |

Retain in every port:

- write-only, independent observation intake;
- arbitrary observation text as the primary input;
- optional composite external identity scoped to active lifetime,
  with source-confirmation refresh and fresh identity after expiry;
- active-only consolidation and final expiry; archive/audit separate;
- agent-selected grouping and dispatch/defer judgment;
- opposing claims as separate ordinary clusters, with no stored
  relationship between clusters;
- reinforcement plus distinct-author evidence;
- structured decisions with whole-envelope structural validation;
- durable receipts and duplicate-submission protection;
- pending-before-new and reserved-dispatch reconciliation;
- truthful completeness and complete-record history;
- cluster-owned epoch/idempotency reservation before remote calls;
- one open workflow per cluster;
- evidence/workflow clocks, ownership protection, TTL, cooldown,
  suppression, and recurrence rules.

## Concurrency and scheduling

Many observers/external producers may write concurrently through
separate `LiteStore` instances/connections; one store connection is
not a thread-shared writer. The workflow system may run workflows in
parallel, but callbacks for one dispatch must be serialized.
Schedule one
consolidation pass at a time within a shared Ceres Lite instance,
periodically or by backlog. Serialization is a scheduling
assumption, not a runtime-enforced lock/lease/sharding protocol.
Durable reservations and idempotent workflow creation remain required
for crash recovery. See
[Design](DESIGN.md#concurrency-model).

## Timestamp porting requirement

Normalize timestamps to UTC before ordering or comparing them:
`14:00+02:00` and `12:00Z` are the same instant and neither is later
evidence. The reference implementation does not consistently
normalize mixed offsets and some paths compare timestamp text, so
mixed-offset ordering can be wrong. That is a flagged limitation,
not behavior to preserve; this documentation pass does not change
runtime code. Until then use canonical UTC second precision
(`YYYY-MM-DDTHH:MM:SS+00:00`) for producer, clock, outcome/review,
and filter timestamps; do not rely on naive, fractional, `Z`, or
non-zero-offset normalization.

## Verification commands

Offline, from a fresh checkout:

```bash
python3 poc/lite/demo.py
python3 poc/lite/agentic_eval.py
python3 -m unittest poc.tests.test_ceres_lite
```

Model-mode verification additionally requires a running endpoint and
semantic embedding dependency:

```bash
CERES_LITE_BASE_URL=https://api.example.com/v1 \
CERES_LITE_MODEL=<served-model-id> \
python3 poc/lite/agentic_eval.py --mode model \
  --embedding-model BAAI/bge-m3
```

Scripted passes prove executor behavior. Model passes are inference
evidence. Keep that distinction in every report.
