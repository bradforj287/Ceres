# Ceres Lite: The Stigmergic Core

## Purpose

Ceres Lite is a proof-of-concept design for distributed maintenance coordination among many agents working in an evolving codebase.

Agents frequently notice things while doing other work:

- “Nothing appears to be reading this flag.”
- “These two implementations seem to have diverged.”
- “This module looks dead.”
- “That abstraction is leaking.”
- “Someone should check whether this is still needed.”

Today, those observations are easily lost. If several agents notice the same issue independently, the system may either forget it or create duplicate work.

Ceres Lite provides the missing organic layer:

1. Agents cheaply record arbitrary observations.
2. A consolidator clusters observations that appear to concern the same maintenance issue.
3. Redundant observations reinforce the cluster.
4. Unreinforced clusters decay.
5. When the consolidator judges a cluster worth dispatching, it sends one candidate work item to an existing workflow system.
6. The workflow system investigates, monitors, completes, or drops the work.

Ceres Lite is not the workflow system. It does not investigate deeply, collect certification evidence, create diffs, run rollouts, or land code. Those responsibilities belong to the existing workflow layer.

The missing piece is the stigmergic core: a way for many agents to leave traces, have those traces accumulate or decay, and trigger coordinated action without a central planner understanding everything in advance.

## Design inspiration: stigmergy

Ant and bee colonies coordinate without a central knowledge graph or commander. Individuals leave local traces in the environment. Other individuals respond to those traces. Coordination emerges.

Pheromone trails suggest the fundamental mechanisms:

- **Cheap writes:** leaving a trace must be nearly frictionless.
- **Local signals:** observations attach to an issue, not to a global ontology.
- **Reinforcement:** repeated independent traces make the signal stronger.
- **Decay:** old traces fade unless refreshed.
- **Thresholds:** enough accumulated signal triggers collective action.
- **Probabilistic behavior:** the system tolerates noise and imperfect deduplication.
- **Emergence:** coordination comes from many local observations, not central planning.

A codebase is also an evolving, organic system, especially when many AI agents are changing it. Ceres Lite treats maintenance knowledge the same way: as traces that accumulate, compete, decay, and occasionally trigger work.

## Scope

### In scope

- Arbitrary free-form observations from agents.
- Cheap observation recording.
- Embedding-based candidate retrieval.
- Judge-assisted clustering of equivalent or related observations.
- Reinforcement from independent redundant observations.
- Simple TTL decay.
- Consolidator dispatch judgment, informed by reinforcement but not reduced to a count threshold.
- At most one open workflow per cluster.
- A simple formal contract with the workflow system.
- Minimal outcome memory to prevent immediate duplicate dispatch.
- Rich query API for observations, clusters, history, investigator agents, UI, and observability.
- Observation independence: observation-writing agents read only codebase/system of record, never observation/cluster databases.
- Soft deletion only: decay flags records expired/removed; history is retained.

### Out of scope

- Structured observation taxonomies as the foundation.
- General knowledge-graph edge types.
- Deep investigation.
- Evidence collection and certification.
- Contradiction adjudication as a Ceres responsibility.
- Diff creation, testing, rollout, or landing.
- Packaging, installation, stable public APIs, or product polish.

Structured observation types may be added later as an enhancement. The proof of concept focuses on the harder problem first: arbitrary observations. If the arbitrary-observation core works, structured types can make common cases cheaper. If the core only works for structured claims, it will be weak where real agent observations are messy.

## Core concepts

### Observation

An observation is exactly what an agent noticed, recorded cheaply and immutably.

```text
observations
------------
observation_id
text
author
created_at
location          -- cheap location object, see below
task_context      -- optional task the agent was doing
source / evidence reference
source_date
cluster_id        -- nullable until consolidation
embedding
```

Agents do not need to classify the observation, assign a deterministic key, identify a canonical entity, or decide whether it duplicates an existing observation. Their job is to write down what they noticed before the thought is lost.

Cheap recording is essential. If recording is expensive or bureaucratic, agents will not do it.

### Observation location metadata

Observations should carry a cheap location object whenever readily available:

```text
location:
  repository: "repo-name"
  revision: "commit-or-version"
  path: "src/billing/legacy_status.py"   # file or directory path
  kind: "file"                           # file | directory | module | service
  line_range: [120, 145]                 # optional
  symbol: "LegacyStatusReader"           # optional
```

Locked in: repository, revision, and path are the location core. Path may be a file or folder. Everything is optional and ideally auto-populated; kind, line range, and symbol are optional extras.

Not every observation is tied to a single file. In that case, the agent can call out a directory, module, service, or other codebase location if it is readily known.

Metadata must stay cheap. The only required field is the observation text. Location and context metadata are optional, lightweight, and ideally auto-captured from the agent's working context rather than manually filled out. Do not tax the observing agent with forms, taxonomy, or required fields. Location metadata helps clustering, investigator exploration, UI filtering, and judging whether observations concern the same area. It does not replace the free-form observation text.

### Cluster

A cluster is a thin formal object representing one accumulating maintenance signal.

```text
clusters
--------
cluster_id
representative_text
representative_embedding
reinforcement_count
observations_since_dispatch
first_seen_at
last_reinforced_at
expires_at
status
workflow_id
workflow_state
dispatch_epoch
cooldown_until
next_review_at
```

A cluster is not merely a set of linked observations. It is the durable identity for “this maintenance issue,” plus the small amount of state needed to:

- accumulate reinforcement;
- decay by TTL;
- dispatch at most one open workflow;
- remember completed, monitoring, or dropped outcomes;
- avoid immediate duplicate dispatch.

Observations are traces. The cluster is the accumulating signal.

### Consolidator

The consolidator is the only component that creates clusters and dispatches workflows.

It runs periodically as a serialized pass. It may run hourly, nightly, or when enough observations accumulate. Serialization matters more than exact cadence: one consolidator at a time prevents duplicate cluster creation and duplicate workflow dispatch.

The consolidator:

1. Reads unclustered observations.
2. Embeds each observation if needed.
3. Retrieves nearest active clusters by embedding similarity.
4. Uses a judge for plausible candidate matches.
5. Assigns the observation to an existing cluster or creates a new cluster.
6. Updates reinforcement and TTL.
7. Expires unreinforced clusters.
8. Decides which clusters are worth dispatching and dispatches those with no open workflow.
9. Polls or receives workflow outcomes and updates cluster state.

Agents write observations. The consolidator clusters and dispatches. The workflow system investigates and decides.

### Consolidator responsibilities and tools

The consolidator has two jobs:

1. **Cluster unclustered observations.**
2. **Dispatch workflow items when its judgment says a cluster is worth investigating.**

That is basically the whole role.

The consolidator is an agent with tools. It can query the observation and cluster databases, search semantically, inspect cluster history, update cluster summaries, assign observations, expire decayed clusters, and create workflow items.

Its clustering strategy is flexible:

- At low volume, it may pull all active cluster representatives and unclustered observations directly into context and reason over them.
- At higher volume, it may use embeddings and mechanical retrieval to shortlist candidate clusters, then reason over those candidates.
- It may combine strategies: embedding retrieval, keyword/entity search, recent-cluster scans, or direct context reading.

The architecture does not mandate one clustering algorithm. It mandates the boundary and outcome: unclustered observations become clustered, reinforcement/decay are updated, and worthwhile clusters are dispatched at most once per open workflow.

### Bounded consolidator work

Each consolidator invocation has configurable bounds:

- maximum unclustered observations per pass;
- token budget;
- tool-call budget.

Batch size alone does not bound retrieval cost, so token/tool-call limits are also required. When any limit is reached, the consolidator preserves completed decisions and leaves unfinished observations unclustered for the next pass. Completed items must not be processed twice on resume.

Proof-of-concept check: use a small batch where all cluster summaries fit in context, verify paraphrases group correctly with zero semantic searches, then verify the consolidator stops at the configured limit and resumes without reprocessing completed items.

## Embeddings and cluster descriptions

Embeddings are a first-class feature of the system.

Every observation has an embedding, computed when the observation is recorded or during consolidation. Observation embeddings support candidate retrieval, semantic search, investigator exploration, and UI discovery.

Clusters also have free-form text and an embedding:

- `representative_text`: a consolidator-maintained summary of the maintenance issue.
- `representative_embedding`: embedding of the representative text, or a centroid of member observation embeddings.

The representative text is not a structured predicate and does not replace the original observations. It is a readable summary for clustering, dispatch, search, and UI display. The consolidator may update it as new observations arrive, while preserving member observations as the underlying traces.

Cluster embeddings let the consolidator retrieve plausible candidate clusters for a new observation without reading every cluster. At low volume, a large-context consolidator may cluster directly from text. At higher volume, embeddings shortlist candidates and the consolidator agent makes the semantic decision.

## Observation independence: no feedback loop

Observation-writing agents must write observations purely from the underlying reality of the codebase and system of record.

They must not read the observation database or cluster database before writing. They must not base observations on other agents' observations. They should ignore Ceres state entirely while discovering maintenance issues.

This is essential. If agents write observations after reading prior observations, the system can develop a self-fulfilling feedback loop: observations beget observations, reinforcement stops meaning independent discovery, noise amplifies, and clusters lose contact with the underlying codebase.

Reinforcement is valuable only when it represents independent agents separately noticing the same reality.

The agents allowed to read the observation and cluster databases are:

- the consolidator, which clusters and dispatches;
- workflow investigator agents, which may inspect observations/clusters while investigating a dispatched workflow item;
- humans and observability tooling through the query API.

Observation-writing agents are not in that set. Their input is the codebase/system of record. Their output is a trace.

For the same reason, pre-write search by observation-writing agents is not part of the core design. It would contaminate independence. Deduplication belongs to the consolidator, not to the discovering agent.

## Clustering arbitrary observations

Arbitrary observations cannot reliably be deduplicated by deterministic keys. Two agents may describe the same issue in completely different words:

> “Nothing appears to be reading `legacy_status_code`.”

> “I searched the codebase and found no remaining consumers of the old status flag.”

There is no hash or keyword rule that reliably recognizes those as equivalent without risking false merges.

Therefore clustering is semantic. One example strategy is embedding-first retrieval:

```text
new observation
    ↓
embed
    ↓
retrieve nearest active clusters
    ↓
consolidator judges plausible candidates
    ↓
same issue / related but distinct / competing / unrelated
    ↓
join cluster or create new cluster
```

That sequence is an example, not a mandated pipeline. The consolidator may load all active cluster summaries into context, search by meaning or keyword, inspect history, or combine approaches. It can decide two observations belong together without calling semantic search.

Embeddings are the candidate generator. They answer:

> Which existing clusters are plausible matches worth examining?

The judge answers:

> Are these logically the same maintenance issue?

Embeddings must not decide equivalence by themselves. Opposite claims can be highly similar:

> “Nothing reads `legacy_status_code`.”

> “Billing still reads `legacy_status_code`.”

Those concern the same area but are not equivalent. They may form competing clusters or be dispatched as uncertainty for the workflow system to investigate.

### False splits versus false merges

The consolidator should bias toward false splits over false merges.

- A false split creates a duplicate cluster. That is untidy but recoverable.
- A false merge can erase a distinct issue or contradiction. That is more dangerous.

Duplicate observations are not merely waste. Independent redundancy is reinforcement signal. The system should preserve multiplicity while preventing duplicate workflow dispatch.

## Reinforcement

When an independent observation joins a cluster:

```text
reinforcement_count += 1
observations_since_dispatch += 1
last_reinforced_at = now
expires_at = now + TTL
```

Independence matters. The same agent repeating itself should not create the same signal as several agents independently noticing the issue. The proof of concept can approximate independence by author identity, session, or source.

Reinforcement is the pheromone strength. It tells the consolidator that the issue keeps being noticed by the colony.

## Simple decay

For the proof of concept, decay is timestamps and TTLs. No continuous strength equations are required. A final implementer can replace this with exponential decay, inhibitory signals, severity weighting, or learned thresholds.

### Active cluster decay

When a cluster is created or reinforced:

```text
expires_at = now + 30 days
```

The exact TTL is a parameter, not a tuned final value.

If nobody reinforces the cluster before expiry, the consolidator marks it expired. It remains in history but no longer counts as active signal.

If a new equivalent observation arrives later, the cluster can be revived:

```text
status = active
reinforcement_count = 1
expires_at = now + TTL
```

### Dispatch judgment

Reinforcement is evidence, not a rigid threshold.

A large cluster usually means many agents noticed the issue. But a cluster with one observation may still be important: perhaps few agents work in that area, the observation is severe, the evidence is strong, or the issue is novel and concrete.

Therefore the consolidator should use judgment—its intuition, informed by the cluster contents—to decide whether a work item should be dispatched. It considers:

- severity and potential impact;
- concreteness and evidence quality;
- reinforcement from independent observations;
- age and freshness;
- whether the area is heavily or lightly trafficked by agents;
- competing observations;
- prior completed or not-yet outcomes;
- cooldown state;
- dispatch budget and workflow load.

Simple guardrails still apply:

```text
dispatch only if cluster is active
and no open workflow exists
and cooldown has elapsed
and consolidator judges it worth workflow investigation
```

The consolidator should record a brief dispatch rationale. That rationale is not certification evidence; it is an audit trail for why the signal was sent.

This keeps the system organic. Counts inform judgment, but they do not replace it.

### Dropped workflow decay

If the workflow system investigates and drops the cluster, that decision should not suppress the issue forever. The codebase evolves. The workflow may have been correct at the time, or it may have missed something. If agents keep noticing the issue, the signal should eventually be reconsidered.

When a workflow is dropped:

```text
status = dropped
cooldown_until = now + 30 days
observations_since_dispatch = 0
```

Observations arriving during cooldown still join the cluster and extend its TTL, but they do not immediately redispatch it.

After cooldown, redispatch only if enough new observations arrived since the drop:

```text
if now >= cooldown_until
and observations_since_dispatch >= threshold:
    dispatch next epoch
```

If no new observations arrive, the cluster expires naturally.

### Completed workflow decay

When the workflow completes the work:

```text
status = completed
cooldown_until = now + 90 days
observations_since_dispatch = 0
```

Equivalent observations during the suppression window attach to history but do not redispatch. Afterward, strong recurrence can create a new epoch. That handles regressions, reintroduction, or incomplete fixes without immediate duplication.

Even without explicit completion, a fixed issue should naturally decay because new agents stop making the observation. Explicit completion lets Ceres resolve the cluster sooner.

### Monitoring workflow

Monitoring does not decay. While the workflow system says it is watching the issue, it owns the cluster.

```text
status = dispatched
workflow_state = monitoring
next_review_at = ...
```

New observations reinforce the cluster but never create a second open workflow. Monitoring eventually transitions to completed or dropped.

## Workflow interface contract

The workflow system is assumed to exist. Creating a workflow item spawns agents to investigate thoroughly and deeply whether something truly needs to happen. Those agents collect evidence, certify decisions, create diffs, run rollouts, land code, monitor waiting work, or decide that no work should be done.

Ceres Lite needs only the basics of that interface designed clearly.

### Create workflow item

When the consolidator judges a cluster worth dispatching, it creates a workflow item:

```text
create_workflow_item(
  client_id: "cluster:7f3a...:epoch:1",
  cluster_id: "7f3a...",
  summary: "legacy_status_code appears to have no readers",
  observations: [O101, O118, O143],
  reinforcement: 3,
  first_seen_at: ...,
  last_reinforced_at: ...
)
```

The cluster has a stable unique identifier, such as a GUID. That cluster ID, plus dispatch epoch, is the client identifier for workflow creation. It makes retries idempotent: creating the same cluster epoch twice returns the existing workflow item rather than spawning duplicate investigators.

The workflow system returns its own identifier:

```text
workflow_id: "W-8421"
state: "open"
```

Ceres stores `workflow_id` on the cluster.

### At most one open workflow per cluster

Invariant:

> A cluster can have zero or one open workflow. Never two.

Before dispatching, the consolidator checks whether the cluster already has an open workflow. New observations during investigation reinforce the cluster but do not create another workflow.

### Workflow states

The workflow item has three basic states.

#### Open

```text
workflow_id: W-8421
state: open
```

Meaning: agents are still investigating whether something truly needs to happen.

Ceres keeps the cluster dispatched and suppresses duplicate workflow creation.

#### Completed

```text
workflow_id: W-8421
state: completed
disposition: done | no_action
completed_at: ...
reason: optional
```

Meaning: investigation finished.

Completed has two dispositions:

- `done`: the work was done.
- `no_action`: agents decided not to do the work for a reason.

Ceres does not need the full evidence or certification rationale. It only needs the disposition so it can apply the right suppression/cooldown behavior:

- `done` starts a longer suppression window; strong recurrence later may create a new epoch.
- `no_action` starts cooldown; only new observations after completion count toward possible redispatch.

#### Not yet

```text
workflow_id: W-8421
state: not_yet
next_review_at: ...
reason: optional
```

Meaning: the work appears legitimate, but agents need to wait for something else to occur before maintenance can proceed. The workflow may monitor for weeks or months.

Ceres keeps the association open. The cluster remains dispatched, duplicate workflow creation is suppressed, and the workflow eventually transitions to completed.

### State machine

```text
active cluster
    ↓ consolidator judgment
workflow open
    ├─→ completed / done → suppression window → possible future epoch
    ├─→ completed / no_action → cooldown → possible future epoch if reinforced again
    └─→ not_yet → completed

active cluster with no reinforcement
    → expired
```

Ceres does not need to know how investigators collected evidence, how certification worked, why the workflow waited, what diff was produced, or how rollout happened. It only needs workflow identity and state.

## Example

Three agents independently write:

```text
O101: "Nothing appears to read legacy_status_code."
O118: "legacy_status_code looks unused."
O143: "I found no remaining consumers of the old status flag."
```

The consolidator clusters them:

```text
Cluster C17
representative: "legacy_status_code appears unused"
observations: O101, O118, O143
reinforcement: 3
status: active
expires_at: now + 30 days
```

The consolidator judges the cluster worth dispatching. It dispatches:

```text
dispatch_workflow(
  idempotency_key: "cluster:C17:epoch:1",
  cluster_id: "C17",
  summary: "legacy_status_code appears to have no readers",
  observations: [O101, O118, O143]
)
```

The workflow system returns `W-8421`. Ceres stores it on C17.

Possible outcomes:

- **Completed / done:** investigators verify no readers, remove the flag, land the change. C17 resolves. Future agents stop observing the issue.
- **Not yet:** investigators find a reader that will migrate next month. The workflow monitors. C17 remains dispatched and no duplicate workflow is created.
- **Completed / no_action:** investigators decide the flag is permanent or not worth removing. C17 enters cooldown. If agents keep noticing it after cooldown, enough new reinforcement can dispatch epoch 2.

## Relationship to full Ceres

Full Ceres explored a richer design: entities, observations, work, typed graph edges, descriptive relationships, claim splitting, triage, mining, fuzzy entity linking, hybrid search, and detailed contradiction handling.

That exploration was valuable. It identified load-bearing invariants:

- atomic or clusterable claims;
- provenance;
- stale suppression;
- materiality;
- idempotent consolidation;
- verdict caching;
- loud degradation when models are unavailable.

But full Ceres also grew complicated. Edge types and general graph machinery may be overkill for the fundamental problem.

Ceres Lite keeps the stigmergic core and removes the rest:

```text
observations → clusters → reinforcement/decay → consolidator judgment → workflow dispatch
```

Full Ceres remains the exploratory reference implementation. Ceres Lite is the simplified arbitrary-observation-first candidate for the executable specification. Both live in the same repository so their evidence can be compared directly.

## Query API and observability

Ceres Lite should expose a rich read API over observations and clusters. The same API should power:

- investigator agents spawned by the workflow system;
- consolidator tooling;
- a human UI;
- debugging and observability.

Investigators may poke around in Ceres while evaluating a dispatched cluster. They should be able to see the original observations, related clusters, competing observations, reinforcement history, prior workflow epochs, and decay state. Ceres is not only a dispatch mechanism; it is also a visible memory of what agents have noticed.

Representative queries:

```text
get_cluster(cluster_id)
list_clusters(status, updated_since, workflow_state)
search_clusters(query_text)
get_observation(observation_id)
list_observations(cluster_id)
search_observations(query_text)
list_cluster_history(cluster_id)
list_workflow_epochs(cluster_id)
```

Search should support both semantic search over observation/cluster text and structured filters over status, author, time, workflow state, and decay state.

### Soft deletion only

Decay does not physically delete records.

When a cluster expires, it is flagged:

```text
status = expired
expired_at = ...
```

When an observation or cluster is removed from active consideration, it is flagged removed/expired rather than erased. History remains available for observability, audit, investigator context, and later revival if the issue recurs.

Physical deletion, if ever needed for storage or privacy, is a separate archival policy. It is not part of the stigmergic core.

## Evaluation

Ceres Lite should be evaluated against full Ceres and simpler baselines on:

- arbitrary paraphrase clustering;
- related-but-distinct observations;
- competing or contradictory observations;
- scope differences;
- bundled or multi-issue observations;
- stale observations;
- false merge rate;
- false split rate;
- duplicate workflow dispatch rate;
- model calls per dispatched cluster;
- reinforcement and decay behavior over time;
- completed/no-action redispatch behavior;
- completed-cluster recurrence behavior;
- not-yet association correctness.

The key question is not whether clustering is perfect. It will not be.

The key question is:

> Does the stigmergic core produce enough correct, non-duplicate candidate work, cheaply enough, that the workflow system receives useful signals instead of noise or silence?

## Open parameters

The proof of concept should expose parameters rather than pretend they are tuned:

- cluster TTL;
- dispatch judgment criteria and budget;
- dropped cooldown;
- completed suppression window;
- embedding candidate threshold;
- judge confidence threshold;
- independence definition for reinforcement;
- consolidator cadence.

A final implementer can tune or replace these mechanisms. The proof of concept must show that the fundamental loop works.

## Summary

Ceres Lite is the environment in which many agent brains leave traces and coordinate.

Agents notice maintenance issues and write them down cheaply. The consolidator clusters those traces, reinforces repeated signals, decays stale ones, and dispatches one workflow when the consolidator judges a cluster worth investigating. The workflow system does the deep investigation and decides whether to fix, monitor, or drop the work.

That is the stigmergic core.

## Fully agentic consolidator (primary path)

The consolidator is not a fixed pipeline with a judge inside. It is a
strong agent with a persistent playbook, a bounded batch of
unclustered observations, and comprehensive tools: counts, cluster
summaries, meaning/keyword search, original-trace inspection, prior
workflow outcomes including expired/suppressed history, join/create
cluster, preserve competing claims, update summary, and dispatch or
defer with a specific evidence-based reason. The agent chooses the
next tool, inspects the result, and revises its approach. Retrieval
sequences in this document are examples, not architecture.

Bounds are explicit: maximum unclustered observations per pass plus
model/tool/token budgets. Unfinished observations remain unclustered
in storage for the next pass; completed decisions persist and are
never reprocessed.

Dispatch retries are cluster-owned. Epoch and idempotency key are
reserved atomically on the cluster before the remote workflow call
and reused after crash or restart. Two work rows for one cluster
cannot create two workflows. A legitimate later epoch requires
cooldown elapsed plus post-outcome evidence.

## Linked observations (structured-workflow layer)

Optional composite external link (`external_namespace` + `external_link_id`, both optional) on observations: composite-unique, idempotent
insert returning the existing row, queryable by linked ID, cluster of one
by definition until independent unlinked traces reinforce it. For
structured flows such as knob removal. Not load-bearing for arbitrary
observations.
