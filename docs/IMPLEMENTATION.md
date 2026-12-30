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

The SQLite schema has five tables:

- `observations` — immutable traces, location, external key,
  embedding, cluster assignment, confirmation/expiry timestamps;
- `clusters` — durable signal identity, representative, decision and
  workflow state, evidence/suppression/effective expiry;
- `dispatches` — one row per cluster workflow epoch;
- `consolidation_operations` — batch operation receipts;
- `events` — append-only audit history.

See [Database](DATABASE.md), the authoritative database guide, for
the diagram, exact schema, every column, defaults/nullability, index
catalog, status values, timestamp sources, transaction boundaries,
row-level lifecycle walkthrough, and migration. Routine queries
prefilter retired rows in SQL; stored status never replaces the
effective ownership/suppression/deadline checks.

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

Scope checks prevent a pass from deciding observations or clusters
outside its selected batch, except clusters it created or joined
during that pass.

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
later evidence joins as observations.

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

Each operation has a stable receipt identity derived from its
explicit `op_id` or from batch ID, index, and operation content.
Each logical operation and its receipt commit together in one
transaction: a rejected operation leaves no partial change (a
failed two-observation create assigns neither observation).
Re-submitting an applied batch returns `already_applied` receipts
and replays no side effect. Local reference resolution stays inside
the executor; the returned ref map contains only mappings to
currently active clusters, so replay after expiry cannot leak a
retired cluster ID through receipts or the model-facing summary. Re-submitting a rejected or pending
operation retries it under the same identity and completes it
exactly once. A failed create blocks its dependents without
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

Retain these semantics even if storage and runtime change:

- write-only, independent observation intake;
- arbitrary observation text as the primary input;
- optional composite external identity scoped to active lifetime,
  with source-confirmation refresh and fresh identity after expiry;
- active-only consolidation and final expiry; archive/audit separate;
- agent-selected grouping and dispatch/defer judgment;
- opposing claims as separate ordinary clusters, with no stored
  relationship between clusters;
- reinforcement plus distinct-author evidence;
- structured decisions with whole-envelope validation;
- durable receipts and duplicate-submission protection;
- pending-before-new and reserved-dispatch reconciliation;
- truthful completeness and complete-record history;
- cluster-owned epoch/idempotency reservation before remote calls;
- one open workflow per cluster;
- `open` / `not_yet` / `completed[done|no_action]` outcomes;
- evidence/workflow clocks, ownership protection, TTL, cooldown,
  suppression, and recurrence rules;
- outcome reasons as provenance, not new observations.

Replace these freely:

- SQLite storage;
- embedding model and vector index;
- model endpoint and native-tool implementation;
- workflow-system client;
- scheduling, authentication, and observability plumbing;
- decay constants, after measuring real outcomes.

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
