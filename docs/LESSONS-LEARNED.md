# Lessons learned: full Ceres → Ceres Lite

Full Ceres is **done as a direction** (the maintainer, 2026-12-29). It stays
in this repo/GitHub as the exploratory reference implementation and
evidence base. Do not continue the full-Ceres architecture. Ceres
Lite (`poc/lite/`, design in `LITE-DESIGN.md`, one-pager in
`LITE-ONE-PAGER.md`, implementation/evidence in `LITE.md`) is the
direction: a stigmergic core for arbitrary observations dispatching
candidate work to an existing generic workflow system.

## What full Ceres proved (keep)

- Embeddings are a candidate generator, not an equivalence decider:
  opposite recommendations outrank true duplicates. A judge decides
  ambiguous pairs.
- Atomic claims: bundled observations defeat dedup/contradiction;
  split into independently actionable/contradictable claims, sibling
  claims never pair, normative-vs-factual never merges.
- Provenance + source date are load-bearing: stale suppression,
  supersession vs contradiction, generation-scoped reintroduction.
- Materiality: contradictions block only when resolving them could
  change the action; derived-detail disagreements don't freeze a
  shared remedy.
- Identity is explicit: description-similarity merging collapses
  lookalikes (`KDTreeStats`/`KdTreeQueryStats`); renames merge only
  on alias/rename evidence, to current identity.
- Economics: exact-duplicate shortcut, inactive-pair skipping,
  verdict caching (prompt-versioned), dirty tracking, bounded
  parse-failure handling, loud model-outage degradation with
  circuit breaker — no-change sweeps cost zero model calls.
- Atomic claim leases, immutable observation IDs, deterministic
  work identity (type | canonical entity | generation).
- External validity is humbling: on a real raytracer repo, work
  precision was ~24 distinct actionable items from 31, ~10.5 model
  calls per distinct item, and semantic issues (dual SAH semantics,
  matrix convention, docs-vs-code) were missed. Success on designed
  scenarios is weak evidence; failures are strong evidence.

## What full Ceres overbuilt (drop)

- General graph + edge vocabulary (six core edges + descriptive
  edges) as source of truth. Relationships are fields, ID arrays,
  canonical pointers, status, and an append-only event log.
- Four model roles (splitter/triage/miner/sweep). One serialized
  consolidator; embeddings/mechanical retrieval are tools, and at
  low volume a large-context consolidator agent can cluster
  directly without embeddings.
- Structured predicates/types as the foundation. Arbitrary
  observations are the hard problem; structured enhancements can
  layer on later, not the reverse.
- Keyword/structured-signal gating of candidate generation, and
  dispatch as an observation-count threshold. Dispatch is
  consolidator judgment (severity, evidence, freshness, area
  traffic, competing observations, prior outcomes, cooldown,
  budget) with a recorded rationale.
- Deep contradiction resolution, evidence adjudication,
  certification, deployment safety inside Ceres. That belongs to
  the workflow system, which already dispatches investigators,
  certifies, rolls out, monitors (`not_yet`), completes
  (`done`/`no_action`), or drops work.
- Continuous decay/strength math for the POC. Simple TTL/cooldown,
  soft-flag only, history retained and queryable.

## The Lite shape that remains

```text
cheap arbitrary observations
→ consolidator agent clusters (embeddings as shortlist tool)
→ reinforcement / TTL decay (soft-flag)
→ consolidator dispatch judgment + rationale
→ one workflow item per cluster (client_id = cluster GUID + epoch)
→ workflow investigates: open / completed[done|no_action] / not_yet
→ outcome memory: cooldown, retention, revival, new epoch
```

Rich query API over observations/clusters/history/workflow epochs
for investigator agents, UI, and observability. At most one open
workflow per cluster. Generic workflow terminology only.


## Agentic consolidator lesson (Dec 29, 2026)

A pipeline that chooses retrieval order in code and asks a model to
judge selected pairs does not prove agent consolidation. The agent
must own tool choice: read summaries when they fit, search when they
do not, inspect traces when unclear, preserve competing claims, and
explain dispatch/defer from actual evidence. Code keeps only
invariants: atomic writes, eligibility, cooldowns, workflow identity.
