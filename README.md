# Ceres Lite

Many agents notice maintenance issues while doing other work: dead
code, stale flags, missing expiry, misleading comments, a helper
nobody calls. If every agent immediately creates a task, the result
is duplicates and noise. If observations are discarded, independent
rediscovery never becomes evidence.

Ceres Lite is the middle layer. It preserves cheap observations and
lets independent rediscovery guide which issues reach a generic
workflow system for investigation and execution.

## Core objects

Only two objects are domain concepts:

- **Observation** — a trace of something an agent or external
  producer noticed in the codebase or another authoritative source.
  The original report and its provenance are preserved.
- **Cluster** — the identity of one accumulating maintenance signal
  during one active lifetime. A cluster groups observations, carries
  their support, and tracks workflow ownership.

Decisions are the consolidator's agent interface, not a third domain
object. Dispatch epochs belong to workflow integration. The three
supporting tables—dispatch attempts, consolidation-operation
receipts, and audit events—are explained in one place in the
[database guide](docs/DATABASE.md#five-tables-two-concepts-three-operational-records).

**The consolidator consolidates active clusters only.** Once a
cluster expires, it is invisible to the consolidator, cannot be
joined or dispatched, and is never revived. If the same issue
returns, it starts as a fresh observation and cluster identity.
Expired rows remain only for explicit archive/audit review outside
the consolidator tools.

Terminal example: evidence and dispatch on January 1, closed
`no_action` January 5 remains matchable during cooldown, expires
April 1 if no fresh evidence arrives, and a May 10 report of the
same issue creates a new cluster whose first dispatch is epoch 1.
The old ID does not return.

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

## Architecture

This is the authoritative architecture diagram. The
[design](docs/DESIGN.md) explains the semantics and links back here.

```mermaid
flowchart TD
    OBS["Independent observers"]
    PROD["External producers"]
    STORE["Ceres Lite store<br/>observations + clusters"]
    CONS["Agentic consolidator<br/>active evidence only"]
    EXEC["Executor<br/>validate, reserve, record"]
    WF["Generic workflow system<br/>investigate + execute"]
    INV["Workflow investigators"]
    SRC["Codebase / authoritative sources"]

    OBS -->|"write-only observations"| STORE
    PROD -->|"write-only observations"| STORE
    STORE -->|"active evidence"| CONS
    CONS -->|"submit_decisions only"| EXEC
    EXEC -->|"group, defer, receipts"| STORE
    EXEC -->|"reserve epoch/key, then<br/>create workflow idempotently"| WF
    WF -->|"open / not_yet / completed outcome"| STORE
    WF --> INV
    INV -->|"read / refresh active evidence"| STORE
    INV -->|"verify facts"| SRC
```

There is deliberately no database feedback path to observers. They
report from the codebase or system of record, not from earlier
observations.

**Permanent design principle:** Ceres Lite stores observations,
cluster membership, and the minimum operational state necessary for
coordination. Semantic relationships between clusters are inferred by
intelligence when needed. Additional persistent relationship types
require explicit architectural justification and approval. This guard
prevents reinventing a knowledge graph one feature at a time.

The consolidator is an agent, not a fixed pipeline. It receives a
bounded batch and truthfully labelled context, chooses whether
retrieval is needed, groups observations, and submits structured
decisions. `submit_decisions` is its only write action; every other
tool is a read, and lower-level mutations stay inside the executor.
Invariants are enforced jointly by contract validation, executor
eligibility checks, SQLite constraints/transactions, the one-pass
scheduling assumption, and workflow-system idempotency.

## Reading order

| Start here | Then follow the behavior into code |
|---|---|
| 1. [README](README.md) · purpose and overview | 5. [`poc/lite/contract.py`](poc/lite/contract.py) · playbook and tools |
| 2. [docs/DESIGN.md](docs/DESIGN.md) · semantics | 6. [`poc/lite/core.py`](poc/lite/core.py) and [`poc/lite/agentic.py`](poc/lite/agentic.py) · execution |
| 3. [docs/DATABASE.md](docs/DATABASE.md) · persistent state | 7. [`poc/tests/test_ceres_lite.py`](poc/tests/test_ceres_lite.py) · expected behavior |
| 4. [docs/IMPLEMENTATION.md](docs/IMPLEMENTATION.md) · integration | 8. [docs/EVIDENCE.md](docs/EVIDENCE.md) · findings and limits |

## Quickstart (offline)

No model server, network, or third-party package is required:

```bash
python3 poc/lite/demo.py
```

Expected output:

```text
write obs:1 by agent:a (independent trace)
write obs:2 by agent:b (independent trace)
write obs:3 by agent:c (independent trace)
write obs:4 by agent:a (independent trace)
write obs:5 by agent:d (independent trace)
linked knob-removal:JK-3003 exists=True cluster-of-one=True workflow_linked=False rerun already_inserted=True existing=obs:knob-jk3003
consolidator mode=scripted model_calls=4 tool_calls=['submit_decisions', 'submit_decisions']
  cluster status=open workflow=None decision=defer reinforcement=1 rep='JK-3003 is permanent, do not remove'
  cluster status=open workflow=None decision=defer reinforcement=1 rep='JK-3003 knob removal candidate'
  cluster status=dispatched workflow=open decision=dispatch reinforcement=1 rep='KDTreeImpl is dead code'
    outcome=completed/done cluster_status=completed
  cluster status=dispatched workflow=open decision=dispatch reinforcement=2 rep='legacy_status_code appears unread'
    outcome=completed/done cluster_status=completed
  cluster status=open workflow=None decision=defer reinforcement=1 rep='settings icon slightly misaligned'
```

The two paraphrases about `legacy_status_code` form one cluster with
reinforcement 2 and dispatch once. The permanent-keep, cosmetic, and
externally linked knob observations defer. The dummy workflow then
records `completed/done` for both dispatched clusters; the cluster
lines above are printed before those outcomes are applied, so their
workflow state still reads `open`.

Default mode is **scripted**: deterministic decisions exercise the
store, contract, dispatch reservation, dummy workflow, and outcome
recording. That is executor evidence only. It does not show that a
model chooses well.

## Tests and acceptance fixtures

```bash
python3 -m unittest poc.tests.test_ceres_lite
python3 poc/lite/agentic_eval.py
```

The acceptance fixtures are also scripted by default. The small
fixture groups paraphrases from complete summaries with zero semantic
searches. The large fixture locates a buried match among noise
clusters, keeps an opposing claim in a separate ordinary cluster, dispatches a
high-impact singleton, and defers a heavily repeated weak signal.

## Model mode

Point the demo or fixtures at an already-running OpenAI-compatible
endpoint:

```bash
CERES_LITE_BASE_URL=https://api.example.com/v1 \
CERES_LITE_MODEL=<served-model-id> \
python3 poc/lite/demo.py --mode model \
  --embedding-model BAAI/bge-m3

CERES_LITE_BASE_URL=https://api.example.com/v1 \
CERES_LITE_MODEL=<served-model-id> \
python3 poc/lite/agentic_eval.py --mode model \
  --embedding-model BAAI/bge-m3
```

Semantic embeddings are optional. Install them only for model mode or
real retrieval:

```bash
python3 -m pip install -r requirements-optional.txt
```

The offline `hash` embedder is deterministic bag-of-words test
scaffolding, explicitly non-semantic.

## Documentation

- [Design](docs/DESIGN.md) — semantics, agent interface, lifecycle,
  concurrency model, invariants, and substitutions.
- [Database](docs/DATABASE.md) — authoritative five-table schema,
  diagram, index catalog, data dictionary, lifecycle walkthrough,
  timestamps, transactions, and migration.
- [Implementation guide](docs/IMPLEMENTATION.md) — code map, one
  bounded pass, worked trace, restart/retry/expiry behavior, and
  what to replace when porting.
- [Evidence and limits](docs/EVIDENCE.md) — measured results,
  scripted versus inference evidence, and open gaps.
- [Coverage map](docs/COVERAGE-MAP.md) — accounting for the 134
  pre-cleanup tests and later behavior changes.
- [Compact evidence data](poc/lite/evidence.json) — sanitized
  numbers behind the evidence summary.

## Scope

This repository is an executable specification, not a hosted service
or a stable library API. The durable core, canonical agent contract,
and replaceable runtime adapter are the porting boundary. A real
deployment is expected to adapt storage, model runtime, and workflow
integration to its own stack while preserving the semantics.

Earlier exploratory implementations and comparison harnesses were
removed from the current checkout during cleanup. They remain in Git
history at commit
[`6025bcd4e4e63ae35588b2f2f80ea0363dbedf20`](https://github.com/bradforj287/Ceres/tree/6025bcd4e4e63ae35588b2f2f80ea0363dbedf20).

## License

MIT. See [LICENSE](LICENSE).
