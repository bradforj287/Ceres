# Knowledge Graph Exploration

> "The golden example is feature flags being added to the system. Then a
> generic observation database that can be mined for other maintenance
> ideas that generate additional work items." — the maintainer

Can agents maintain a shared knowledge graph of maintenance work — the
well-defined kind (feature-flag removal, keyed by canonical ID) and the
fuzzy kind (observations agents stumble on during daily work) — without
duplicating, contradicting, or losing what they learn?

**Direction (Dec 29, 2026): Ceres Lite is the project.** Full Ceres
is done as a direction and remains as lessons learned / evidence
([`docs/LESSONS-LEARNED.md`](docs/LESSONS-LEARNED.md)); do not
continue the full-Ceres architecture. Start with the Lite one-pager
[`docs/LITE-ONE-PAGER.md`](docs/LITE-ONE-PAGER.md), design
[`docs/LITE-DESIGN.md`](docs/LITE-DESIGN.md), implementation/evidence
[`docs/LITE.md`](docs/LITE.md), code `poc/lite/`, demo
`python3 poc/lite/demo.py`.

**Historical full-Ceres design: [`docs/DESIGN.md`](docs/DESIGN.md)** — the full design:
golden example, embedding evidence, architecture (structured ingestion,
cheap write path, read path, offline mining sweep), data model
(entities / observations / work items / typed edges), worked examples
(deprecated field, permanent knob, wait-30-days, blocked-on-migration),
judge economics, open questions.

## Mission: executable specification (locked in Dec 29, 2026)

Ceres is a **validated reference implementation / executable
specification**. The P0 — and the point at which the mission
concludes — is an artifact that:

1. **Proves the architecture** end to end (structured golden path +
   fuzzy observation mining sharing one graph).
2. **Measures practicality**: inference economics by role, latency,
   failure behavior, idempotence — with dated simulation evidence,
   not assertions.
3. **Eliminates load-bearing ambiguities**: every design question
   that would change an implementer's decisions is answered in the
   docs or explicitly parked with the evidence for/against.
4. **Packages the evidence and design rationale** so a real
   implementer can rewrite the system for their own stack (the
   expected path: a hyper-customized internal stack will not run
   this code as-is, and is not asked to).

Explicitly **out of scope** unless separately approved: packaging,
installation, downloadable-library concerns, stable public APIs,
hosted-service/product polish, and making Ceres run as-is for
adopters. Optimize instead for invariants, algorithms, schemas,
simulations, failure modes, inference economics, and portability
rationale. Going further than the executable specification is not
opposed — it is simply outside the current mission.

## What's in here

- **`docs/DESIGN.md`** — design doc, readable cold.
- **`docs/DATABASE.md`** — thorough database reference: schema, invariants, lifecycles, edge types, worked row-level examples.
- **`docs/EVIDENCE-AND-GAPS.md`** — what is proven, what is merely
  plausible, severe unproven risks, and what would falsify the
  approach. Read before citing any score.
- **`docs/TEST-COVERAGE.md`** — flow-by-flow coverage matrix and prioritized e2e gaps.
- **`constellation-lab/`** — the embedding experiment: can MiniLM/BGE find
  the same work twice? Answer: embeddings find the topic cluster
  (Recall@10 ~100%) but the opposite recommendation usually outranks the
  true duplicate — similarity is aboutness, not intent. Embeddings =
  candidate generator; an LLM judge = dedup decider. See
  `constellation-lab/RESULTS.md`, including the extended model comparison.
- **`poc/`** — working proof of concept: SQLite graph, structured flag
  sync (golden path), generic observation DB, mining sweep with a
  pluggable judge (local local model tested), derived work items with
  structured preconditions, before/after graph UI. See `poc/README.md`.
  This is **full Ceres**, the exploratory reference implementation:
  general graph, six core edge types plus descriptive edges,
  splitter/triage/miner/sweep roles. It discovered the load-bearing
  invariants (atomic claims, provenance/source date, stale
  suppression, generations, materiality-aware contradiction blocking,
  claim leases, idempotent sweeps, verdict caching, loud degradation).
- **`poc/lite/`** — **Ceres Lite**, the arbitrary-observation-first
  simplified executable-spec candidate (Dec 29, 2026: the edge types
  were overkill). Same repo, clearly separated folder — not a new
  repo — because Lite is evaluated against full Ceres on identical
  scenarios sharing the judge/embedder/harnesses in `poc/`. Entities
  + atomic observations + candidate work + append-only event log;
  relationships as fields/arrays/canonical pointers; one periodic
  consolidator; judge only for ambiguous cases; false splits biased
  over false merges; work items are candidates for an external
  investigator/executor workflow. Design + comparison results:
  [`docs/LITE.md`](docs/LITE.md) and the stigmergic-core design doc
  [`docs/LITE-DESIGN.md`](docs/LITE-DESIGN.md), one-pager
  [`docs/LITE-ONE-PAGER.md`](docs/LITE-ONE-PAGER.md); layout: `poc/lite/README.md`.

## Run it

```sh
cd constellation-lab && .venv/bin/python lab.py && open graph.html
cd ../poc && ../constellation-lab/.venv/bin/python demo.py && open graph.html
```
