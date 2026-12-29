# Ceres database reference

The store is a single SQLite database (default `poc/kg.db`), created and
migrated by `poc/kg.py` (`SCHEMA` + `KG._migrate`). This document is the
authoritative description of what is stored, what each column means, who
writes and reads it, and which invariants the code maintains — and,
where relevant, which invariants are design intent that the PoC does
not yet enforce (marked **not yet enforced**).

Design rationale lives in [DESIGN.md](DESIGN.md); this file describes
the physical store. Test coverage of the flows that touch these tables
is in [TEST-COVERAGE.md](TEST-COVERAGE.md).

## Principles that shape the schema

1. **Three node kinds, one edge table.** Entities (durable things),
   observations (immutable claims), work items (derived intentions).
   Everything else is a typed, directed edge between them. There are no
   foreign keys; `*_kind` + `*_id` pairs in `edges` are the references,
   resolved in code. This keeps the schema stable as edge types grow.
2. **Append-only history.** Observations are never edited or deleted.
   Corrections are new observations plus `contradicts` edges (closed
   with the resolution record in evidence) and closed validity windows.
   Merges are pointers (`canonical_id` + a `duplicates` edge), never rewrites —
   so every merge is reversible by deleting/closing one edge.
3. **Canonical vs derived data.** Entities, observations, work items,
   and edges are canonical. Embeddings, the FTS5 search index, and the
   judge cache are derived: each can be dropped and rebuilt from
   canonical text (embeddings by re-encoding, the index via
   `rebuild_search_index()`, the cache by re-judging). Entity summaries
   are designed as a derived view but **not implemented** (deferred
   post-v1).
4. **Temporal validity.** Observations and edges carry
   `valid_from` / `valid_until`. A fact that stops being true is
   invalidated (window closed), not deleted, so "what did we believe
   on date X?" is answerable (`observations_about(as_of=...)`).
5. **500-word cap.** All free-form text that gets embedded —
   observation text, entity name+description, work title+description —
   is capped at 500 words, enforced at write with rejection, never
   silent truncation (`check_word_cap`). Structured fields (IDs,
   status, timestamps, provenance) are exempt.
6. **Single writer.** SQLite with default journaling, one process at a
   time. There is no locking protocol for concurrent agents; the PoC
   assumes writes are serialized (cheap write path, batch sweep). A
   production store needs multi-writer semantics with the same schema.

## Entity-relationship overview

```mermaid
erDiagram
    ENTITIES ||--o{ EDGES : "about / duplicates / descriptive (dst or src)"
    OBSERVATIONS ||--o{ EDGES : "about, justifies, duplicates, contradicts, affects, descriptive"
    WORK_ITEMS ||--o{ EDGES : "about, depends_on, duplicates, related"
    ENTITIES ||--o{ WORK_ITEMS : "entity_id (target)"
    OBSERVATIONS ||--o{ WORK_ITEMS : "resolution_obs_id"
    ENTITIES |o--o| ENTITIES : "canonical_id (alias -> canonical)"
    OBSERVATIONS |o--o| OBSERVATIONS : "canonical_id (duplicate -> canonical)"
    WORK_ITEMS |o--o| WORK_ITEMS : "canonical_id (duplicate -> canonical)"
    JUDGE_CACHE }o--|| OBSERVATIONS : "pair verdicts (by id+text hash)"
    SWEEP_LOG }o--|| EDGES : "decision audit (by run_id)"
    SEARCH_INDEX }o--|| OBSERVATIONS : "derived FTS5 over obs/entity/work text"
```

## Tables

### `entities` — durable things with identity

One row per thing the world contains: feature flag/knob, service,
schema field, table, config, team, …

| Column | Type | Meaning |
|---|---|---|
| `id` | TEXT PK | Canonical ID. Structured lane uses the source system's ID with a kind prefix (`knob:JK-2005`); agent-discovered entities use `kind:name` (`field:orders.legacy_status_code`, `service:billing`). The ID is identity — tools fetch by it. |
| `kind` | TEXT | `knob`, `field`, `service`, … free-form; used by rules (R1 field derivation, work-type normalization) and triage. |
| `name` | TEXT | Human/agent-readable name. Part of the embedded text. |
| `description` | TEXT | One or two sentences. Part of the embedded text; 500-word cap applies to name+description. Identity text only — never a running summary (see summaries, deferred). |
| `canonical_id` | TEXT NULL | NULL = this entity is canonical. Non-NULL = alias; points at the canonical entity after a `duplicates` merge. Resolve with `canonical_entity_id()` (follows chains, cycle-safe). |
| `attrs` | TEXT (JSON) | Structured attributes. Structured sync stores the full registry row here. Triage writes `worth_mining` (bool) and `triage` (classifier verdict detail) here. |
| `embedding` | BLOB | float32 vector of `"{kind}: {name}. {description}"`, L2-normalized. Derived; rebuilt on upsert. |
| `embedding_model` | TEXT | Model that produced `embedding` (e.g. `BAAI/bge-m3`). Vectors from different models are not comparable — see Embeddings below. |
| `source` | TEXT | Who created/last upserted: `structured-sync:flag-registry`, `agent`, … The sweep never merges two `structured-sync*` entities (identity there is authoritative). |
| `created_at`, `updated_at` | TEXT | ISO-8601 UTC timestamps. `created_at` is a canonical-selection tiebreaker. |

**Writers:** `add_entity` (agent/CLI, insert-or-ignore by default;
`upsert=True` for structured sync, which refreshes text/attrs/embedding),
sweep entity pass (sets `canonical_id` on merge), triage (attrs).
**Readers:** sweep entity/observation/work passes, miner, triage,
`query_entity`, hybrid search, work identity-key computation.

**Invariants:** an alias row is never deleted and its observations/work
keep pointing at it (provenance); views resolve through
`canonical_id`. Note: `query_entity(alias)` currently shows only rows
linked to that exact ID — union-of-histories view on the canonical is
**not yet enforced** (see TEST-COVERAGE.md gap G3).

### `observations` — immutable claims

One row per claim by an agent, human, or tool at a point in time. This
is the layer where duplicates and contradictions live, and the layer
the sweep cleans up.

| Column | Type | Meaning |
|---|---|---|
| `id` | TEXT PK | Caller-supplied ID (`obs:...` by convention). Re-observing the same ID replaces the row (`INSERT OR REPLACE`) — callers must treat IDs as unique per claim. |
| `text` | TEXT | The claim. One atomic claim per observation (500-word cap). Embedded verbatim. |
| `author` | TEXT | Who asserted it (agent name, `human:maintainer`, tool). Also the `asserted_by` on its `about` edges. |
| `author_kind` | TEXT | `agent` / `human` / `tool` — intended input to trust weighting (open question; not yet used in resolution). |
| `provenance` | TEXT (JSON) | Evidence: file paths, diff links, grep output, run IDs. Exempt from the word cap; not embedded. |
| `embedding`, `embedding_model` | BLOB, TEXT | Vector of `text` + model name. Derived. |
| `canonical_id` | TEXT NULL | NULL = canonical. Non-NULL = duplicate of that observation (set by sweep with a `duplicates` edge). |
| `status` | TEXT | `active` (live claim) · `duplicate` (merged into canonical; leaves default views) · `invalidated` (lost a contradiction resolution; `valid_until` closed) · `split` (bundled parent decomposed into atomic children by the sweep, 2026-12-29) · `stale`/`superseded` (temporal/lifecycle closure). |
| `parent_id` | TEXT NULL | G4: set on atomic children split from a bundled parent observation; NULL for roots. Children inherit author/provenance/`about`/`justifies` and the parent's `created_at` (claim date). |
| `split_state` | TEXT NULL | NULL = not yet split-checked · `atomic` (checked, one claim, or splitter gave up after bounded retries) · `split` (decomposed). Checked rows cost zero splitter calls on later sweeps. |
| `split_attempts` | INTEGER | Bounded-retry counter for splitter parse/grounding failures (max 2, then `atomic` + loud sweep-log entry). |
| `created_at` | TEXT | When the claim was made (caller may backdate for imported history). Canonical-selection tiebreaker: earlier wins. |
| `valid_from` | TEXT | When the claim became believed-true. Defaults to `created_at`; backfilled by migration. |
| `valid_until` | TEXT NULL | NULL = still believed. Set on invalidation. As-of queries include the row iff `valid_from <= as_of < valid_until`. |

**Writers:** `observe()` (cheap write path: embed + store + optional
`about` edges; returns a possible-duplicate hint at similarity ≥ 0.85
but always accepts the write), sweep (status/canonical on merge),
`resolve_contradiction` (status/valid_until on the loser).
**Readers:** sweep passes, miner/triage (live = `status='active'`),
precondition evaluation, search, `query_entity`/`query_text`.

**Invariants:** text/author/provenance never change after insert
(immutability is by convention — no UPDATE path touches them, except
same-ID replace). A `duplicate` observation's justifications are *not*
automatically reattached to the canonical observation's work — work
justified by a duplicate still blocks correctly via contradiction
checks, but evidence consolidation on observation merge is
**not yet enforced**.

### `work_items` — derived, disposable intentions

One row per unit of actionable work. Derived by structured sync rules,
sweep rules, or the miner — never created directly by observing agents.

| Column | Type | Meaning |
|---|---|---|
| `id` | TEXT PK | `work:remove-JK-2005` (structured), `work:remove-<field>` (rule R1), `work:mined-<slug>` (miner). Creation is insert-or-ignore by ID. |
| `type` | TEXT | `flag-removal`, `field-removal`, `migration`, `cleanup`, `investigation`, … Normalized for identity keys (`normalize_work_type`: aliases + cleanup-of-knob/field → removal). |
| `title`, `description` | TEXT | Own-words description. Title+description capped at 500 words; embedded as `"{title}. {description}"`. |
| `status` | TEXT | Lifecycle, below. |
| `claimer` | TEXT NULL | Agent/human who claimed it. Set on claim; never cleared by code (**stale-claim expiry not implemented**). |
| `preconditions` | TEXT (JSON array) | Structured blockers, below. Evaluated by the sweep; the item is not claimable (`ready`) until all are satisfied. |
| `entity_id` | TEXT NULL | Target entity. Part of the hard identity key (type + canonical entity). NULL = soft identity (fuzzy dedup only). |
| `created_by` | TEXT | Lane: `structured-sync:flag-registry`, `sweep:rule-R1`, `miner:<name>`, `cli`. Canonical selection: structured lane beats mined/rule. |
| `resolution_obs_id` | TEXT NULL | Observation that resolved/abandoned it (completion note, permanence determination, contradiction winner). |
| `created_at`, `updated_at` | TEXT | Timestamps; `created_at` is a canonical-selection tiebreaker. |
| `embedding`, `embedding_model` | BLOB, TEXT | Vector of title+description, for hybrid search and fuzzy work dedup. Derived. |
| `canonical_id` | TEXT NULL | Non-NULL = duplicate merged into that work item (`status='duplicate'`). |

**Status lifecycle:**

```
proposed ──(no preconditions / all satisfied)──> ready ──claim──> claimed ──> done
   │  ▲                                            │                  │
   │  └── resurface (canonical abandoned)          └── abandon ───────┴──> abandoned
   └── blocked (preconditions unmet) ──sweep evaluates──> ready
duplicate (merged into canonical; leaves default views and search)
```

Open statuses are `proposed`, `ready`, `blocked`, `claimed`
(`OPEN_WORK_STATUSES`) — dedup only merges open work. `done` and
`abandoned` are terminal. There is no `in-progress` state in the PoC
(design mentions it; claim → done is the implemented path), and no
guard preventing claim of a `blocked` item or double-claim —
**not yet enforced**.

**Precondition kinds** (JSON objects in the array):

| Kind | Fields | Satisfied when |
|---|---|---|
| `not_before` | `date`, `rule`, `rollout_completed` | Sweep date ≥ date (the wait-30-days rule). |
| `observation_condition` | `condition`, `entity_id`, `satisfied_by_keywords` | An active observation about the condition/work entity contains a keyword (`migrated`, `zero readers`, …). PoC-grade keyword match; writes an `affects` edge (`effect: unblocked`). |
| `depends_on` | `work_item`, `rule` | That work item is `done`. |
| `contradiction` | `observation`, `with`, `rule` | The `contradicts` edge between the pair is closed (resolved). Added by sweep to work justified by disputed observations and to removal work on disputed entities. |

**Writers:** `propose_work` / `propose_work_deduped` (miner),
`sync_flags`, sweep derivation, `set_work_status` (claim/complete/
abandon), sweep precondition evaluation and contradiction blocking,
`merge_work_items`, `resolve_contradiction` (abandon loser-justified,
lift winner's contradiction precondition).
**Readers:** dedup (exact key + fuzzy search), sweep passes,
`query_entity` (excludes `duplicate`), search (excludes `duplicate`).

**Identity key:** `(normalized type, canonical entity_id)` — one open
item per key by construction of the exact check. Items without
`entity_id` have soft identity only.

### `edges` — typed, directed assertions

Every relationship in the graph. Judge verdicts land here, which is
what makes automated garbage collection safe: a wrong merge is a wrong
edge, deletable/closable, never destroyed data.

| Column | Type | Meaning |
|---|---|---|
| `id` | INTEGER PK | Surrogate key. |
| `src_kind`, `src_id` | TEXT | Source node: kind ∈ `entity`/`observation`/`work_item`, plus its ID. |
| `dst_kind`, `dst_id` | TEXT | Destination node, same convention. |
| `type` | TEXT | Edge type, table below. |
| `asserted_by` | TEXT | Provenance: author, `sweep:<judge>`, `sweep:rule-R1`, `sweep:preconditions`, `sweep:permanent-determination`, `structured-sync:...`, `miner:<name>`, human resolver. |
| `confidence` | REAL | Judge confidence for judged edges; 1.0 for deterministic/human assertions. |
| `evidence` | TEXT (JSON) | Similarity, sweep run ID, reason, prior status, … |
| `created_at` | TEXT | When asserted. |
| `valid_from`, `valid_until` | TEXT | Validity window. NULL `valid_until` = live. Closed on contradiction resolution and on duplicate resurface. |
| UNIQUE | | `(src_kind, src_id, dst_kind, dst_id, type)` — re-asserting the same edge is a no-op (`INSERT OR IGNORE`); `add_edge` returns whether it was new, and callers log decisions only for new edges (sweep idempotence). |

**Edge types: 6 core + free-form descriptive** (2026-12-25 reduction
from 9). Core types are the only ones code branches on; endpoint kinds
are validated at write (`CORE_EDGES` in `kg.py`), so descriptive writes
cannot spoof behavioral edges. Type names normalize to lowercase
snake_case (`part-of` → `part_of`, `Contradicts` → core `contradicts`).

| Core type | Direction | Asserted by | Meaning |
|---|---|---|---|
| `about` | observation → entity; work_item → entity | observer / work creator | Subject link. Optional at write time for observations. |
| `justifies` | observation → work_item | miner, rules, dedup evidence attach | This claim is evidence for this work. |
| `duplicates` | observation → observation; entity → entity; work_item → work_item | sweep judge | Source is a duplicate/alias of canonical destination. |
| `contradicts` | observation → observation | sweep judge | Incompatible claims about the same target. Live until resolved; on resolution the edge closes carrying `evidence.resolution` {winner, loser, resolved_by, resolved_at} — no separate `supersedes` type. |
| `depends_on` | work_item → work_item | judge (miner/sweep) | Source cannot start until destination is done. |
| `affects` | observation → work_item | resolver / permanent rule / sweep preconditions | State-change edge: this observation changed the work's state. Evidence `effect` ∈ `abandoned` / `unblocked` / `completed`, plus `reason`. |

**Descriptive types** — any other name (`owned_by`, `part_of`,
`introduced_in`, `related`, `blocks`, …): asserted via
`assert_edge()` / CLI `add-edge`, stored with provenance + validity,
returned by `list_edges()`, included in `snapshot()`/UI (muted color),
and searchable via `search(..., kinds=("edge",))`. No code path
branches on a descriptive type string — a free-form `blocks` edge does
not block anything. Promotion path: a descriptive type that proves
load-bearing is added to `CORE_EDGES` deliberately, with branching
code and tests.

**Legacy migration:** opening a pre-reduction DB converts in place —
`same_as` → `duplicates`; `resolved_by`/`unblocks` → `affects` with
`effect` (and `legacy_type`) in evidence; `supersedes` folds into the
contradicts edge's `evidence.resolution` (a closed contradicts edge is
created if none exists). Idempotent; covered by
`test_legacy_edge_type_migration`.

### `judge_cache` — verdict memoization

| Column | Meaning |
|---|---|
| `pair_hash` PK | SHA-256 of `kind\|judge_name\|a_id\|b_id\|a_text\|b_text`. Text is in the hash: editing a record (not possible for observations) would naturally miss. |
| `kind`, `a_id`, `b_id` | Pair identity (`observation`/`entity`/`work_item`). Order matters: (a,b) and (b,a) are different entries — the sweep always sorts IDs, so pairs are canonical there; miner fuzzy checks are directional by design. |
| `verdict`, `confidence` | Cached classification. |
| `judge` | Judge name — changing judge model invalidates by hash, correctly. |
| `raw`, `latency_s`, `created_at` | Raw model output, call latency, timestamp. Audit/cost data. |

Derived data: safe to drop (re-judging costs model calls). This cache
is what makes re-sweeps cheap and idempotent. Note: parse failures are
cached as `unrelated`/0.0 — a transient model failure permanently
suppresses that pair until the cache row is removed. Known sharp edge.

### `sweep_log` — decision audit

`id`, `run_id`, `ts`, `action`, `detail` (JSON). One row per sweep
decision (`duplicate_merged`, `contradiction_flagged`, `entity_duplicate_merged`,
`work_duplicate_merged`, `work_derived`, `work_blocked_contradiction`,
`work_ready`, `work_abandoned`, `work_abandon_deferred_contradiction`,
`work_depends_on`). The in-memory `decisions` list mirrors it.
Append-only; the audit trail for "why did the graph change?".

### `search_index` — derived FTS5/BM25 index

Virtual table `fts5(kind, ref_id, text, tokenize="unicode61
tokenchars '_'")`. The `_` token character keeps identifiers like
`legacy_status_code` as single exact tokens. Rebuilt from canonical
text on every BM25 query (`rebuild_search_index`) — deliberately
simple; an incremental index is a scale optimization. If FTS5 is
unavailable, `search()` falls back to pure-Python BM25 over the same
docs. Duplicate work items are excluded; duplicate/invalidated
observations are indexed but carry their `status` in results.

## Embeddings

- Stored inline as float32 BLOBs on each node row, L2-normalized, so
  cosine similarity is a dot product. Dimensions depend on model
  (BGE-M3: 1024; hash test embedder: 384).
- `embedding_model` records provenance per row. **Invariant (assumed,
  not checked): all rows in a database use one model.** Mixing models
  silently corrupts similarity. Switching models requires re-embedding
  every row — a config change plus a rebuild pass, by design.
- Shortlisting is brute-force all-pairs over stored vectors
  (top-k = 6, similarity floors: observations/work 0.35, entities
  0.55). At production scale this becomes an ANN index (HNSW/pgvector)
  over the same vectors; the schema does not change.
- One embedding space for all text kinds: observation, entity
  description, work title, and search queries are comparable, with
  genre noise the judge/BM25 absorb.

## Identity and keys, summarized

| Object | Hard identity | Soft identity |
|---|---|---|
| Entity | Canonical ID from structured source (`knob:JK-2005`) | Agent-invented `kind:name`, deduped by embedding+judge `duplicates` |
| Observation | Caller-supplied ID (uniqueness is caller's duty) | Text similarity + judge `duplicate` |
| Work item | (normalized type + canonical entity) exact key | Title/description similarity + judge |

## Migrations

`KG.__init__` runs `CREATE TABLE IF NOT EXISTS` then `_migrate()`:
additive `ALTER TABLE ADD COLUMN` for columns added after first ship
(temporal validity, work embedding/canonical), with `valid_from`
backfilled from `created_at`. No destructive migrations; old PoC
databases keep working. There is no schema-version table — additive-only
is the contract.

## Backup, export, inspection

- The database is one file: copy it (with no writer active) to back up.
  Canonical tables are the asset; `judge_cache` and `search_index` can
  be dropped from a backup without information loss.
- `kg.snapshot()` exports entities/observations/work/edges as JSON
  (embeddings excluded) for the UI (`export-ui`).
- `kg.stats()` reports row counts, work by status, edges by type.

## Worked examples (row level)

### A. Flag lifecycle: sync → contradiction → resolution

Registry row `JK-2001 checkout_v2, complete 2026-11-01`. Sync on
2026-12-24 writes:

- `entities`: `knob:JK-2001`, kind `knob`, source
  `structured-sync:flag-registry`, attrs = registry row.
- `work_items`: `work:remove-JK-2001`, type `flag-removal`, status
  `ready` (completed+30d = 2026-12-01 ≤ today), preconditions
  `[{not_before: 2026-12-01}]`, entity `knob:JK-2001`.
- `edges`: work_item → entity `about`.

Explorers then write `obs:keep` ("permanent kill switch, do not
remove", about knob:JK-2001) and `obs:remove` ("no operational
purpose, should be removed", about knob:JK-2001). Sweep judges the
pair `contradicts` → edge obs:keep → obs:remove, valid_from sweep
date; `_block_contradicted_work` adds a `contradiction` precondition to
`work:remove-JK-2001` and forces status `blocked`;
`_abandon_superseded` defers (live contradiction) and logs
`work_abandon_deferred_contradiction`.

Human resolves for permanence: `obs:remove.status='invalidated'`,
`valid_until` set; contradicts edge `valid_until` set with
`evidence.resolution` recording winner/loser/resolver;
edge obs:keep → obs:remove. Next sweep: permanent rule fires —
`work:remove-JK-2001.status='abandoned'`,
`resolution_obs_id=obs:keep`, `affects` edge (`effect: abandoned`) obs:keep → work.
As-of query for a date during the dispute still returns both claims.

### B. Deprecated field: observation → derived work → unblock

Explorer writes `obs:a` ("orders.legacy_status_code deprecated,
removable once reporting moves off it", about
`field:orders.legacy_status_code` and `service:reporting`). Sweep
rule R1 derives `work:remove-orders.legacy_status_code`
(type `field-removal`, created_by `sweep:rule-R1`, status `blocked`,
precondition `observation_condition` on service:reporting with
keywords), plus `justifies` edge obs:a → work and `about` edge
work → field entity.

Later `obs:c` ("reporting migrated off legacy_status_code, zero
readers", about service:reporting). Next sweep precondition evaluation
matches keywords + entity link → `affects` edge (`effect: unblocked`) obs:c → work, status
`ready`. Agent claims (`status='claimed'`, claimer set), does the
migration, writes resolution observation, completes
(`status='done'`, `resolution_obs_id` set).

### C. Miner re-proposal: exact merge

Structured sync already cut `work:remove-JK-2005`. Miner proposes
"Remove email-digest-weekly flag JK-2005", type `cleanup`, entity
`knob:JK-2005`, justified by `obs:x`. `propose_work_deduped`
normalizes type `cleanup` + knob + "Remove…" → `flag-removal`; exact
key `(flag-removal, knob:JK-2005)` collides with the open structured
item → proposal row is **not created**; `justifies` edge obs:x →
`work:remove-JK-2005` attaches the evidence; any blocking
preconditions carry over. Result record: `action='merged_exact'`.
