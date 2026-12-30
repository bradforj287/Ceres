# Ceres Lite — One Pager

## Idea

Many agents work in an evolving codebase. They notice maintenance issues. Ceres Lite lets them write those observations down cheaply, clusters related observations, and dispatches candidate work to an existing workflow system.

It is a stigmergic core: agents leave traces; traces accumulate, decay, and trigger action.

## Architecture

```text
agents
  ↓ cheap arbitrary observations
observation log
  ↓ consolidation pass
clusters
  ↓ consolidator judgment
workflow item
  ↓
workflow agents investigate deeply
  ↓
open / completed / not yet
```

## Pieces

**Observations** are free-form, immutable, and cheap to write. Agents do not classify, deduplicate, or assign keys. They just record what they noticed.

Observation-writing agents must not read the observation or cluster database. Their observations must be purely a function of the codebase/system of record, preserving independent reinforcement and preventing a self-fulfilling feedback loop. Only the consolidator, workflow investigator agents, humans, and observability tooling read Ceres data.

**Clusters** are thin formal objects representing one accumulating maintenance signal. A cluster has a GUID, representative text, member observations, reinforcement count, TTL/expiry, status, workflow ID, and dispatch epoch.

**Consolidator** is a fully agentic serialized pass: a strong model with a persistent playbook, bounded batch, and comprehensive tools (summaries, meaning/keyword search, trace inspection, prior outcomes, join/create/preserve-competing, dispatch/defer) chooses its own retrieval and dispatch strategy. Code enforces atomicity, cooldowns, and one open workflow per cluster; epoch/key are reserved on the cluster before the remote workflow call and reused after crash.

**Workflow system** already exists. Creating a workflow item spawns agents to investigate thoroughly whether something truly needs to happen. Ceres only needs workflow identity and state:

- `open`: still investigating.
- `completed`: done, or decided no action for a reason.
- `not_yet`: legitimate work, but waiting for something else.

## Clustering

Ultimately, an agent clusters. Embeddings and mechanical code are tools to help it.

At small volume, a large-context consolidator agent may read all unclustered observations plus active cluster representatives and cluster directly, without embeddings.

At larger volume, embeddings retrieve plausible candidate clusters cheaply, and the agent judges only those candidates. Embeddings find candidates; they do not decide equivalence.

Bias toward false splits over false merges. Duplicate clusters are recoverable. False merges can erase distinct issues or contradictions.

## Reinforcement and decay

Independent redundant observations reinforce a cluster. That is signal, not waste.

Unreinforced clusters decay by simple TTL and are flagged expired, not deleted. History remains queryable.

If a workflow completes with no action, the cluster enters cooldown. Only new observations after completion count toward redispatch. If observations keep coming, the issue can be dispatched again in a later epoch. If they stop, it decays away.

## Dispatch judgment

Dispatch is not a rigid count threshold. One observation in a quiet area may be important. Ten observations in a busy area may be trivial.

The consolidator uses judgment: severity, evidence, concreteness, reinforcement, freshness, area traffic, prior outcomes, cooldown, and dispatch budget. It records a brief rationale.

## API and observability

Rich query API over observations, clusters, history, workflow epochs, and search. Investigator agents can poke around in Ceres. The same API powers a UI.

Decay is soft-flag only. Nothing is physically deleted in the core.

## Summary

```text
cheap observations
→ agent consolidation into clusters
→ reinforcement and decay
→ consolidator judgment
→ one workflow item per cluster
→ workflow investigates: open / completed / not yet
```

That is the whole system.

Structured workflows may attach an optional composite external link `external_namespace`+`external_link_id` (idempotent insert, queryable by namespace/chain, cluster of one until reinforced) — a simple layer on top, not load-bearing for arbitrary observations.
