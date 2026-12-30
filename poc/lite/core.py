#!/usr/bin/env python3
"""Ceres Lite: flattened executable specification.

the maintainer agreed 2026-12-29 that the general edge vocabulary was overkill.
Lite keeps the load-bearing invariants discovered by full Ceres and
drops the graph as a storage model:

  entities + atomic observations + work + append-only events

Relationships are foreign keys, ID arrays, canonical pointers, and
status fields.  There is no edges table and no descriptive-edge
vocabulary.  A read-only ``edges`` VIEW is provided only as a
compatibility projection for the existing simulation harnesses and
reports; it is derived from fields and is never source of truth.

Work items are candidate work for a generic external workflow
system (2026-12-29): it dispatches agents, collects
evidence/rationale, a certifier double-checks, and it handles
rejection and rollouts.  Ceres Lite is the stigmergic core only --
observation traces, clustering/reinforcement/decay/thresholds,
candidate dispatch, and minimal dispatch/outcome state to avoid
duplicate dispatch.  Evidence adjudication, certification, and
deployment safety belong to the workflow system, not Ceres; competing signals
are dispatched with their disputes attached for the workflow system to
figure out.

One periodic consolidator replaces splitter/triage/miner/sweep roles.
Deterministic identity/state transitions run first; a judge is used
only for ambiguous linking, entity-alias, duplicate, contradiction,
and same-entity work-duplicate cases.  Bundled observations are a
contract violation at write time in the intended API; the consolidator
keeps a bounded splitter fallback so historical/simulation inputs can
be evaluated honestly rather than silently accepted as atomic.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

try:
    import kg as kgmod
    from kg import ModelUnavailable
except ImportError:  # pragma: no cover
    from . import kg as kgmod
    from .kg import ModelUnavailable

PROMPT_VERSION = "lite-v2-arbitrary-first"
_FullKG = kgmod.KG  # captured before harness implementation swaps

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities(
  id TEXT PRIMARY KEY, kind TEXT, name TEXT, description TEXT,
  canonical_id TEXT, aliases_json TEXT DEFAULT '[]',
  structured_id TEXT, lifecycle_state TEXT DEFAULT 'present',
  generation INTEGER DEFAULT 1, removed_at TEXT, reintroduced_at TEXT,
  attrs TEXT, embedding BLOB, embedding_model TEXT,
  source TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS observations(
  id TEXT PRIMARY KEY, text TEXT, author TEXT, author_kind TEXT,
  provenance TEXT, entity_id TEXT, secondary_entity_ids_json TEXT DEFAULT '[]',
  embedding BLOB, embedding_model TEXT,
  canonical_id TEXT, status TEXT DEFAULT 'active', created_at TEXT,
  valid_from TEXT, valid_until TEXT,
  parent_id TEXT, split_state TEXT, split_attempts INTEGER DEFAULT 0,
  disputed_with_json TEXT DEFAULT '[]', cluster_id TEXT,
  repository TEXT, file_path TEXT, directory_path TEXT,
  line_range TEXT, symbol TEXT, revision TEXT, task_context TEXT,
  location_kind TEXT, linked_id TEXT,
  external_namespace TEXT, external_link_id TEXT,
  UNIQUE(external_namespace, external_link_id));
CREATE TABLE IF NOT EXISTS work_items(
  id TEXT PRIMARY KEY, type TEXT, title TEXT, description TEXT DEFAULT '',
  status TEXT, claimer TEXT, preconditions TEXT, entity_id TEXT,
  created_by TEXT, resolution_obs_id TEXT, created_at TEXT, updated_at TEXT,
  embedding BLOB, embedding_model TEXT, canonical_id TEXT,
  generation INTEGER DEFAULT 1, identity_key TEXT,
  justified_by_json TEXT DEFAULT '[]', depends_on_json TEXT DEFAULT '[]',
  blocked_by_json TEXT DEFAULT '[]',
  claimed_at TEXT, claim_expires_at TEXT,
  dispatch_state TEXT DEFAULT 'candidate', dispatched_to TEXT,
  dispatched_at TEXT, external_outcome TEXT, outcome_evidence_json TEXT,
  rejection_reason TEXT, rejected_at TEXT,
  recall_requested_at TEXT, recall_reason TEXT,
  workflow_id TEXT, dispatch_epoch INTEGER DEFAULT 0,
  idempotency_key TEXT, cooldown_until TEXT,
  reinforcement_at_dispatch INTEGER, cluster_id TEXT,
  dispatch_rationale TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT,
  object_type TEXT, object_id TEXT, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS clusters(
  id TEXT PRIMARY KEY, representative_text TEXT, embedding BLOB,
  embedding_model TEXT, entity_id TEXT, work_id TEXT,
  reinforcement INTEGER DEFAULT 1, distinct_authors INTEGER DEFAULT 1,
  status TEXT DEFAULT 'open', workflow_id TEXT,
  dispatch_epoch INTEGER DEFAULT 0, idempotency_key TEXT,
  cooldown_until TEXT, expires_at TEXT, next_review_at TEXT,
  drop_count INTEGER DEFAULT 0, guid TEXT,
  workflow_state TEXT, disposition TEXT,
  dispatch_reserved_epoch INTEGER, dispatch_reserved_key TEXT,
  dispatch_reserved_at TEXT, dispatch_decision TEXT,
  dispatch_decision_reason TEXT, dispatch_decided_at TEXT,
  decision_state TEXT DEFAULT 'awaiting',
  decision_evidence_hash TEXT, decision_pending_since TEXT,
  outcome_at TEXT,
  outcome_reason TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS judge_cache(
  pair_hash TEXT PRIMARY KEY, kind TEXT, a_id TEXT, b_id TEXT,
  verdict TEXT, confidence REAL, judge TEXT, raw TEXT,
  latency_s REAL, created_at TEXT,
  attempts INTEGER DEFAULT 1, last_attempt TEXT);
CREATE TABLE IF NOT EXISTS consolidation_operations(
  op_id TEXT PRIMARY KEY, batch_id TEXT, op_index INTEGER,
  kind TEXT, payload_json TEXT, status TEXT, result_json TEXT,
  created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS consolidation_state(
  entity_id TEXT PRIMARY KEY, obs_hash TEXT, generation INTEGER,
  last_run TEXT);
CREATE VIEW IF NOT EXISTS edges AS
  SELECT 'about:'||o.id||':'||o.entity_id AS id,
         'observation' AS src_kind, o.id AS src_id,
         'entity' AS dst_kind, o.entity_id AS dst_id,
         'about' AS type, o.author AS asserted_by, 1.0 AS confidence,
         '{}' AS evidence, o.created_at AS created_at,
         o.valid_from AS valid_from, NULL AS valid_until
    FROM observations o WHERE o.entity_id IS NOT NULL
  UNION ALL
  SELECT 'about:'||o.id||':'||j.value, 'observation', o.id,
         'entity', j.value, 'about', o.author, 1.0, '{}',
         o.created_at, o.valid_from, NULL
    FROM observations o, json_each(o.secondary_entity_ids_json) j
  UNION ALL
  SELECT 'about:'||w.id||':'||w.entity_id, 'work_item', w.id,
         'entity', w.entity_id, 'about', w.created_by, 1.0, '{}',
         w.created_at, w.created_at, NULL
    FROM work_items w WHERE w.entity_id IS NOT NULL
  UNION ALL
  SELECT 'justifies:'||j.value||':'||w.id, 'observation', j.value,
         'work_item', w.id, 'justifies', w.created_by, 1.0, '{}',
         w.created_at, w.created_at, NULL
    FROM work_items w, json_each(w.justified_by_json) j
  UNION ALL
  SELECT 'depends:'||w.id||':'||j.value, 'work_item', w.id,
         'work_item', j.value, 'depends_on', w.created_by, 1.0, '{}',
         w.created_at, w.created_at, NULL
    FROM work_items w, json_each(w.depends_on_json) j
  UNION ALL
  SELECT 'dup-obs:'||o.id, 'observation', o.id,
         'observation', o.canonical_id, 'duplicates', 'consolidator',
         1.0, '{}', o.created_at, o.created_at, NULL
    FROM observations o WHERE o.canonical_id IS NOT NULL
  UNION ALL
  SELECT 'dup-ent:'||e.id, 'entity', e.id,
         'entity', e.canonical_id, 'duplicates', 'consolidator',
         1.0, '{}', e.created_at, e.created_at, NULL
    FROM entities e WHERE e.canonical_id IS NOT NULL
  UNION ALL
  SELECT 'dup-work:'||w.id, 'work_item', w.id,
         'work_item', w.canonical_id, 'duplicates', 'consolidator',
         1.0, '{}', w.created_at, w.created_at, NULL
    FROM work_items w WHERE w.canonical_id IS NOT NULL
  UNION ALL
  SELECT 'contra:'||o.id||':'||json_extract(j.value,'$.id'),
         'observation', o.id, 'observation',
         json_extract(j.value,'$.id'), 'contradicts', 'consolidator',
         COALESCE(json_extract(j.value,'$.confidence'),1.0),
         j.value, o.created_at, o.created_at,
         json_extract(j.value,'$.resolved_at')
    FROM observations o, json_each(o.disputed_with_json) j
   WHERE o.id < json_extract(j.value,'$.id');
"""


def _json_loads(raw, default):
    try:
        v = json.loads(raw or "")
        return v if isinstance(v, type(default)) else default
    except (ValueError, TypeError):
        return default


def _source_date(obs):
    prov = _json_loads(obs["provenance"], {})
    return (prov.get("source_date") or (obs["created_at"] or "")[:10])


def _norm_text(text):
    return kgmod._normalized_claim_text(text)


def _is_normative(text):
    t = text.lower()
    return bool(re.search(
        r"\b(keep|kept|retain|do not remove|don't remove|not be removed|"
        r"must not remove|permanent|indefinitely)\b", t))


def _non_negated_deprecated(text):
    t = text.lower()
    return any(not re.search(r"\b(not|never|isn't|isnt|aren't|no)\b[^.]{0,30}$",
                             t[max(0, m.start() - 40):m.start()])
               for m in re.finditer(r"deprecat", t))


class LiteKG:
    OPEN_WORK_STATUSES = ("proposed", "ready", "blocked", "claimed")
    # Simple TTL/cooldown decay, POC defaults -- not tuned values.
    # A final implementer can go fancy; no continuous strength math
    # unless simulation proves it needed (2026-12-29).
    DECAY_PARAMS = {
        "cluster_ttl_days": 90,        # expire if not reinforced
        "dropped_cooldown_days": 30,   # fixed, no backoff in POC
        "completed_retention_days": 90,
        "recurrence_new_observations": 2,  # strong recurrence
    }

    def __init__(self, db_path, embedder, now=None, decay_params=None):
        self.decay = {**self.DECAY_PARAMS, **(decay_params or {})}
        self.db = sqlite3.connect(db_path, timeout=30.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        for _col in ("repository","file_path","directory_path","line_range",
                     "symbol","revision","task_context","location_kind"):
            try:
                self.db.execute(f"ALTER TABLE observations ADD COLUMN {_col} TEXT")
            except Exception:
                pass
        ocols = {r[1] for r in self.db.execute(
            "PRAGMA table_info(observations)")}
        if "cluster_id" not in ocols:
            self.db.execute(
                "ALTER TABLE observations ADD COLUMN cluster_id TEXT")
        if "linked_id" not in ocols:
            self.db.execute(
                "ALTER TABLE observations ADD COLUMN linked_id TEXT")
        # Optional unique linked identifier (2026-12-29):
        # structured workflows (e.g. knob removal) generate linked
        # observations and manage them by linked_id.  Unique-enforced;
        # NULLs (arbitrary observations) never collide.  Simple layer
        # on top, not load-bearing for arbitrary observations.
        for _col in ("external_namespace", "external_link_id"):
            if _col not in ocols:
                self.db.execute(
                    f"ALTER TABLE observations ADD COLUMN {_col} TEXT")
        # Composite unique (external_namespace, external_link_id),
        # both optional (NULLs never collide).  Backfill from the
        # earlier single linked_id form 'namespace:key'.
        self.db.execute(
            "UPDATE observations SET "
            "external_namespace=substr(linked_id,1,instr(linked_id,':')-1),"
            "external_link_id=substr(linked_id,instr(linked_id,':')+1) "
            "WHERE linked_id IS NOT NULL AND external_namespace IS NULL "
            "AND instr(linked_id,':')>0")
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "idx_observations_external_link ON observations"
            "(external_namespace, external_link_id)")
        ccols = {r[1] for r in self.db.execute(
            "PRAGMA table_info(clusters)")}
        for col in ("next_review_at", "outcome_reason"):
            if col not in ccols:
                self.db.execute(
                    f"ALTER TABLE clusters ADD COLUMN {col} TEXT")
        for col in ("guid", "workflow_state", "disposition",
                    "dispatch_reserved_key", "dispatch_reserved_at",
                    "dispatch_decision", "dispatch_decision_reason",
                    "dispatch_decided_at", "outcome_at"):
            if col not in ccols:
                self.db.execute(
                    f"ALTER TABLE clusters ADD COLUMN {col} TEXT")
        if "dispatch_reserved_epoch" not in ccols:
            self.db.execute(
                "ALTER TABLE clusters ADD COLUMN "
                "dispatch_reserved_epoch INTEGER")
        for col in ("decision_state", "decision_evidence_hash",
                    "decision_pending_since"):
            if col not in ccols:
                self.db.execute(
                    f"ALTER TABLE clusters ADD COLUMN {col} TEXT")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS consolidation_operations("
            "op_id TEXT PRIMARY KEY, batch_id TEXT, op_index INTEGER,"
            "kind TEXT, payload_json TEXT, status TEXT, result_json TEXT,"
            "created_at TEXT, updated_at TEXT)")
        # Backfill durable pending-decision state for pre-existing rows:
        # decided/open/reserved clusters are not awaiting judgment.
        self.db.execute(
            "UPDATE clusters SET decision_state=CASE "
            "WHEN dispatch_reserved_key IS NOT NULL THEN 'reserved' "
            "WHEN workflow_state IN ('open','not_yet') THEN 'dispatched' "
            "WHEN dispatch_decision IS NOT NULL THEN 'decided' "
            "WHEN status IN ('completed','dropped','expired') "
            "THEN 'decided' ELSE 'awaiting' END "
            "WHERE decision_state IS NULL")
        if "drop_count" not in ccols:
            self.db.execute(
                "ALTER TABLE clusters ADD COLUMN drop_count "
                "INTEGER DEFAULT 0")
        for col in ():
            if col not in ccols:
                self.db.execute(
                    f"ALTER TABLE clusters ADD COLUMN {col} TEXT")
        wcols0 = {r[1] for r in self.db.execute(
            "PRAGMA table_info(work_items)")}
        if "cluster_id" not in wcols0:
            self.db.execute(
                "ALTER TABLE work_items ADD COLUMN cluster_id TEXT")
        if "dispatch_rationale" not in wcols0:
            self.db.execute(
                "ALTER TABLE work_items ADD COLUMN dispatch_rationale TEXT")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(work_items)")}
        for col, typ in (
                ("dispatch_state", "TEXT DEFAULT 'candidate'"),
                ("dispatched_to", "TEXT"), ("dispatched_at", "TEXT"),
                ("external_outcome", "TEXT"),
                ("outcome_evidence_json", "TEXT"),
                ("rejection_reason", "TEXT"), ("rejected_at", "TEXT"),
                ("recall_requested_at", "TEXT"), ("recall_reason", "TEXT"),
                ("workflow_id", "TEXT"),
                ("dispatch_epoch", "INTEGER DEFAULT 0"),
                ("idempotency_key", "TEXT"), ("cooldown_until", "TEXT"),
                ("reinforcement_at_dispatch", "INTEGER")):
            if col not in cols:
                self.db.execute(
                    f"ALTER TABLE work_items ADD COLUMN {col} {typ}")
        self.db.commit()
        self.embedder = embedder
        self._clock = now
        models = {r[0] for r in self.db.execute(
            "SELECT DISTINCT embedding_model FROM observations "
            "WHERE embedding_model IS NOT NULL")}
        models |= {r[0] for r in self.db.execute(
            "SELECT DISTINCT embedding_model FROM entities "
            "WHERE embedding_model IS NOT NULL")}
        foreign = models - {embedder.name}
        if foreign:
            raise ValueError(
                f"DB contains embeddings from {sorted(foreign)}, "
                f"configured embedder is {embedder.name!r}; refusing "
                "to mix embedding models")

    def set_clock(self, ts):
        self._clock = ts

    def now(self):
        c = self._clock
        if c is None:
            return datetime.now(timezone.utc).isoformat(timespec="seconds")
        return c() if callable(c) else c

    def _event(self, actor, object_type, object_id, action, detail=None):
        self.db.execute(
            "INSERT INTO events(ts,actor,object_type,object_id,action,detail) "
            "VALUES(?,?,?,?,?,?)",
            (self.now(), actor, object_type, object_id, action,
             json.dumps(detail or {})))

    def _embed(self, text):
        return kgmod.vec_to_blob(self.embedder.encode([text])[0])

    # -- entities ------------------------------------------------------
    def add_entity(self, id, kind, name, description="", attrs=None,
                   source="agent", upsert=False):
        kgmod.check_word_cap(f"{name} {description}", f"entity {id}")
        row = self.db.execute("SELECT * FROM entities WHERE id=?",
                              (id,)).fetchone()
        emb = self._embed(f"{kind}: {name}. {description}".strip())
        structured = (attrs or {}).get("structured_id") or (
            id if source.startswith("structured-sync") else None)
        if row and not upsert:
            return id
        if row:
            merged = _json_loads(row["attrs"], {})
            merged.update(attrs or {})
            self.db.execute(
                "UPDATE entities SET kind=?,name=?,description=?,attrs=?,"
                "structured_id=COALESCE(?,structured_id),embedding=?,"
                "embedding_model=?,source=?,updated_at=? WHERE id=?",
                (kind, name, description, json.dumps(merged), structured,
                 emb, self.embedder.name, source, self.now(), id))
        else:
            self.db.execute(
                "INSERT OR IGNORE INTO entities(id,kind,name,description,"
                "canonical_id,aliases_json,structured_id,lifecycle_state,"
                "generation,attrs,embedding,embedding_model,source,"
                "created_at,updated_at) VALUES(?,?,?,?,NULL,'[]',?,"
                "'present',1,?,?,?,?,?,?)",
                (id, kind, name, description, structured,
                 json.dumps(attrs or {}), emb, self.embedder.name, source,
                 self.now(), self.now()))
            self._event(source, "entity", id, "created",
                        {"kind": kind, "name": name})
        self.db.commit()
        return id

    def canonical_entity_id(self, entity_id):
        seen, cur = set(), entity_id
        while cur and cur not in seen:
            seen.add(cur)
            row = self.db.execute(
                "SELECT canonical_id FROM entities WHERE id=?",
                (cur,)).fetchone()
            if not row or not row["canonical_id"]:
                return cur
            cur = row["canonical_id"]
        return cur

    def entity_attrs(self, entity_id):
        r = self.db.execute("SELECT attrs FROM entities WHERE id=?",
                            (entity_id,)).fetchone()
        return _json_loads(r["attrs"], {}) if r else {}

    def entity_state(self, entity_id):
        entity_id = self.canonical_entity_id(entity_id)
        r = self.db.execute("SELECT * FROM entities WHERE id=?",
                            (entity_id,)).fetchone()
        if not r:
            return {"state": "present", "generation": 1,
                    "removed_at": None, "reintroduced_at": None}
        return {"state": r["lifecycle_state"] or "present",
                "generation": int(r["generation"] or 1),
                "removed_at": r["removed_at"],
                "reintroduced_at": r["reintroduced_at"]}

    def mark_entity_removed(self, entity_id, at=None,
                            resolution_obs_id=None):
        at = at or self.now()
        entity_id = self.canonical_entity_id(entity_id)
        st = self.entity_state(entity_id)
        closed = []
        for o in self.observations_about(entity_id):
            if o["id"] == resolution_obs_id or o["status"] != "active":
                continue
            self.db.execute(
                "UPDATE observations SET status='superseded',valid_until=? "
                "WHERE id=?", (at, o["id"]))
            closed.append(o["id"])
        self.db.execute(
            "UPDATE entities SET lifecycle_state='removed',removed_at=?,"
            "updated_at=? WHERE id=?", (at, self.now(), entity_id))
        self._event("system", "entity", entity_id, "removed",
                    {"generation": st["generation"], "at": at,
                     "claims_closed": closed,
                     "resolution_obs_id": resolution_obs_id})
        self.db.commit()
        return {"entity": entity_id, "generation": st["generation"],
                "removed_at": at, "claims_closed": closed}

    def mark_entity_reintroduced(self, entity_id, at=None,
                                 evidence_obs_id=None):
        at = at or self.now()
        entity_id = self.canonical_entity_id(entity_id)
        st = self.entity_state(entity_id)
        gen = st["generation"] + 1 if st["state"] == "removed" \
            else st["generation"]
        self.db.execute(
            "UPDATE entities SET lifecycle_state='present',generation=?,"
            "reintroduced_at=?,removed_at=NULL,updated_at=? WHERE id=?",
            (gen, at, self.now(), entity_id))
        self._event("system", "entity", entity_id, "reintroduced",
                    {"generation": gen, "at": at,
                     "evidence_obs_id": evidence_obs_id})
        self.db.commit()
        return {"entity": entity_id, "generation": gen,
                "reintroduced_at": at, "evidence": evidence_obs_id}

    # -- observations ----------------------------------------------------
    def observe(self, id, text, author, author_kind="agent",
                # LOCK IN (2026-12-29): observation-writing
                # agents write purely from codebase/system-of-record
                # reality.  They must NOT read the observation/cluster
                # database or base observations on other agents'
                # observations -- that creates a self-fulfilling
                # feedback loop and destroys independent
                # reinforcement.  No pre-write search in the core;
                # deduplication belongs to the consolidator.  Only
                # the consolidator, workflow investigator agents, and
                # humans/observability tooling may read Ceres data.

                provenance=None, about=(), created_at=None, location=None,
                linked_id=None, external_namespace=None,
                external_link_id=None):
        kgmod.check_word_cap(text, f"observation {id}")
        # Composite external link: both optional, both-or-neither.
        # linked_id='namespace:key' accepted as shorthand.
        if linked_id and not external_namespace:
            if ":" in linked_id:
                external_namespace, external_link_id = \
                    linked_id.split(":", 1)
            else:
                raise ValueError(
                    "linked_id must be 'namespace:key'; use "
                    "external_namespace + external_link_id")
        if bool(external_namespace) != bool(external_link_id):
            raise ValueError(
                "external_namespace and external_link_id are "
                "both-or-neither")
        if external_namespace:
            linked_id = f"{external_namespace}:{external_link_id}"
            prior = self.observation_by_external_link(
                external_namespace, external_link_id)
            if prior:
                # Idempotent insert: structured workflow re-runs
                # return the existing observation, never a second.
                return {"id": prior["id"], "linked_id": linked_id,
                        "external_namespace": external_namespace,
                        "external_link_id": external_link_id,
                        "cluster_id": prior.get("cluster_id"),
                        "hint": None, "idempotent_replay": True,
                        "already_inserted": True}
        existing = self.db.execute(
            "SELECT text,author FROM observations WHERE id=?",
            (id,)).fetchone()
        if existing:
            if existing["text"] == text and existing["author"] == author:
                return {"id": id, "hint": None, "idempotent_replay": True}
            raise ValueError(
                f"observation id {id} already exists with different "
                "text/author; observations are immutable")
        emb_vec = self.embedder.encode([text])[0]
        hint = None  # writers never see other observations (independence)
        about = tuple(about or ())
        _loc = dict(location or {})  # optional, cheap, auto-captured; text is the only required field
        # Accepted shape: {repository, revision, path, kind:
        # file|directory|module|service, line_range?, symbol?}.
        # file_path/directory_path also accepted for convenience.
        if _loc.get("path") and not _loc.get("file_path") and \
                not _loc.get("directory_path"):
            if _loc.get("kind") == "file":
                _loc["file_path"] = _loc["path"]
            else:
                _loc["directory_path"] = _loc["path"]
        if not _loc.get("kind"):
            _loc["kind"] = "file" if _loc.get("file_path") else (
                "directory" if _loc.get("directory_path") else None)
        ts = created_at or self.now()
        self.db.execute(
            "INSERT INTO observations(id,text,author,author_kind,provenance,"
            "entity_id,secondary_entity_ids_json,embedding,embedding_model,"
            "canonical_id,status,created_at,valid_from,disputed_with_json,"
            "repository,file_path,directory_path,line_range,symbol,revision,"
            "task_context,location_kind,linked_id,external_namespace,"
            "external_link_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,NULL,'active',?,?,'[]',?,?,?,?,?,?,?,?,?,?,?)",
            (id, text, author, author_kind, json.dumps(provenance or {}),
             about[0] if about else None, json.dumps(list(about[1:])),
             kgmod.vec_to_blob(emb_vec), self.embedder.name, ts, ts,
             _loc.get("repository"), _loc.get("file_path"),
             _loc.get("directory_path") or (
                 _loc["file_path"].rsplit("/", 1)[0]
                 if _loc.get("file_path") and "/" in _loc["file_path"]
                 else None),
             _loc.get("line_range"), _loc.get("symbol"),
             _loc.get("revision"), _loc.get("task_context"),
             _loc.get("kind"), linked_id, external_namespace,
             external_link_id))
        self._event(author, "observation", id, "created",
                    {"entity_id": about[0] if about else None,
                     "secondary_entity_ids": list(about[1:]),
                     "linked_id": linked_id,
                     "external_namespace": external_namespace,
                     "external_link_id": external_link_id})
        # Write-path exact dedup: provenance is recorded, but an exact
        # normalized claim about the same entity never becomes a second
        # active claim.  Paraphrases remain for consolidation.
        exact = None
        if linked_id:
            canon = set()  # linked obs is its own cluster of one
        else:
            canon = {self.canonical_entity_id(x) for x in about}
        for r in self.db.execute(
                "SELECT * FROM observations WHERE id!=? AND status IN "
                "('active','split') ORDER BY created_at,id", (id,)):
            linked = {self.canonical_entity_id(x) for x in
                      [r["entity_id"]] + _json_loads(
                          r["secondary_entity_ids_json"], []) if x}
            if canon and linked and not (canon & linked):
                continue
            if not linked_id and \
                    _norm_text(r["text"]) == _norm_text(text) and \
                    _is_normative(r["text"]) == _is_normative(text):
                exact = r["id"]
                break
        if exact:
            self.db.execute(
                "UPDATE observations SET status='duplicate',canonical_id=?,"
                "split_state='atomic',valid_until=? WHERE id=?",
                (exact, ts, id))
            self._event(author, "observation", id, "exact_duplicate",
                        {"canonical_id": exact})
            hint = None  # independence: writer learns nothing about others
        self.db.commit()
        if linked_id:
            # Cluster of one by definition, until independent
            # unlinked observations reinforce the same issue and
            # the consolidator joins them to this cluster.
            self.ensure_clusters(only_observation_ids=[id])
            row = self.get_observation(id)
            return {"id": id, "linked_id": linked_id,
                    "external_namespace": external_namespace,
                    "external_link_id": external_link_id,
                    "cluster_id": row.get("cluster_id"),
                    "hint": None, "already_inserted": False}
        return {"id": id, "hint": None}  # no feedback to writer, by design

    def observation_family(self, oid):
        return [oid] + [r[0] for r in self.db.execute(
            "SELECT id FROM observations WHERE parent_id=? ORDER BY id",
            (oid,))]

    def observations_about(self, entity_id, as_of=None):
        canon = self.canonical_entity_id(entity_id)
        ids = {canon} | {r[0] for r in self.db.execute(
            "SELECT id FROM entities WHERE canonical_id=?", (canon,))}
        out = []
        for r in self.db.execute(
                "SELECT * FROM observations ORDER BY created_at,id"):
            linked = {r["entity_id"]} | set(_json_loads(
                r["secondary_entity_ids_json"], []))
            if not (linked & ids):
                continue
            d = dict(r)
            if as_of:
                vf = (d["valid_from"] or d["created_at"] or "")[:len(as_of)]
                vu = (d["valid_until"] or "")[:len(as_of)]
                if vf > as_of or (vu and vu <= as_of):
                    continue
                d["live_as_of"] = True
            out.append(d)
        return out

    def query_entity(self, entity_id, as_of=None):
        ent = self.db.execute("SELECT * FROM entities WHERE id=?",
                              (entity_id,)).fetchone()
        if not ent:
            return {"error": f"no entity {entity_id}"}
        canon = self.canonical_entity_id(entity_id)
        ids = [canon] + [r[0] for r in self.db.execute(
            "SELECT id FROM entities WHERE canonical_id=?", (canon,))]
        ph = ",".join("?" * len(ids))
        work = [dict(r) for r in self.db.execute(
            "SELECT id,type,title,status,claimer,canonical_id "
            f"FROM work_items WHERE entity_id IN ({ph}) "
            "AND status!='duplicate'", ids)]
        contradictions = []
        for o in self.observations_about(entity_id):
            for d in _json_loads(o["disputed_with_json"], []):
                if o["id"] < d.get("id", ""):
                    contradictions.append(
                        {"src_id": o["id"], "dst_id": d["id"],
                         "valid_from": o["created_at"],
                         "valid_until": d.get("resolved_at"),
                         "blocks_work": d.get("blocks_work", True)})
        return {"entity": {k: ent[k] for k in
                           ("id", "kind", "name", "description",
                            "canonical_id", "source")},
                "as_of": as_of,
                "observations": self.observations_about(entity_id,
                                                        as_of=as_of),
                "contradictions": contradictions,
                "work_items": work}

    def resolve_contradiction(self, winner_id, loser_id,
                              resolved_by="human", at=None):
        at = at or self.now()
        fam_w, fam_l = (self.observation_family(winner_id),
                        self.observation_family(loser_id))
        loser_nodes, winner_nodes = [], []
        for lid in fam_l:
            r = self.db.execute(
                "SELECT * FROM observations WHERE id=?", (lid,)).fetchone()
            if not r:
                continue
            disputes = _json_loads(r["disputed_with_json"], [])
            hits = [d for d in disputes
                    if d.get("id") in fam_w and not d.get("resolved_at")]
            if hits:
                loser_nodes.append(lid)
                winner_nodes += [d["id"] for d in hits]
        if loser_nodes:
            normative = ("keep", "kept", "do not remove", "not be removed",
                         "must not", "indefinitely")
            for lid in fam_l:
                if lid in loser_nodes:
                    continue
                r = self.db.execute(
                    "SELECT text,status FROM observations WHERE id=?",
                    (lid,)).fetchone()
                if r and r["status"] == "active" and any(
                        m in r["text"].lower() for m in normative):
                    loser_nodes.append(lid)
        else:
            loser = self.db.execute(
                "SELECT status FROM observations WHERE id=?",
                (loser_id,)).fetchone()
            winner = self.db.execute(
                "SELECT status FROM observations WHERE id=?",
                (winner_id,)).fetchone()
            normative_nodes = []
            for lid in fam_l:
                r = self.db.execute(
                    "SELECT text,status FROM observations WHERE id=?",
                    (lid,)).fetchone()
                if r and r["status"] == "active" and _is_normative(r["text"]):
                    normative_nodes.append(lid)
            if not loser or not winner or (
                    loser[0] != "active" and not normative_nodes):
                raise ValueError(
                    f"no live contradiction between {winner_id} and {loser_id}")
            loser_nodes = normative_nodes or [loser_id]
            winner_nodes = [winner_id]
        for node in sorted(set(loser_nodes)):
            self.db.execute(
                "UPDATE observations SET status='invalidated',valid_until=? "
                "WHERE id=?", (at, node))
            # Close dispute records on both sides.
            for oid in [node] + [d["id"] for d in _json_loads(
                    self.db.execute(
                        "SELECT disputed_with_json FROM observations "
                        "WHERE id=?", (node,)).fetchone()[0], [])]:
                r = self.db.execute(
                    "SELECT disputed_with_json FROM observations WHERE id=?",
                    (oid,)).fetchone()
                if not r:
                    continue
                disputes = _json_loads(r[0], [])
                for d in disputes:
                    if oid == node or d.get("id") == node:
                        d["resolved_at"] = at
                        d["resolution"] = {
                            "winner": winner_id, "loser": loser_id,
                            "resolved_by": resolved_by, "resolved_at": at}
                self.db.execute(
                    "UPDATE observations SET disputed_with_json=? WHERE id=?",
                    (json.dumps(disputes), oid))
        self._event(resolved_by, "observation", loser_id,
                    "contradiction_resolved",
                    {"winner": winner_id, "loser_nodes": loser_nodes,
                     "winner_nodes": sorted(set(winner_nodes)), "at": at})
        self.db.commit()
        return {"winner": winner_id, "loser": loser_id,
                "invalidated": sorted(set(loser_nodes)),
                "resolved_by": resolved_by, "resolved_at": at}

    # -- work --------------------------------------------------------------
    @staticmethod
    def normalize_work_type(type_, entity_kind=None, title=""):
        return _FullKG.normalize_work_type(type_, entity_kind, title)

    def _entity_kind(self, entity_id):
        if not entity_id:
            return None
        r = self.db.execute("SELECT kind FROM entities WHERE id=?",
                            (entity_id,)).fetchone()
        return r["kind"] if r else None

    def work_identity_key(self, type_, entity_id, title="", generation=None):
        if not entity_id:
            return None
        canon = self.canonical_entity_id(entity_id)
        if generation is None:
            generation = self.entity_state(canon)["generation"]
        norm = self.normalize_work_type(type_, self._entity_kind(canon), title)
        return f"{norm}|{canon}|g{int(generation or 1)}"

    def find_exact_work_duplicate(self, type_, entity_id, title="",
                                  exclude_id=None):
        key = self.work_identity_key(type_, entity_id, title)
        if key is None:
            return None
        ph = ",".join("?" * len(self.OPEN_WORK_STATUSES))
        r = self.db.execute(
            f"SELECT * FROM work_items WHERE identity_key=? "
            f"AND status IN ({ph}) AND id!=? ORDER BY created_at,id",
            (key, *self.OPEN_WORK_STATUSES, exclude_id or "")).fetchone()
        return dict(r) if r else None

    def _attach_justifications(self, work_id, obs_ids):
        r = self.db.execute(
            "SELECT justified_by_json FROM work_items WHERE id=?",
            (work_id,)).fetchone()
        if not r:
            return
        cur = _json_loads(r[0], [])
        for oid in obs_ids or ():
            if oid not in cur:
                cur.append(oid)
        self.db.execute(
            "UPDATE work_items SET justified_by_json=?,updated_at=? WHERE id=?",
            (json.dumps(cur), self.now(), work_id))
        self.db.commit()

    def propose_work(self, id, type_, title, entity_id=None,
                     created_by="consolidator", preconditions=None,
                     status="proposed", justified_by=(), description="",
                     depends_on=()):
        kgmod.check_word_cap(f"{title} {description}", f"work {id}")
        if self.db.execute("SELECT id FROM work_items WHERE id=?",
                           (id,)).fetchone():
            self._attach_justifications(id, justified_by)
            return id
        canon = self.canonical_entity_id(entity_id) if entity_id else None
        generation = self.entity_state(canon)["generation"] if canon else 1
        norm_type = self.normalize_work_type(
            type_, self._entity_kind(canon), title)
        identity = self.work_identity_key(norm_type, canon, title,
                                          generation=generation)
        self.db.execute(
            "INSERT INTO work_items(id,type,title,description,status,claimer,"
            "preconditions,entity_id,created_by,resolution_obs_id,created_at,"
            "updated_at,embedding,embedding_model,generation,identity_key,"
            "justified_by_json,depends_on_json,blocked_by_json) "
            "VALUES(?,?,?,?,?,NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (id, norm_type, title, description, status,
             json.dumps(preconditions or []), canon, created_by, None,
             self.now(), self.now(),
             self._embed(f"{title}. {description}".strip()),
             self.embedder.name, generation, identity,
             json.dumps(list(justified_by)), json.dumps(list(depends_on)),
             "[]"))
        self._event(created_by, "work_item", id, "created",
                    {"type": norm_type, "entity_id": canon,
                     "identity_key": identity,
                     "justified_by": list(justified_by)})
        self.db.commit()
        return id

    def _cached_work_classify(self, judge, a_id, b_id, a_text, b_text):
        """Work-duplicate verdicts go through the same prompt-versioned
        cache as observation verdicts; repeat sweeps stay free."""
        import hashlib as _hl
        h = _hl.sha256(
            f"{PROMPT_VERSION}|work_item|{judge.name}|{a_id}|{b_id}|"
            f"{a_text}|{b_text}".encode()).hexdigest()
        cached = self.db.execute(
            "SELECT * FROM judge_cache WHERE pair_hash=?", (h,)).fetchone()
        if cached and cached["verdict"] not in (None, "pending"):
            return {"verdict": cached["verdict"],
                    "confidence": cached["confidence"], "cached": True}
        v = judge.classify(a_text, b_text, kind="work_item")
        if not v.get("parse_failure"):
            self.db.execute(
                "INSERT INTO judge_cache(pair_hash,kind,a_id,b_id,verdict,"
                "confidence,judge,raw,latency_s,created_at,attempts,"
                "last_attempt) VALUES(?,?,?,?,?,?,?,?,?,?,1,?) "
                "ON CONFLICT(pair_hash) DO UPDATE SET "
                "verdict=excluded.verdict,confidence=excluded.confidence,"
                "raw=excluded.raw,last_attempt=excluded.last_attempt",
                (h, "work_item", a_id, b_id, v.get("verdict"),
                 v.get("confidence"), judge.name,
                 json.dumps({"blocks_work": bool(v.get("blocks_work"))}),
                 v.get("latency_s"), self.now(), self.now()[:10]))
            self.db.commit()
        return v

    def propose_work_deduped(self, id, type_, title, entity_id=None,
                             created_by="consolidator", preconditions=None,
                             status="proposed", justified_by=(),
                             description="", judge=None):
        canon = self.canonical_entity_id(entity_id) if entity_id else None
        norm_type = self.normalize_work_type(
            type_, self._entity_kind(canon), title)
        existing_id = self.db.execute(
            "SELECT id,status FROM work_items WHERE id=?", (id,)).fetchone()
        if existing_id:
            # Idempotent re-proposal of a known candidate (open or
            # terminal): never re-judge, never resurrect.
            self._attach_justifications(id, justified_by)
            return {"action": "existing", "work_item": id,
                    "proposed_id": id, "title": title,
                    "skipped": f"work id already exists "
                               f"({existing_id['status']})"}
        if canon and norm_type.endswith("removal"):
            st = self.entity_state(canon)
            if st["state"] == "removed":
                return {"action": "suppressed_tombstone", "work_item": None,
                        "proposed_id": id, "title": title,
                        "skipped": f"{canon} removed at {st['removed_at']}"}
        exact = self.find_exact_work_duplicate(norm_type, canon, title,
                                               exclude_id=id)
        if exact:
            self._attach_justifications(exact["id"], justified_by)
            if preconditions:
                cpre = _json_loads(exact["preconditions"], [])
                seen = {json.dumps(p, sort_keys=True) for p in cpre}
                cpre += [p for p in preconditions
                         if json.dumps(p, sort_keys=True) not in seen]
                st = "blocked" if exact["status"] in (
                    "proposed", "ready") else exact["status"]
                self.db.execute(
                    "UPDATE work_items SET preconditions=?,status=?,"
                    "updated_at=? WHERE id=?",
                    (json.dumps(cpre), st, self.now(), exact["id"]))
                self.db.commit()
            return {"action": "merged_exact", "work_item": exact["id"],
                    "proposed_id": id, "title": title,
                    "identity_key": exact["identity_key"],
                    "skipped": f"exact duplicate of {exact['id']}"}
        # Fuzzy lane is deliberately narrow: same canonical entity and
        # generation only.  Different targets never merge on title text.
        if judge is not None and canon:
            draft = f"{norm_type}: {title}. {description}".strip()
            draft_vec = self.embedder.encode([draft])[0]
            import numpy as np
            cands = []
            for w in self.db.execute(
                    "SELECT * FROM work_items WHERE entity_id=? "
                    "AND status IN ('proposed','ready','blocked','claimed') "
                    "AND generation=?", (canon, self.entity_state(canon)
                                         ["generation"])):
                if w["id"] == id or not w["embedding"]:
                    continue
                sim = float(kgmod.blob_to_vec(w["embedding"]) @ draft_vec)
                cands.append((sim, dict(w)))
            floor = 0.6 if "bge" in self.embedder.name.lower() else 0.35
            for sim, w in sorted(cands, reverse=True)[:2]:
                if sim < floor:
                    continue
                try:
                    v = self._cached_work_classify(
                        judge, id, w["id"], draft,
                        f"{w['type']}: {w['title']}. {w['description']}")
                except ModelUnavailable as e:
                    return {"action": "deferred_model_unavailable",
                            "work_item": None, "proposed_id": id,
                            "title": title,
                            "skipped": f"model unavailable: {e}"}
                if v.get("verdict") == "duplicate" and \
                        (v.get("confidence") or 0) >= 0.8:
                    self._attach_justifications(w["id"], justified_by)
                    return {"action": "merged_fuzzy", "work_item": w["id"],
                            "proposed_id": id, "title": title,
                            "confidence": v.get("confidence"),
                            "reason": v.get("reason", ""),
                            "skipped": f"fuzzy duplicate of {w['id']}"}
        # Dropped/completed suppression (simple TTL/cooldown POC
        # model): dropped needs cooldown elapsed + post-drop evidence;
        # completed is suppressed for a retention window, then strong
        # recurrence (>= recurrence_new_observations) opens a new
        # epoch.  New generation changes identity_key outright.
        if canon:
            identity = self.work_identity_key(
                norm_type, canon, title,
                generation=self.entity_state(canon)["generation"])
            rejected = self.db.execute(
                "SELECT * FROM work_items WHERE identity_key=? AND "
                "external_outcome IN ('dropped','rejected') "
                "ORDER BY rejected_at DESC "
                "LIMIT 1", (identity,)).fetchone()
            if rejected is not None:
                new_evidence = []
                for oid in justified_by:
                    o = self.db.execute(
                        "SELECT created_at FROM observations WHERE id=?",
                        (oid,)).fetchone()
                    if o and rejected["rejected_at"] and \
                            o["created_at"] > rejected["rejected_at"]:
                        new_evidence.append(oid)
                # Cooldown: even with new evidence, a rejected cluster
                # is not redispatched immediately.  It becomes
                # eligible after cooldown_until, or sooner if
                # reinforcement has materially grown (>=2 new
                # supporting observations since rejection).
                in_cooldown = bool(rejected["cooldown_until"]) and \
                    self.now() < rejected["cooldown_until"]
                if not new_evidence or in_cooldown:
                    self._event(created_by, "work_item", rejected["id"],
                                "recreation_suppressed_after_rejection",
                                {"identity_key": identity,
                                 "rejection_reason":
                                     rejected["rejection_reason"]})
                    self.db.commit()
                    return {"action": "suppressed_rejected",
                            "work_item": rejected["id"],
                            "proposed_id": id, "title": title,
                            "identity_key": identity,
                            "skipped": "equivalent work rejected: "
                                       + (rejected["rejection_reason"]
                                          or "")}
            completed = self.db.execute(
                "SELECT * FROM work_items WHERE identity_key=? AND "
                "external_outcome='completed' ORDER BY updated_at DESC "
                "LIMIT 1", (identity,)).fetchone()
            if completed is not None:
                new_evidence = []
                for oid in justified_by:
                    o = self.db.execute(
                        "SELECT created_at FROM observations WHERE id=?",
                        (oid,)).fetchone()
                    if o and o["created_at"] > completed["updated_at"]:
                        new_evidence.append(oid)
                retention_until = (
                    datetime.fromisoformat(
                        completed["updated_at"].replace("Z", "+00:00"))
                    + timedelta(days=self.decay[
                        "completed_retention_days"])).isoformat(
                            timespec="seconds")
                strong = len(new_evidence) >= self.decay[
                    "recurrence_new_observations"]
                if self.now() < retention_until or not strong:
                    self._event(created_by, "work_item", completed["id"],
                                "recreation_suppressed_after_completion",
                                {"identity_key": identity,
                                 "retention_until": retention_until,
                                 "new_evidence": new_evidence})
                    self.db.commit()
                    return {"action": "suppressed_completed",
                            "work_item": completed["id"],
                            "proposed_id": id, "title": title,
                            "identity_key": identity,
                            "skipped": "completed cluster in retention; "
                                       "strong recurrence required"}
        self.propose_work(id, norm_type, title, entity_id=canon,
                          created_by=created_by, preconditions=preconditions,
                          status=status, justified_by=justified_by,
                          description=description)
        return {"action": "created", "work_item": id, "proposed_id": id,
                "title": title}

    def claim_work(self, id, claimer, at=None, lease_days=14):
        at = at or self.now()
        expires = (datetime.fromisoformat(at.replace("Z", "+00:00"))
                   + timedelta(days=lease_days)).isoformat(timespec="seconds")
        cur = self.db.execute(
            "UPDATE work_items SET status='claimed',claimer=?,claimed_at=?,"
            "claim_expires_at=?,updated_at=? WHERE id=? AND status='ready'",
            (claimer, at, expires, at, id))
        if cur.rowcount:
            self._event(claimer, "work_item", id, "claimed",
                        {"claim_expires_at": expires})
        self.db.commit()
        if cur.rowcount == 0:
            r = self.db.execute(
                "SELECT status,claimer FROM work_items WHERE id=?",
                (id,)).fetchone()
            raise ValueError(
                f"cannot claim {id}: status={r['status'] if r else 'missing'} "
                f"claimer={r['claimer'] if r else None}")
        return {"work_item": id, "claimer": claimer, "claimed_at": at,
                "claim_expires_at": expires}

    def dispatch_payload(self, work_id):
        """Minimal candidate package for the workflow system: the work, its
        justifying traces, competing/disputed signals, and
        reinforcement.  The workflow system owns evidence collection,
        certification, and the decision; Ceres only avoids duplicate
        dispatch and attaches the local signal honestly."""
        row = self.db.execute("SELECT * FROM work_items WHERE id=?",
                              (work_id,)).fetchone()
        if row is None:
            raise KeyError(work_id)
        justified = []
        disputes = []
        for oid in _json_loads(row["justified_by_json"], []):
            o = self.db.execute(
                "SELECT id,text,author,created_at,status,"
                "disputed_with_json FROM observations WHERE id=?",
                (oid,)).fetchone()
            if not o:
                continue
            justified.append({"id": o["id"], "text": o["text"],
                              "author": o["author"],
                              "created_at": o["created_at"],
                              "status": o["status"]})
            for d in _json_loads(o["disputed_with_json"], []):
                if not d.get("resolved_at"):
                    disputes.append({"observation_id": oid,
                                     "disputed_with": d.get("id"),
                                     "blocks_work": d.get("blocks_work")})
        cluster = None
        if row["cluster_id"]:
            c = self.db.execute("SELECT * FROM clusters WHERE id=?",
                                (row["cluster_id"],)).fetchone()
            if c:
                cluster = dict(c)
                cluster.pop("embedding", None)
        latest = max((o["created_at"] for o in justified),
                     default=None)
        return {
            # Formal dispatch contract (generic workflow interface):
            "idempotency_key": row["idempotency_key"] or (
                "cluster:%s:epoch:%d" % (
                    (cluster or {}).get("guid") or row["cluster_id"]
                    or work_id,
                    int(row["dispatch_epoch"] or 0) + 1)),
            "cluster_id": row["cluster_id"],
            "cluster_guid": (cluster or {}).get("guid"),
            "representative": cluster["representative_text"]
                if cluster else row["title"],
            "cluster_summary": {
                "title": row["title"], "type": row["type"],
                "entity_id": row["entity_id"],
                "generation": row["generation"],
                "status": cluster["status"] if cluster else "open"},
            "supporting_observations": justified,
            "reinforcement": cluster["reinforcement"]
                if cluster else len(justified),
            "distinct_authors": cluster["distinct_authors"]
                if cluster else None,
            "freshness": {"latest_observation_at": latest,
                          "cluster_expires_at":
                              cluster["expires_at"] if cluster else None},
            "dispatch_rationale": row["dispatch_rationale"],
            "disputes": disputes,
            "blocked_by": _json_loads(row["blocked_by_json"], []),
            "work_id": work_id, "identity_key": row["identity_key"],
        }

    def dispatch_work(self, work_id, external_workflow_id, at=None,
                      rationale=None):
        """Consolidator dispatches a cluster to the workflow system.

        Dispatch is consolidator judgment, not an observation count:
        a single-observation cluster may matter (low-traffic area,
        severe, concrete).  `rationale` records briefly why --
        reinforcement, severity, evidence, freshness, area traffic,
        competing observations, prior outcomes/cooldown, budget.
        It is an audit trail, not certification evidence.
        Cluster model (2026-12-29): the work row is the cluster
        record.  At most one open workflow per cluster
        (atomic claim + deterministic identity).  The cluster records
        the workflow unique ID, dispatch state/epoch, and
        an idempotency key (identity_key + epoch) so consolidator
        retries cannot create duplicate workflows: re-dispatch with
        the same workflow ID is a no-op success, a different ID while
        one is open is refused.  Returns False if not dispatchable."""
        at = at or self.now()
        row = self.db.execute("SELECT * FROM work_items WHERE id=?",
                              (work_id,)).fetchone()
        if row is None:
            return False
        if row["status"] == "claimed" and \
                row["workflow_id"] == external_workflow_id:
            return True  # idempotent retry of the same dispatch
        try:
            self.claim_work(work_id, external_workflow_id, at=at)
        except ValueError:
            return False
        guid = None
        reserved_epoch = reserved_key = None
        if row["cluster_id"]:
            c = self.db.execute(
                "SELECT guid,dispatch_reserved_epoch,"
                "dispatch_reserved_key FROM clusters WHERE id=?",
                (row["cluster_id"],)).fetchone()
            if c:
                guid = c[0]
                reserved_epoch, reserved_key = c[1], c[2]
        # Cluster-owned reservation wins: epoch/key were reserved
        # atomically before the remote call and must be adopted
        # verbatim, never re-incremented on retry/recording.
        epoch = int(reserved_epoch) if reserved_epoch else \
            int(row["dispatch_epoch"] or 0) + 1
        idem = reserved_key or \
            f"cluster:{guid or row['cluster_id'] or work_id}" \
            f":epoch:{epoch}"
        reinforcement = sum(
            x["reinforcement"] for x in
            self.signal_strength(row["entity_id"])) \
            if row["entity_id"] else None
        self.db.execute(
            "UPDATE work_items SET dispatch_state='dispatched',"
            "dispatched_to=?,dispatched_at=?,workflow_id=?,"
            "dispatch_epoch=?,idempotency_key=?,"
            "reinforcement_at_dispatch=?,dispatch_rationale=? "
            "WHERE id=?",
            (external_workflow_id, at, external_workflow_id, epoch,
             idem, reinforcement, rationale, work_id))
        self._event(external_workflow_id, "work_item", work_id,
                    "dispatched",
                    {"workflow_id": external_workflow_id,
                     "dispatch_epoch": epoch, "idempotency_key": idem,
                     "rationale": rationale})
        if row["cluster_id"]:
            self.db.execute(
                "UPDATE clusters SET status='dispatched',"
                "decision_state='dispatched',workflow_state='open',"
                "workflow_id=?,dispatch_epoch=?,"
                "idempotency_key=?,work_id=?,updated_at=? WHERE id=?",
                (external_workflow_id, epoch, idem, work_id, at,
                 row["cluster_id"]))
        self.db.commit()
        return True

    def record_external_outcome(self, work_id, outcome, actor,
                                evidence=None, reason=None, at=None,
                                next_review_at=None, disposition=None):
        """Workflow outcome callback/poll (generic contract).

        Workflow states (2026-12-29): open (still working),
        completed (investigation finished), not_yet (legitimate work
        but wait for something else).  Completed carries a
        disposition: done (work was done; longer suppression) or
        no_action (decided not to do it; cooldown, only post-
        completion observations count toward re-dispatch).  Ceres
        needs only identity + state + disposition, not the evidence.
        Aliases: monitoring->not_yet, dropped->completed/no_action,
        deployed->completed/done, verified->not_yet.
        """
        if outcome == "dropped":
            outcome, disposition = "completed", disposition or "no_action"
        elif outcome == "deployed":
            outcome, disposition = "completed", disposition or "done"
        elif outcome in ("monitoring", "verified"):
            outcome = "not_yet"
        if outcome not in ("not_yet", "completed"):
            raise ValueError(f"unknown workflow outcome {outcome!r}")
        if outcome == "completed" and disposition not in (
                "done", "no_action"):
            raise ValueError(
                "completed requires disposition done|no_action")
        if outcome == "completed" and disposition == "no_action":
            outcome = "dropped"  # internal cooldown path
        at = at or self.now()
        row = self.db.execute("SELECT * FROM work_items WHERE id=?",
                              (work_id,)).fetchone()
        if row is None:
            raise KeyError(work_id)
        ev = json.dumps(evidence or {})
        if outcome == "not_yet":
            self.db.execute(
                "UPDATE work_items SET dispatch_state='not_yet',"
                "external_outcome='not_yet',outcome_evidence_json=?,"
                "updated_at=? WHERE id=?", (ev, at, work_id))
            self._event(actor, "work_item", work_id, "workflow_not_yet",
                        {"evidence": evidence or {}})
            if row["cluster_id"]:
                self.db.execute(
                    "UPDATE clusters SET status='dispatched',"
                    "decision_state='dispatched',"
                    "workflow_state='not_yet',"
                    "next_review_at=?,outcome_reason=?,outcome_at=?,"
                    "updated_at=? WHERE id=?",
                    (next_review_at, reason, at, at, row["cluster_id"]))
            self.db.commit()
            return {"work_id": work_id, "status": row["status"],
                    "dispatch_state": "not_yet",
                    "cluster_status": "dispatched",
                    "workflow_state": "not_yet",
                    "next_review_at": next_review_at}
        if outcome == "completed":
            self.db.execute(
                "UPDATE work_items SET dispatch_state='completed',"
                "external_outcome='completed',outcome_evidence_json=?,"
                "updated_at=? WHERE id=?", (ev, at, work_id))
            if row["cluster_id"]:
                self.db.execute(
                    "UPDATE clusters SET status='completed',"
                    "decision_state='decided',"
                    "workflow_state='completed',disposition='done',"
                    "outcome_reason=?,outcome_at=?,updated_at=? WHERE id=?",
                    (reason, at, at, row["cluster_id"]))
            self.db.commit()
            self.set_work_status(work_id, "done", claimer=actor)
            return {"work_id": work_id, "status": "done",
                    "dispatch_state": "completed",
                    "cluster_status": "completed"}
        reason = reason or "dropped by the workflow system"
        # Simple fixed cooldown (POC default, configurable).  Only
        # post-drop observations count toward re-dispatch.
        prior_drops = 0
        if row["cluster_id"]:
            c = self.db.execute(
                "SELECT drop_count FROM clusters WHERE id=?",
                (row["cluster_id"],)).fetchone()
            prior_drops = int(c[0] or 0) if c else 0
        drop_count = prior_drops + 1
        cooldown_days = self.decay["dropped_cooldown_days"]
        self.db.execute(
            "UPDATE work_items SET status='abandoned',"
            "dispatch_state='dropped',external_outcome='dropped',"
            "outcome_evidence_json=?,rejection_reason=?,rejected_at=?,"
            "claimer=NULL,claim_expires_at=NULL,updated_at=?,"
            "cooldown_until=? WHERE id=?",
            (ev, reason, at, at,
             (datetime.fromisoformat(at.replace("Z", "+00:00"))
              + timedelta(days=cooldown_days)).isoformat(
                  timespec="seconds"),
             work_id))
        self._event(actor, "work_item", work_id, "workflow_dropped",
                    {"reason": reason, "evidence": evidence or {}})
        if row["cluster_id"]:
            self.db.execute(
                "UPDATE clusters SET status='dropped',decision_state='decided',"
                "workflow_state='completed',disposition='no_action',"
                "outcome_reason=?,outcome_at=?,drop_count=?,"
                "cooldown_until=(SELECT cooldown_until FROM work_items "
                "WHERE id=?),updated_at=? WHERE id=?",
                (reason, at, drop_count, work_id, at, row["cluster_id"]))
        self.db.commit()
        obs_id = f"rejection:{work_id}"
        if self.db.execute("SELECT 1 FROM observations WHERE id=?",
                           (obs_id,)).fetchone() is None:
            self.observe(
                obs_id,
                f"Workflow dropped candidate work "
                f"'{row['title']}': {reason}",
                actor, author_kind="external_workflow",
                provenance={"source": f"external-workflow:{work_id}",
                            "source_date": at[:10]},
                about=(row["entity_id"],) if row["entity_id"] else (),
                created_at=at)
            # A rejection is state, not a bundled claim to split.
            self.db.execute(
                "UPDATE observations SET split_state='atomic' WHERE id=?",
                (obs_id,))
            self.db.commit()
        return {"work_id": work_id, "status": "abandoned",
                "dispatch_state": "dropped",
                "cluster_status": "dropped",
                "rejection_observation_id": obs_id}

    def set_work_status(self, id, status, claimer=None,
                        resolution_obs_id=None):
        if status == "claimed":
            return self.claim_work(id, claimer or "agent")
        prev = self.db.execute("SELECT * FROM work_items WHERE id=?",
                               (id,)).fetchone()
        self.db.execute(
            "UPDATE work_items SET status=?,claimer=COALESCE(?,claimer),"
            "resolution_obs_id=COALESCE(?,resolution_obs_id),updated_at=? "
            "WHERE id=?",
            (status, claimer, resolution_obs_id, self.now(), id))
        self._event(claimer or "system", "work_item", id, "status",
                    {"from": prev["status"] if prev else None, "to": status,
                     "resolution_obs_id": resolution_obs_id})
        self.db.commit()
        if status == "abandoned":
            for r in self.db.execute(
                    "SELECT id FROM work_items WHERE canonical_id=? "
                    "AND status='duplicate'", (id,)).fetchall():
                self.db.execute(
                    "UPDATE work_items SET status='proposed',"
                    "canonical_id=NULL,updated_at=? WHERE id=?",
                    (self.now(), r["id"]))
            self.db.commit()
        if (status == "done" and prev and prev["entity_id"]
                and (prev["type"] or "").endswith("removal")):
            self.mark_entity_removed(prev["entity_id"], at=self.now(),
                                     resolution_obs_id=resolution_obs_id)

    def search(self, query, k=10, kinds=("observation", "entity", "work_item"),
               include_historical=False):
        """Embedding search only; exact identifier tokens get a boost.
        Lite deliberately drops BM25/RRF as a core requirement."""
        import numpy as np
        qvec = self.embedder.encode([query])[0]
        qtokens = set(re.findall(r"[a-z0-9_]+", query.lower()))
        hits = []
        tables = {"observation": "observations", "entity": "entities",
                  "work_item": "work_items"}
        for kind in kinds:
            if kind not in tables:
                continue
            for r in self.db.execute(f"SELECT * FROM {tables[kind]}"):
                if not r["embedding"]:
                    continue
                if kind == "observation":
                    if include_historical:
                        # As-written parents are the historical record;
                        # split children would crowd them out.
                        if r["parent_id"]:
                            continue
                    elif r["status"] != "active":
                        continue
                    text = r["text"]
                elif kind == "entity":
                    if r["canonical_id"]:
                        continue
                    text = f"{r['name']} {r['description']}"
                else:
                    if r["status"] == "duplicate":
                        continue
                    text = f"{r['title']} {r['description']}"
                sim = float(kgmod.blob_to_vec(r["embedding"]) @ qvec)
                overlap = len(qtokens & set(re.findall(
                    r"[a-z0-9_]+", text.lower())))
                hits.append({"kind": kind, "id": r["id"], "text": text,
                             "score": sim + 0.05 * overlap,
                             "similarity": round(sim, 4),
                             "bm25_rank": None})
        return sorted(hits, key=lambda h: -h["score"])[:k]

    def ensure_clusters(self, ttl_days=None, only_observation_ids=None):
        ttl_days = ttl_days or self.decay["cluster_ttl_days"]
        """Thin formal cluster rows (2026-12-29): a cluster is
        not merely emergent linked observations.  Each active claim
        anchors a cluster row holding representative text/embedding,
        reinforcement, TTL/expiry, status, and the workflow system dispatch
        state; observations carry cluster_id (duplicates inherit
        their canonical claim's cluster).  The consolidator creates
        clusters and associations; the concept stays minimal."""
        now = self.now()
        expires = (datetime.fromisoformat(now.replace("Z", "+00:00"))
                   + timedelta(days=ttl_days)).isoformat(
                       timespec="seconds")
        _only = (set(only_observation_ids)
                 if only_observation_ids is not None else None)
        for o in self.db.execute(
                "SELECT * FROM observations WHERE status='active' "
                "ORDER BY created_at,id").fetchall():
            if _only is not None and o["id"] not in _only and \
                    not o["cluster_id"]:
                # Deferred rows stay unclustered for a later pass.
                # Already-clustered rows may refresh reinforcement.
                continue
            cid = o["cluster_id"] or f"cluster:{o['id']}"
            dups = self.db.execute(
                "SELECT id,author,created_at FROM observations WHERE "
                "canonical_id=? AND status='duplicate'",
                (o["id"],)).fetchall()
            latest = max([o["created_at"]] +
                         [d["created_at"] for d in dups])
            cluster_expires = (
                datetime.fromisoformat(latest.replace("Z", "+00:00"))
                + timedelta(days=ttl_days)).isoformat(timespec="seconds")
            authors = {o["author"]} | {d["author"] for d in dups}
            existing = self.db.execute(
                "SELECT id,status FROM clusters WHERE id=?",
                (cid,)).fetchone()
            if existing:
                # Reinforcement extends expiry; an expired cluster
                # revived by a new observation returns to open.
                # Monitoring/dispatched/completed never decay here.
                self.db.execute(
                    "UPDATE clusters SET reinforcement=?,"
                    "distinct_authors=?,expires_at=?,updated_at=?,"
                    "status=CASE WHEN status='expired' THEN 'open' "
                    "ELSE status END WHERE id=? AND status NOT IN "
                    "('monitoring','dispatched','completed')",
                    (1 + len(dups), len(authors), cluster_expires,
                     now, cid))
            else:
                self.db.execute(
                    "INSERT INTO clusters(id,representative_text,"
                    "embedding,embedding_model,entity_id,reinforcement,"
                    "distinct_authors,status,expires_at,created_at,"
                    "updated_at,guid) VALUES(?,?,?,?,?,?,?,'open',?,?,?,?)",
                    (cid, o["text"], o["embedding"],
                     o["embedding_model"],
                     self.canonical_entity_id(o["entity_id"])
                     if o["entity_id"] else None,
                     1 + len(dups), len(authors), cluster_expires, now, now,
                     str(uuid.uuid4())))
                self._event("consolidator", "cluster", cid, "created",
                            {"representative_observation": o["id"],
                             "entity_id": o["entity_id"]})
            self.db.execute(
                "UPDATE observations SET cluster_id=? WHERE id=?",
                (cid, o["id"]))
            for d in dups:
                self.db.execute(
                    "UPDATE observations SET cluster_id=? WHERE id=?",
                    (cid, d["id"]))
        # Link work to the cluster of its first justifying claim.
        for w in self.db.execute(
                "SELECT id,justified_by_json,cluster_id FROM work_items "
                "WHERE cluster_id IS NULL").fetchall():
            for oid in _json_loads(w["justified_by_json"], []):
                o = self.db.execute(
                    "SELECT cluster_id FROM observations WHERE id=?",
                    (oid,)).fetchone()
                if o and o["cluster_id"]:
                    self.db.execute(
                        "UPDATE work_items SET cluster_id=? WHERE id=?",
                        (o["cluster_id"], w["id"]))
                    self.db.execute(
                        "UPDATE clusters SET work_id=?,updated_at=? "
                        "WHERE id=?", (w["id"], now, o["cluster_id"]))
                    break
        for c in self.db.execute(
                "SELECT id,status FROM clusters WHERE status IN "
                "('open','dropped') AND expires_at IS NOT NULL AND "
                "expires_at < ?", (now,)).fetchall():
            self.db.execute(
                "UPDATE clusters SET status='expired',updated_at=? "
                "WHERE id=?", (now, c["id"]))
            self._event("consolidator", "cluster", c["id"], "expired",
                        {"prior_status": c["status"]})
        self.db.commit()
        return self.db.execute(
            "SELECT COUNT(*) FROM clusters").fetchone()[0]

    def signal_strength(self, entity_id):
        """Stigmergic reinforcement: redundant observations merged into
        a canonical claim strengthen its trace instead of being waste.
        Returns per-claim reinforcement (1 + merged duplicates, distinct
        authors) for active claims about the entity, strongest first.
        Decay is handled by staleness/generations, not by fading
        counts: software needs auditability nature doesn't."""
        canon = self.canonical_entity_id(entity_id)
        out = []
        for o in self.observations_about(canon):
            if o["status"] != "active":
                continue
            dups = self.db.execute(
                "SELECT author FROM observations WHERE canonical_id=? "
                "AND status='duplicate'", (o["id"],)).fetchall()
            authors = {o["author"]} | {d[0] for d in dups}
            out.append({"observation_id": o["id"],
                        "reinforcement": 1 + len(dups),
                        "distinct_authors": len(authors),
                        "disputed": bool(_json_loads(
                            o["disputed_with_json"], []))})
        return sorted(out, key=lambda x: -x["reinforcement"])

    # -- rich read API (investigator agents, UI, observability) ----
    # Decay/removal is soft-flag only: nothing in the core physically
    # deletes observations, clusters, work, or events.  History is
    # retained for audit, investigator context, and revival.
    def get_cluster(self, cluster_id):
        r = self.db.execute("SELECT * FROM clusters WHERE id=? OR "
                            "guid=?", (cluster_id, cluster_id)).fetchone()
        if not r:
            return None
        d = dict(r); d.pop("embedding", None)
        d["observations"] = self.list_observations(cluster_id=r["id"])
        return d

    def list_clusters(self, status=None, updated_since=None,
                      workflow_state=None, limit=100):
        q = "SELECT * FROM clusters WHERE 1=1"; args = []
        if status:
            q += " AND status=?"; args.append(status)
        if workflow_state:
            q += " AND workflow_state=?"; args.append(workflow_state)
        if updated_since:
            q += " AND updated_at>=?"; args.append(updated_since)
        q += " ORDER BY updated_at DESC LIMIT ?"; args.append(limit)
        out = []
        for r in self.db.execute(q, args):
            d = dict(r); d.pop("embedding", None); out.append(d)
        return out

    def search_clusters(self, query_text, k=10,
                        include_historical=False):
        hits = self.search(query_text, k=k * 3,
                           kinds=("observation",),
                           include_historical=include_historical)
        seen, out = set(), []
        for h in hits:
            o = self.db.execute(
                "SELECT cluster_id FROM observations WHERE id=?",
                (h["id"],)).fetchone()
            cid = o[0] if o else None
            if cid and cid not in seen:
                seen.add(cid)
                c = self.get_cluster(cid)
                if c:
                    c["score"] = h["score"]; out.append(c)
            if len(out) >= k:
                break
        return out

    def get_observation(self, observation_id):
        r = self.db.execute("SELECT * FROM observations WHERE id=?",
                            (observation_id,)).fetchone()
        if not r:
            return None
        d = dict(r); d.pop("embedding", None); return d

    def observation_by_external_link(self, external_namespace,
                                     external_link_id=None):
        """Composite lookup.  Accepts (namespace, link_id) or a
        single 'namespace:key' shorthand."""
        if external_link_id is None and external_namespace and \
                ":" in str(external_namespace):
            external_namespace, external_link_id = \
                str(external_namespace).split(":", 1)
        if not external_namespace or not external_link_id:
            return None
        r = self.db.execute(
            "SELECT * FROM observations WHERE external_namespace=? "
            "AND external_link_id=?",
            (external_namespace, external_link_id)).fetchone()
        if not r:
            return None
        d = dict(r); d.pop("embedding", None); return d

    def observation_by_linked_id(self, linked_id):
        return self.observation_by_external_link(linked_id)

    def has_linked_id(self, linked_id):
        return self.observation_by_linked_id(linked_id) is not None

    @staticmethod
    def make_linked_id(producer, key):
        producer = str(producer).strip().strip(":")
        key = str(key).strip()
        if not producer or not key:
            raise ValueError("linked_id needs producer and key")
        return f"{producer}:{key}"

    def exists_by_external_link(self, external_namespace,
                                external_link_id=None):
        """Does an observation exist with this external link?"""
        return self.observation_by_external_link(
            external_namespace, external_link_id) is not None

    def list_by_external_namespace(self, external_namespace,
                                   limit=200):
        """All linked observations a producer namespace inserted."""
        out = []
        for r in self.db.execute(
                "SELECT * FROM observations WHERE "
                "external_namespace=? ORDER BY created_at,id LIMIT ?",
                (external_namespace, limit)):
            d = dict(r); d.pop("embedding", None); out.append(d)
        return out

    def get_observation_by_external_link(self, external_namespace,
                                         external_link_id=None):
        """Full chain: exists? observation -> resulting cluster ->
        workflow link/state/disposition."""
        obs = self.observation_by_external_link(
            external_namespace, external_link_id)
        ns = obs["external_namespace"] if obs else external_namespace
        lid = obs["external_link_id"] if obs else external_link_id
        if not obs:
            return {"exists": False, "external_namespace": ns,
                    "external_link_id": lid,
                    "linked_id": f"{ns}:{lid}" if lid else ns,
                    "observation": None, "cluster": None,
                    "workflow": None}
        cluster = (self.get_cluster(obs["cluster_id"])
                   if obs.get("cluster_id") else None)
        workflow = None
        if cluster:
            workflow = {
                "workflow_id": cluster.get("workflow_id"),
                "workflow_state": cluster.get("workflow_state"),
                "disposition": cluster.get("disposition"),
                "dispatch_epoch": cluster.get("dispatch_epoch"),
                "dispatch_decision": cluster.get("dispatch_decision"),
                "dispatch_decision_reason":
                    cluster.get("dispatch_decision_reason"),
                "cooldown_until": cluster.get("cooldown_until"),
                "linked": bool(cluster.get("workflow_id")),
            }
        return {"exists": True, "external_namespace": ns,
                "external_link_id": lid,
                "linked_id": f"{ns}:{lid}",
                "observation": obs, "cluster": cluster,
                "workflow": workflow}

    def list_observations(self, cluster_id=None, entity_id=None,
                          status=None, author=None, since=None,
                          linked_id=None, external_namespace=None,
                          external_link_id=None, limit=200):
        q = "SELECT * FROM observations WHERE 1=1"; args = []
        if cluster_id:
            q += " AND cluster_id=?"; args.append(cluster_id)
        if entity_id:
            q += " AND entity_id=?"; args.append(entity_id)
        if status:
            q += " AND status=?"; args.append(status)
        if author:
            q += " AND author=?"; args.append(author)
        if since:
            q += " AND created_at>=?"; args.append(since)
        if linked_id:
            q += " AND linked_id=?"; args.append(linked_id)
        if external_namespace:
            q += " AND external_namespace=?"
            args.append(external_namespace)
        if external_link_id:
            q += " AND external_link_id=?"
            args.append(external_link_id)
        q += " ORDER BY created_at,id LIMIT ?"; args.append(limit)
        out = []
        for r in self.db.execute(q, args):
            d = dict(r); d.pop("embedding", None); out.append(d)
        return out

    def search_observations(self, query_text, k=10,
                            include_historical=False):
        return self.search(query_text, k=k, kinds=("observation",),
                           include_historical=include_historical)

    def list_cluster_history(self, cluster_id):
        c = self.get_cluster(cluster_id)
        if not c:
            return []
        ids = [cluster_id, c["id"]] + [o["id"]
                                       for o in c["observations"]]
        if c.get("work_id"):
            ids.append(c["work_id"])
        ph = ",".join("?" * len(ids))
        return [dict(r) for r in self.db.execute(
            f"SELECT * FROM events WHERE object_id IN ({ph}) "
            "ORDER BY ts,id", ids)]

    def list_workflow_epochs(self, cluster_id):
        c = self.get_cluster(cluster_id)
        if not c:
            return []
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM events WHERE object_id IN (?,?) AND "
            "action IN ('dispatched','workflow_not_yet',"
            "'workflow_dropped','external_verified') ORDER BY ts,id",
            (c["id"], c.get("work_id") or ""))]

    def stats(self):
        q = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        census = {}
        for r in self.db.execute(
                "SELECT type,COUNT(*) FROM edges WHERE valid_until IS NULL "
                "GROUP BY type"):
            census[r[0]] = r[1]
        return {"entities": q("SELECT COUNT(*) FROM entities"),
                "observations": q("SELECT COUNT(*) FROM observations"),
                "work_items": q("SELECT COUNT(*) FROM work_items"),
                "events": q("SELECT COUNT(*) FROM events"),
                "edges": sum(census.values()),
                "edges_by_type": census,
                "storage": "lite-fields+events; edges is a derived view"}


# Compatibility alias: harnesses can swap KG implementations.
KG = LiteKG


def sync_flags(kg, flags, today):
    """Structured golden path, same policy as full Ceres, no edges."""
    created_entities = created_work = updated_work = abandoned_work = 0
    today_d = datetime.fromisoformat(today).date()
    kg.set_clock(today + "T12:00:00+00:00")
    for f in flags:
        eid = f"knob:{f['id']}"
        existed = kg.db.execute("SELECT id FROM entities WHERE id=?",
                                (eid,)).fetchone()
        attrs = dict(f)
        attrs["structured_id"] = f["id"]
        kg.add_entity(eid, "knob", f["name"],
                      f"Rollout flag owned by {f['owner']}. "
                      f"State: {f['rollout_state']}.",
                      attrs=attrs, source="structured-sync:flag-registry",
                      upsert=True)
        if not existed:
            created_entities += 1
        wid = f"work:remove-{f['id']}"
        existing = kg.db.execute("SELECT * FROM work_items WHERE id=?",
                                 (wid,)).fetchone()
        if f["rollout_state"] == "permanent":
            if existing and existing["status"] in (
                    "proposed", "ready", "blocked"):
                oid = f"obs:sync-{f['id']}-permanent-{today}"
                if not kg.db.execute(
                        "SELECT id FROM observations WHERE id=?",
                        (oid,)).fetchone():
                    kg.observe(
                        oid,
                        f"Flag registry: {f['id']} {f['name']} is now "
                        "permanent; do not remove it.",
                        author="structured-sync:flag-registry",
                        author_kind="system",
                        provenance={"registry_state": "permanent",
                                    "source_date": today},
                        about=(eid,), created_at=kg.now())
                kg.set_work_status(wid, "abandoned", resolution_obs_id=oid)
                abandoned_work += 1
            continue
        if f["rollout_state"] == "complete" and f.get("rollout_completed"):
            done_d = datetime.fromisoformat(f["rollout_completed"]).date()
            not_before = done_d + timedelta(days=30)
            status = "ready" if today_d >= not_before else "blocked"
            pre = [{"kind": "not_before", "date": not_before.isoformat(),
                    "rule": "removable 30 days after rollout completes",
                    "rollout_completed": f["rollout_completed"]}]
        else:
            status = "blocked"
            pre = [{"kind": "observation_condition",
                    "condition": f"rollout of knob {f['id']} complete",
                    "rule": "removable 30 days after rollout completes",
                    "entity_id": eid,
                    "satisfied_by_keywords": ["rollout complete",
                                              "rollout completed"]}]
        if existing:
            if existing["status"] in ("proposed", "ready", "blocked"):
                old_pre = _json_loads(existing["preconditions"], [])
                kept = [p for p in old_pre
                        if p.get("kind") == "contradiction"]
                new_pre = kept + pre
                new_status = "blocked" if kept else status
                if new_pre != old_pre or new_status != existing["status"]:
                    kg.db.execute(
                        "UPDATE work_items SET preconditions=?,status=?,"
                        "updated_at=? WHERE id=?",
                        (json.dumps(new_pre), new_status, kg.now(), wid))
                    kg._event("structured-sync:flag-registry", "work_item",
                              wid, "sync_updated",
                              {"status": new_status, "preconditions": new_pre})
                    kg.db.commit()
                    updated_work += 1
            continue
        kg.propose_work(wid, "flag-removal",
                        f"Remove knob {f['name']} ({f['id']})",
                        entity_id=eid,
                        created_by="structured-sync:flag-registry",
                        preconditions=pre, status=status)
        created_work += 1
    return {"entities_created": created_entities,
            "work_created": created_work, "work_updated": updated_work,
            "work_abandoned": abandoned_work, "flags_seen": len(flags)}


class Consolidator:
    """One periodic pass.  ``ask`` is optional: when present it is the
    single work-proposal model call per dirty signal-bearing entity
    (replacing triage+miner); when absent, deterministic derivation
    rules propose the maintenance shapes they can prove."""

    def __init__(self, kg, judge, today=None, run_id=None, ask=None,
                 proposer_name="lite-consolidator", max_unclustered=None,
                 model_call_budget=None):
        # Bounded work per invocation: at most max_unclustered oldest
        # unclustered observations are processed this pass and at most
        # model_call_budget model calls are spent; completed decisions
        # persist, unfinished work is left for the next pass, and
        # verdict caching + cluster assignment prevent double-processing.
        self.max_unclustered = max_unclustered
        self.model_call_budget = model_call_budget
        self.deferred_unclustered = 0
        self._eligible_ids = None
        self.kg = kg
        self.judge = judge
        self.today = today or kg.now()[:10]
        self.run_id = run_id or f"lite-{self.today}"
        self.ask = ask
        self.proposer_name = proposer_name
        self.decisions = []
        self.judged_pairs = []
        self.judge_calls = 0
        self.splitter_calls = 0
        self.proposal_calls = 0
        self.cache_hits = 0
        self.deterministic_verdicts = 0
        self.skipped_inactive_pairs = 0
        self.splitter_prefiltered = 0
        self.pending = []
        self.model_status = "ok"
        self._circuit_open = False

    # -- judge plumbing --------------------------------------------------
    def _pair_hash(self, kind, a_id, b_id, a_text, b_text):
        return hashlib.sha256(
            f"{PROMPT_VERSION}|{kind}|{self.judge.name}|{a_id}|{b_id}|"
            f"{a_text}|{b_text}".encode()).hexdigest()

    def _classify(self, kind, a_id, b_id, a_text, b_text):
        h = self._pair_hash(kind, a_id, b_id, a_text, b_text)
        cached = self.kg.db.execute(
            "SELECT * FROM judge_cache WHERE pair_hash=?", (h,)).fetchone()
        if cached and cached["verdict"] not in (None, "pending"):
            self.cache_hits += 1
            v = {"verdict": cached["verdict"],
                 "confidence": cached["confidence"],
                 "blocks_work": True, "cached": True}
            # blocks_work is stored in raw JSON for lite verdicts.
            raw = _json_loads(cached["raw"], {})
            if isinstance(raw, dict) and "blocks_work" in raw:
                v["blocks_work"] = bool(raw["blocks_work"])
            self.judged_pairs.append((kind, a_id, b_id, v["verdict"], True))
            return v
        if self._circuit_open:
            self.pending.append({"kind": kind, "a": a_id, "b": b_id,
                                 "reason": "model circuit open"})
            return None
        last_exc = None
        for attempt in range(2):
            try:
                self.judge_calls += 1
                v = self.judge.classify(a_text, b_text, kind=kind)
                break
            except ModelUnavailable as e:
                last_exc = e
                if not getattr(e, "retryable", False) or attempt == 1:
                    self._circuit_open = True
                    self.model_status = "degraded"
                    self.pending.append(
                        {"kind": kind, "a": a_id, "b": b_id,
                         "reason": f"model unavailable: {e}"})
                    return None
        if v.get("parse_failure"):
            # Bounded parse-failure handling: cache the attempt count;
            # after two failures treat as unrelated for 30 days by
            # caching that verdict (same policy family as full Ceres).
            attempts = int(cached["attempts"] or 0) + 1 if cached else 1
            verdict = "unrelated" if attempts >= 2 else "pending"
            self.kg.db.execute(
                "INSERT INTO judge_cache(pair_hash,kind,a_id,b_id,verdict,"
                "confidence,judge,raw,latency_s,created_at,attempts,"
                "last_attempt) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(pair_hash) DO UPDATE SET verdict=excluded.verdict,"
                "attempts=excluded.attempts,last_attempt=excluded.last_attempt",
                (h, kind, a_id, b_id, verdict, 0.0, self.judge.name,
                 json.dumps({"parse_failure": True}), v.get("latency_s"),
                 self.kg.now(), attempts, self.today))
            self.kg.db.commit()
            if verdict == "pending":
                self.pending.append({"kind": kind, "a": a_id, "b": b_id,
                                     "reason": "judge parse failure"})
                return None
            v = {"verdict": "unrelated", "confidence": 0.0,
                 "blocks_work": False, "reason": "parse failure bound"}
        self.kg.db.execute(
            "INSERT INTO judge_cache(pair_hash,kind,a_id,b_id,verdict,"
            "confidence,judge,raw,latency_s,created_at,attempts,last_attempt) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,1,?) "
            "ON CONFLICT(pair_hash) DO UPDATE SET verdict=excluded.verdict,"
            "confidence=excluded.confidence,raw=excluded.raw,"
            "last_attempt=excluded.last_attempt",
            (h, kind, a_id, b_id, v.get("verdict"), v.get("confidence"),
             self.judge.name,
             json.dumps({"blocks_work": v.get("blocks_work", True),
                         "reason": v.get("reason", "")}),
             v.get("latency_s"), self.kg.now(), self.today))
        self.kg.db.commit()
        self.judged_pairs.append((kind, a_id, b_id, v.get("verdict"), False))
        return v

    def _decision(self, action, **kw):
        rec = {"action": action, **kw}
        self.decisions.append(rec)
        self.kg._event("consolidator", kw.get("object_type", "observation"),
                       kw.get("object_id") or kw.get("a") or "",
                       action, kw)
        return rec

    # -- phases ------------------------------------------------------------
    def _expire_leases(self):
        for w in self.kg.db.execute(
                "SELECT * FROM work_items WHERE status='claimed' "
                "AND claim_expires_at IS NOT NULL").fetchall():
            if w["claim_expires_at"][:10] <= self.today:
                self.kg.db.execute(
                    "UPDATE work_items SET status='ready',claimer=NULL,"
                    "claimed_at=NULL,claim_expires_at=NULL,updated_at=? "
                    "WHERE id=?", (self.kg.now(), w["id"]))
                self._decision("lease_expired", object_type="work_item",
                               object_id=w["id"], claimer=w["claimer"])
        self.kg.db.commit()

    def _split_bundled(self):
        for o in self.kg.db.execute(
                "SELECT * FROM observations WHERE status='active' "
                "AND parent_id IS NULL AND split_state IS NULL "
                "ORDER BY created_at,id").fetchall():
            if self._eligible_ids is not None and \
                    o["id"] not in self._eligible_ids:
                continue
            if kgmod.obviously_atomic(o["text"]):
                self.splitter_prefiltered += 1
                self.kg.db.execute(
                    "UPDATE observations SET split_state='atomic' WHERE id=?",
                    (o["id"],))
                continue
            try:
                self.splitter_calls += 1
                res = self.judge.split_claims(o["text"])
            except ModelUnavailable as e:
                self.model_status = "degraded"
                self._circuit_open = True
                self.pending.append({"kind": "split", "a": o["id"],
                                     "reason": f"model unavailable: {e}"})
                break
            claims = kgmod.validate_claims(o["text"], res.get("claims") or [])
            if claims is None or len(claims) <= 1:
                attempts = int(o["split_attempts"] or 0) + 1
                # A valid one-claim answer is a verdict, not a failure:
                # mark atomic now so no-change sweeps stay free.  Only
                # invalid/parse-failure output gets bounded retries.
                state = "atomic" if claims is not None or attempts >= 2 else None
                self.kg.db.execute(
                    "UPDATE observations SET split_attempts=?,split_state=? "
                    "WHERE id=?", (attempts, state, o["id"]))
                if state is None:
                    self.pending.append({"kind": "split", "a": o["id"],
                                         "reason": "splitter output invalid"})
                continue
            self.kg.db.execute(
                "UPDATE observations SET status='split',split_state='split',"
                "valid_until=? WHERE id=?", (self.kg.now(), o["id"]))
            for i, claim in enumerate(claims, 1):
                cid = f"{o['id']}#c{i}"
                if self.kg.db.execute(
                        "SELECT id FROM observations WHERE id=?",
                        (cid,)).fetchone():
                    continue
                self.kg.db.execute(
                    "INSERT INTO observations(id,text,author,author_kind,"
                    "provenance,entity_id,secondary_entity_ids_json,embedding,"
                    "embedding_model,canonical_id,status,created_at,valid_from,"
                    "parent_id,split_state,disputed_with_json) "
                    "VALUES(?,?,?,?,?,?,?,?,?,NULL,'active',?,?,?,'atomic','[]')",
                    (cid, claim, o["author"], o["author_kind"],
                     o["provenance"], o["entity_id"],
                     o["secondary_entity_ids_json"],
                     self.kg._embed(claim), self.kg.embedder.name,
                     o["created_at"], o["valid_from"], o["id"]))
            self._decision("split_observation", object_id=o["id"],
                           children=len(claims))
        self.kg.db.commit()

    def _lifecycle(self):
        # Reintroduction / stale suppression by source date vs removal.
        for e in self.kg.db.execute(
                "SELECT * FROM entities WHERE canonical_id IS NULL").fetchall():
            obs = [o for o in self.kg.observations_about(e["id"])
                   if o["status"] == "active"]
            if e["lifecycle_state"] == "removed":
                removed_date = (e["removed_at"] or "")[:10]
                for o in obs:
                    sd = _source_date(o)
                    text = o["text"].lower()
                    if sd > removed_date and re.search(
                            r"reintroduced|exists again|back again|brought .* back|reads again|"
                            r"dead code again|deprecated again", text):
                        self.kg.mark_entity_reintroduced(
                            e["id"], at=o["created_at"],
                            evidence_obs_id=o["id"])
                        self._decision("entity_reintroduced",
                                       object_type="entity",
                                       object_id=e["id"], evidence=o["id"])
                        break
                if self.kg.entity_state(e["id"])["state"] == "removed":
                    for o in obs:
                        if _source_date(o) <= removed_date and \
                                "no longer exists" not in o["text"].lower():
                            self.kg.db.execute(
                                "UPDATE observations SET status='stale',"
                                "valid_until=? WHERE id=?",
                                (self.kg.now(), o["id"]))
                            self._decision("stale_suppressed",
                                           object_id=o["id"],
                                           entity_id=e["id"])
                    self.kg.db.commit()

    def _link_unlinked(self):
        entities = [dict(r) for r in self.kg.db.execute(
            "SELECT * FROM entities WHERE canonical_id IS NULL")]
        floor = 0.6 if "bge" in self.kg.embedder.name.lower() else 0.35
        import numpy as np
        for o in self.kg.db.execute(
                "SELECT * FROM observations WHERE status='active' "
                "AND entity_id IS NULL ORDER BY created_at,id").fetchall():
            text_low = o["text"].lower()
            exact = []
            suffix_counts = {}
            for e in entities:
                suffix = (e["name"] or "").split(".")[-1].lower()
                suffix_counts[suffix] = suffix_counts.get(suffix, 0) + 1
            for e in entities:
                names = [e["name"]] + _json_loads(e["aliases_json"], [])
                suffix = (e["name"] or "").split(".")[-1]
                if suffix_counts.get(suffix.lower()) == 1:
                    names.append(suffix)
                for name in names:
                    if name and len(name) >= 4 and re.search(
                            r"(?<![a-z0-9_])" + re.escape(name.lower()) +
                            r"(?![a-z0-9_])", text_low):
                        exact.append((len(name), e))
            if exact:
                e = sorted(exact, key=lambda x: -x[0])[0][1]
                self.kg.db.execute(
                    "UPDATE observations SET entity_id=? WHERE id=?",
                    (e["id"], o["id"]))
                self._decision("linked_exact", object_id=o["id"],
                               entity_id=e["id"])
                continue
            if not o["embedding"] or not entities:
                continue
            ovec = kgmod.blob_to_vec(o["embedding"])
            cands = []
            for e in entities:
                if e["embedding"]:
                    sim = float(kgmod.blob_to_vec(e["embedding"]) @ ovec)
                    cands.append((sim, e))
            for sim, e in sorted(cands, key=lambda x: -x[0])[:3]:
                if sim < floor:
                    continue
                v = self._classify(
                    "entity_link", o["id"], e["id"], o["text"],
                    f"{e['kind']}: {e['name']}. {e['description']}")
                if v is None:
                    break
                if v.get("verdict") == "link":
                    self.kg.db.execute(
                        "UPDATE observations SET entity_id=? WHERE id=?",
                        (e["id"], o["id"]))
                    self._decision("linked_fuzzy", object_id=o["id"],
                                   entity_id=e["id"], similarity=round(sim, 3),
                                   confidence=v.get("confidence"))
                    break
                if (v.get("confidence") or 0) >= 0.85:
                    break
        self.kg.db.commit()

    def _canonical_direction(self, a, b):
        def score(e):
            s = 0
            if e["structured_id"]:
                s += 100
            if e["source"] and e["source"].startswith("structured-sync"):
                s += 50
            desc = (e["description"] or "").lower()
            if any(w in desc for w in ("pre-rename", "historical",
                                       "formerly", "old name")):
                s -= 20
            dates = [_source_date(o) for o in
                     self.kg.observations_about(e["id"])]
            if dates:
                # Later evidence wins rename direction; scale by year.
                s += int(max(dates)[:4]) - 2000
            s += len([o for o in self.kg.observations_about(e["id"])
                      if o["status"] == "active"])
            return s
        return (a, b) if score(a) >= score(b) else (b, a)

    def _merge_entities(self):
        entities = [dict(r) for r in self.kg.db.execute(
            "SELECT * FROM entities WHERE canonical_id IS NULL ORDER BY id")]
        for i, a in enumerate(entities):
            if self.kg.canonical_entity_id(a["id"]) != a["id"]:
                continue
            for b in entities[i + 1:]:
                if a["kind"] != b["kind"]:
                    continue
                if self.kg.canonical_entity_id(b["id"]) != b["id"]:
                    continue
                if not kgmod._entity_alias_plausible(a, b):
                    continue
                v = self._classify(
                    "entity", a["id"], b["id"],
                    f"{a['kind']}: {a['name']}. {a['description']}",
                    f"{b['kind']}: {b['name']}. {b['description']}")
                if v is None:
                    return
                if v.get("verdict") not in ("duplicate", "same_as"):
                    continue
                canon, loser = self._canonical_direction(a, b)
                aliases = _json_loads(canon["aliases_json"], [])
                for alias in [loser["name"], loser["id"]] + _json_loads(
                        loser["aliases_json"], []):
                    if alias not in aliases and alias != canon["name"]:
                        aliases.append(alias)
                self.kg.db.execute(
                    "UPDATE entities SET canonical_id=?,updated_at=? WHERE id=?",
                    (canon["id"], self.kg.now(), loser["id"]))
                self.kg.db.execute(
                    "UPDATE entities SET aliases_json=?,updated_at=? WHERE id=?",
                    (json.dumps(aliases), self.kg.now(), canon["id"]))
                self.kg.db.execute(
                    "UPDATE work_items SET entity_id=? WHERE entity_id=?",
                    (canon["id"], loser["id"]))
                self._decision("entity_merged", object_type="entity",
                               object_id=loser["id"], canonical_id=canon["id"],
                               confidence=v.get("confidence"))
                self.kg.db.commit()
                if loser["id"] == a["id"]:
                    break

    def _judge_observations(self):
        import numpy as np
        obs = [dict(r) for r in self.kg.db.execute(
            "SELECT * FROM observations WHERE status='active' "
            "ORDER BY created_at,id")]
        floor = 0.6 if "bge" in self.kg.embedder.name.lower() else 0.35
        pairs = []
        def _eligible(o):
            if self._eligible_ids is None:
                return True
            return (o["id"] in self._eligible_ids or
                    (o["parent_id"] and o["parent_id"] in self._eligible_ids) or
                    o["cluster_id"] is not None)
        for i, a in enumerate(obs):
            for b in obs[i + 1:]:
                if not (_eligible(a) and _eligible(b)):
                    continue
                if self._eligible_ids is not None and \
                        a["cluster_id"] is not None and \
                        b["cluster_id"] is not None:
                    continue  # both already clustered: no reprocessing
                if a["parent_id"] and a["parent_id"] == b["parent_id"]:
                    continue
                ea = {self.kg.canonical_entity_id(x) for x in
                      [a["entity_id"]] + _json_loads(
                          a["secondary_entity_ids_json"], []) if x}
                eb = {self.kg.canonical_entity_id(x) for x in
                      [b["entity_id"]] + _json_loads(
                          b["secondary_entity_ids_json"], []) if x}
                sim = float(kgmod.blob_to_vec(a["embedding"]) @
                            kgmod.blob_to_vec(b["embedding"])) \
                    if a["embedding"] and b["embedding"] else 0.0
                # Arbitrary observations may be unlinked or linked to
                # different entities; entity fields are metadata, not
                # the equivalence mechanism.  Cross-entity pairs are
                # judged only at high similarity (scope/identity is
                # then the judge's call, false-split biased).
                cross_floor = 0.85 if "bge" in self.kg.embedder.name.lower() \
                    else 0.55
                if (not ea or not eb or not (ea & eb)) and \
                        sim < cross_floor:
                    self.skipped_inactive_pairs += 1
                    continue
                exact = _norm_text(a["text"]) == _norm_text(b["text"])
                # Material normative-vs-removal pairs are judged even
                # below the similarity floor: opposite recommendations
                # are exactly the pairs embeddings can rank poorly.
                def _removal_claim(t):
                    return bool(re.search(
                        r"deprecat|remove|delete|drop|dead code", t.lower()))
                material = (
                    (_is_normative(a["text"]) and _removal_claim(b["text"]))
                    or (_is_normative(b["text"]) and _removal_claim(a["text"])))
                if exact or sim >= floor or material:
                    pairs.append((1.0 if exact else max(sim, 0.99 if material else sim), a, b, exact))
        # Highest similarity first; cap neighbors per observation to
        # keep judge volume O(n*k) in dense clusters.
        pairs.sort(key=lambda x: -x[0])
        degree = {}
        for sim, a, b, exact in pairs:
            # Refresh status: earlier verdicts may have merged one side.
            ra = self.kg.db.execute(
                "SELECT status,canonical_id FROM observations WHERE id=?",
                (a["id"],)).fetchone()
            rb = self.kg.db.execute(
                "SELECT status,canonical_id FROM observations WHERE id=?",
                (b["id"],)).fetchone()
            if not ra or not rb or ra["status"] != "active" or \
                    rb["status"] != "active":
                self.skipped_inactive_pairs += 1
                continue
            if degree.get(a["id"], 0) >= 4 or degree.get(b["id"], 0) >= 4:
                continue
            degree[a["id"]] = degree.get(a["id"], 0) + 1
            degree[b["id"]] = degree.get(b["id"], 0) + 1
            if exact and _is_normative(a["text"]) == _is_normative(b["text"]):
                self.deterministic_verdicts += 1
                v = {"verdict": "duplicate", "confidence": 1.0,
                     "blocks_work": False, "reason": "exact normalized"}
                self.judged_pairs.append(
                    ("observation", a["id"], b["id"], "duplicate", True))
            else:
                v = self._classify("observation", a["id"], b["id"],
                                   a["text"], b["text"])
                if v is None:
                    continue
            verdict = v.get("verdict")
            # Temporal guard: a later state change (migrated, zero
            # readers, removed, reintroduced) superseding an earlier
            # state description is not a contradiction and not a
            # duplicate, whatever the judge says.  Opposite normative
            # recommendations still contradict.
            def _state_change(t):
                return bool(re.search(
                    r"migrat|zero readers|no longer|removed|reintroduced|"
                    r"brought .* back", t.lower()))
            if verdict in ("contradicts", "duplicate") and \
                    _source_date(a) != _source_date(b):
                later, earlier = (a, b) if _source_date(a) > \
                    _source_date(b) else (b, a)
                earlier_keep = _is_normative(earlier["text"]) and \
                    re.search(r"keep|kept|retain|do not remove|permanent",
                              earlier["text"].lower())
                if _state_change(later["text"]) and \
                        not _is_normative(later["text"]) and \
                        not earlier_keep:
                    self._decision("temporal_supersession",
                                   object_id=later["id"],
                                   other_id=earlier["id"],
                                   judge_verdict=verdict)
                    verdict = "related"
            # Bias false splits over false merges (2026-12-29):
            # a low-confidence duplicate verdict keeps both claims.
            if verdict == "duplicate" and not exact and \
                    (v.get("confidence") or 0) < 0.8:
                self._decision("duplicate_rejected_low_confidence",
                               object_id=a["id"], other_id=b["id"],
                               confidence=v.get("confidence"))
                verdict = "related"
            if verdict == "duplicate":
                if _is_normative(a["text"]) != _is_normative(b["text"]):
                    continue  # normative vs factual: related, never merge
                # Earlier source is canonical; ties keep first seen.
                canon, loser = (a, b) if _source_date(a) <= _source_date(b) \
                    else (b, a)
                self.kg.db.execute(
                    "UPDATE observations SET status='duplicate',"
                    "canonical_id=?,valid_until=? WHERE id=?",
                    (canon["id"], self.kg.now(), loser["id"]))
                self._decision("observation_duplicate", object_id=loser["id"],
                               canonical_id=canon["id"],
                               confidence=v.get("confidence"))
            elif verdict == "contradicts":
                blocks = bool(v.get("blocks_work", True))
                for x, y in ((a, b), (b, a)):
                    r = self.kg.db.execute(
                        "SELECT disputed_with_json FROM observations "
                        "WHERE id=?", (x["id"],)).fetchone()
                    disputes = _json_loads(r[0], [])
                    if not any(d.get("id") == y["id"] and
                               not d.get("resolved_at") for d in disputes):
                        disputes.append(
                            {"id": y["id"], "blocks_work": blocks,
                             "confidence": v.get("confidence"),
                             "reason": v.get("reason", "")})
                        self.kg.db.execute(
                            "UPDATE observations SET disputed_with_json=? "
                            "WHERE id=?", (json.dumps(disputes), x["id"]))
                        if x["id"] < y["id"]:
                            self._decision(
                                "contradiction", object_id=x["id"],
                                other_id=y["id"], blocks_work=blocks,
                                confidence=v.get("confidence"))
            self.kg.db.commit()

    # -- work derivation -----------------------------------------------------
    def _active_obs(self, entity_id):
        return [o for o in self.kg.observations_about(entity_id)
                if o["status"] == "active"]

    def _reader_blockers(self, entity_id, obs):
        """Reader claims not superseded by a later migration claim."""
        migrated_dates = [_source_date(o) for o in obs if re.search(
            r"migrated|no longer reads|zero readers|exports? .*migrat",
            o["text"].lower())]
        blockers = []
        for o in obs:
            t = o["text"].lower()
            if re.search(r"still reads|still read|reads again|reads .* for|reads .* again|exports .*|"
                         r"caches .* nightly|only reader|nightly export", t):
                if migrated_dates and max(migrated_dates) >= _source_date(o) \
                        and "migrated" not in t:
                    continue
                if "migrated" in t or "no longer" in t:
                    continue
                blockers.append(o)
        return blockers

    def _material_disputes(self, obs):
        ids = {o["id"] for o in obs}
        out = []
        for o in obs:
            for d in _json_loads(o["disputed_with_json"], []):
                if d.get("blocks_work", True) and not d.get("resolved_at") \
                        and d.get("id") in ids:
                    out.append(d["id"])
        return sorted(set(out))

    def _derive_work(self):
        proposals = []
        for e in self.kg.db.execute(
                "SELECT * FROM entities WHERE canonical_id IS NULL").fetchall():
            e = dict(e)
            if e["lifecycle_state"] == "removed":
                continue
            obs = self._active_obs(e["id"])
            if not obs:
                continue
            text = " ".join(o["text"].lower() for o in obs)
            justified = tuple(
                o["id"] for o in obs
                if "no longer exists" not in o["text"].lower()
                and "migrated" not in o["text"].lower()
                and "zero readers" not in o["text"].lower()
                and not _is_normative(o["text"]))
            scoped = "in the assigned files" in text
            # Includes the maintainer's realistic shape (2026-12-29): "nothing
            # appears to be reading legacy_status_code; we may be able
            # to delete it" is itself a candidate-work signal.
            removal_signal = (
                _non_negated_deprecated(text)
                or "dead code" in text or "no callers" in text
                or "nothing imports" in text or "unused" in text
                or "should be removed" in text or "should be deleted" in text
                or re.search(r"nothing (appears to be )?(reading|reads)|"
                             r"no (one|readers|consumers)|zero readers|"
                             r"may be able to (delete|remove)|"
                             r"appears? (unused|dead)", text))
            if removal_signal and e["kind"] in (
                    "field", "knob", "class", "method", "module",
                    "dependency", "function"):
                if scoped and "no callers" not in text:
                    proposals.append(self.kg.propose_work_deduped(
                        f"work:lite-investigate-{e['id']}", "investigation",
                        f"Investigate scoped absence evidence for {e['name']}",
                        entity_id=e["id"], created_by="consolidator:rules",
                        status="ready", justified_by=justified,
                        description="Evidence is scoped; verify globally "
                                    "before removal.", judge=self.judge))
                else:
                    type_ = {"field": "field-removal", "knob": "flag-removal"}.get(
                        e["kind"], "entity-removal")
                    blockers = self._reader_blockers(e["id"], obs)
                    pre = []
                    status = "ready"
                    if blockers and e["kind"] == "field":
                        status = "blocked"
                        pre = [{"kind": "observation_condition",
                                "condition": "consuming service migration",
                                "entity_id": e["id"],
                                "satisfied_by_keywords": [
                                    "migrated", "zero readers",
                                    "no longer reads", "resolved"]}]
                    gen = int(e["generation"] or 1)
                    wid = f"work:lite-remove-{e['id']}" + \
                        (f"-g{gen}" if gen > 1 else "")
                    proposals.append(self.kg.propose_work_deduped(
                        wid, type_, f"Remove {e['name']}",
                        entity_id=e["id"], created_by="consolidator:rules",
                        preconditions=pre, status=status,
                        justified_by=justified,
                        description="Derived from active maintenance claims.",
                        judge=self.judge))
                    if blockers and e["kind"] == "field":
                        proposals.append(self.kg.propose_work_deduped(
                            f"work:lite-migrate-{e['id']}" +
                            (f"-g{gen}" if gen > 1 else ""),
                            "migration",
                            f"Migrate readers off {e['name']}",
                            entity_id=e["id"],
                            created_by="consolidator:rules", status="ready",
                            justified_by=tuple(o["id"] for o in blockers),
                            description="Reader migration prerequisite.",
                            judge=self.judge))
            if "duplicat" in text and ("utility" in text or "logic" in text
                                       or "copied" in text):
                proposals.append(self.kg.propose_work_deduped(
                    f"work:lite-dedupe-{e['id']}", "cleanup",
                    f"Deduplicate {e['name']}", entity_id=e["id"],
                    created_by="consolidator:rules", status="ready",
                    justified_by=justified, judge=self.judge))
        return proposals

    def _model_proposals(self):
        """One proposal call per dirty signal-bearing entity."""
        if self.ask is None:
            return []
        try:
            import miner as minermod
        except ImportError:
            from . import miner as minermod
        out = []
        for e in self.kg.db.execute(
                "SELECT * FROM entities WHERE canonical_id IS NULL").fetchall():
            e = dict(e)
            if e["lifecycle_state"] == "removed":
                continue
            obs = self._active_obs(e["id"])
            if not obs:
                continue
            # Arbitrary-observation-first (2026-12-29): no
            # keyword/structured-signal gate on candidate generation.
            # Threshold is stigmergic, not lexical: a dirty entity
            # with live observations and no open candidate gets one
            # proposal call; while a candidate is open, new traces
            # reinforce its cluster instead of paying to rediscover
            # it.  Dirty hash makes repeats free.  Deterministic
            # derivation is a fallback, not the gate.
            if self.kg.db.execute(
                    "SELECT id FROM work_items WHERE entity_id=? AND "
                    "status IN ('proposed','ready','blocked','claimed')",
                    (e["id"],)).fetchone():
                continue
            obs_hash = hashlib.sha256(
                ("|".join(sorted(o["id"] + o["text"] for o in obs)) +
                 f"|g{e['generation']}").encode()).hexdigest()[:16]
            state = self.kg.db.execute(
                "SELECT obs_hash FROM consolidation_state WHERE entity_id=?",
                (e["id"],)).fetchone()
            if state and state[0] == obs_hash:
                continue
            entity = dict(e)
            entity["aliases"] = _json_loads(e["aliases_json"], [])
            miner = minermod.LocalModelMiner(self.ask)
            try:
                self.proposal_calls += 1
                raw_proposals = miner.propose(entity, obs)
            except ModelUnavailable as exc:
                self.model_status = "degraded"
                self.pending.append({"kind": "proposal", "a": e["id"],
                                     "reason": f"model unavailable: {exc}"})
                continue
            deferred = False
            gen = int(e["generation"] or 1)
            for p in raw_proposals:
                slug = re.sub(r"[^a-z0-9]+", "-",
                              p["title"].lower()).strip("-")[:60]
                wid = f"work:lite-mined-{slug}" + (f"-g{gen}" if gen > 1 else "")
                blocked_reason = str(p.get("blocked_reason") or "")
                pre, status = [], "ready"
                if blocked_reason and not any(
                        w in blocked_reason.lower() for w in
                        ("contradict", "disagree", "disputed")):
                    pre = [{"kind": "observation_condition",
                            "condition": blocked_reason,
                            "entity_id": e["id"],
                            "satisfied_by_keywords": [
                                "migrated", "zero readers",
                                "no longer reads", "resolved"]}]
                    status = "blocked"
                justified = tuple(
                    o["id"] for o in obs
                    if "no longer exists" not in o["text"].lower()
                    and "migrated" not in o["text"].lower()
                    and "zero readers" not in o["text"].lower()
                    and "no longer reads" not in o["text"].lower())
                res = self.kg.propose_work_deduped(
                    wid, p.get("type", "cleanup"), p["title"],
                    entity_id=e["id"],
                    created_by=f"consolidator:{self.proposer_name}",
                    preconditions=pre, status=status,
                    justified_by=justified,
                    description=p.get("description", ""), judge=self.judge)
                if res.get("action") == "deferred_model_unavailable":
                    deferred = True
                    self.pending.append({"kind": "work_dedup", "a": wid,
                                         "reason": res.get("skipped", "")})
                out.append({"entity": e["id"], **res})
            if not deferred:
                self.kg.db.execute(
                    "INSERT INTO consolidation_state(entity_id,obs_hash,"
                    "generation,last_run) VALUES(?,?,?,?) "
                    "ON CONFLICT(entity_id) DO UPDATE SET "
                    "obs_hash=excluded.obs_hash,generation=excluded.generation,"
                    "last_run=excluded.last_run",
                    (e["id"], obs_hash, gen, self.run_id))
                self.kg.db.commit()
        return out

    def _recompute_work(self):
        # Contradiction after dispatch: signal recall/update to the
        # external workflow; never silently unclaim dispatched work.
        for w in self.kg.db.execute(
                "SELECT * FROM work_items WHERE status='claimed' "
                "AND recall_requested_at IS NULL").fetchall():
            if not w["entity_id"]:
                continue
            canon = self.kg.canonical_entity_id(w["entity_id"])
            obs = self._active_obs(canon)
            blockers = []
            if (w["type"] or "").endswith("removal"):
                blockers = sorted(set(self._material_disputes(obs) + [
                    o["id"] for o in obs if _is_normative(o["text"])
                    and re.search(r"keep|kept|retain|do not remove|not be removed|"
                                  r"permanent", o["text"].lower())]))
            if blockers:
                reason = ("material contradiction after dispatch: "
                          + ", ".join(blockers))
                self.kg.db.execute(
                    "UPDATE work_items SET recall_requested_at=?,"
                    "recall_reason=?,blocked_by_json=?,updated_at=? "
                    "WHERE id=?",
                    (self.kg.now(), reason, json.dumps(blockers),
                     self.kg.now(), w["id"]))
                self.kg._event("consolidator", "work_item", w["id"],
                               "recall_requested",
                               {"reason": reason,
                                "dispatched_to": w["dispatched_to"]})
                self._decision("recall_requested", object_type="work_item",
                               object_id=w["id"], reason=reason,
                               blocked_by=blockers)
        self.kg.db.commit()
        for w in self.kg.db.execute(
                "SELECT * FROM work_items WHERE status IN "
                "('proposed','ready','blocked')").fetchall():
            w = dict(w)
            if not w["entity_id"]:
                continue
            canon = self.kg.canonical_entity_id(w["entity_id"])
            obs = self._active_obs(canon)
            pre = _json_loads(w["preconditions"], [])
            blockers = []
            reasons = []
            # Material contradictions block removal work only; migration
            # and investigation prerequisites stay actionable.
            if (w["type"] or "").endswith("removal"):
                disputes = self._material_disputes(obs)
                # Textual keep guard if judge missed the contradiction.
                keep = [o["id"] for o in obs if _is_normative(o["text"])
                        and re.search(r"keep|kept|retain|do not remove|not be removed|"
                                      r"permanent", o["text"].lower())]
                # A permanent registry claim is handled by sync abandon;
                # here keep claims block removal until resolved.
                blockers = sorted(set(disputes + keep))
                if blockers:
                    reasons.append("material contradiction / keep claim")
            for p in pre:
                if p.get("kind") == "not_before":
                    if self.today < p.get("date", ""):
                        reasons.append(f"not before {p.get('date')}")
                elif p.get("kind") == "observation_condition":
                    keywords = p.get("satisfied_by_keywords") or []
                    satisfied = False
                    for o in obs:
                        if o["id"] in _json_loads(
                                w["justified_by_json"], []) and not \
                                re.search(r"migrat|zero readers|"
                                          r"no longer reads",
                                          o["text"].lower()):
                            continue
                        if _source_date(o) < (w["created_at"] or "")[:10]:
                            continue
                        t = o["text"].lower()
                        if re.search(r"\b(will|should|must|once|after)\b", t) \
                                and "migrated" not in t:
                            continue
                        if any(k in t for k in keywords):
                            satisfied = True
                            break
                    # Reader evidence is stronger than keyword absence:
                    # if readers remain, condition is not satisfied.
                    if self._reader_blockers(canon, obs) and \
                            "migration" in (p.get("condition") or ""):
                        satisfied = False
                    if not satisfied:
                        reasons.append(p.get("condition") or
                                       "observation condition")
            if w["type"] == "migration":
                migrated = [o for o in obs if re.search(
                    r"migrated|zero readers|no longer reads",
                    o["text"].lower())]
                if migrated and not self._reader_blockers(canon, obs):
                    self.kg.db.execute(
                        "UPDATE work_items SET status='done',"
                        "resolution_obs_id=?,blocked_by_json='[]',"
                        "updated_at=? WHERE id=?",
                        (migrated[-1]["id"], self.kg.now(), w["id"]))
                    self._decision("migration_satisfied",
                                   object_type="work_item",
                                   object_id=w["id"],
                                   evidence=migrated[-1]["id"])
                    continue
                reasons = [r for r in reasons
                           if "contradiction" not in r]
                blockers = []
            new_status = "blocked" if reasons else "ready"
            # Degraded mode: do not promote work while semantic
            # consolidation is pending; deterministic demotion is safe.
            if self.pending and w["status"] == "blocked" and \
                    new_status == "ready":
                new_status = "blocked"
                reasons.append("consolidation pending (model degraded)")
            if blockers:
                contra_pre = {"kind": "contradiction",
                              "blocked_by": blockers}
                pre = [p for p in pre if p.get("kind") != "contradiction"]
                pre.append(contra_pre)
            else:
                pre = [p for p in pre if p.get("kind") != "contradiction"]
            if new_status != w["status"] or \
                    blockers != _json_loads(w["blocked_by_json"], []) or \
                    pre != _json_loads(w["preconditions"], []):
                self.kg.db.execute(
                    "UPDATE work_items SET status=?,blocked_by_json=?,"
                    "preconditions=?,updated_at=? WHERE id=?",
                    (new_status, json.dumps(blockers), json.dumps(pre),
                     self.kg.now(), w["id"]))
                self._decision("work_status", object_type="work_item",
                               object_id=w["id"], **{"from": w["status"],
                                                     "to": new_status,
                                                     "reasons": reasons,
                                                     "blocked_by": blockers})
        self.kg.db.commit()

    def _model_calls_so_far(self):
        return self.judge_calls + self.splitter_calls + self.proposal_calls

    def _budget_exhausted(self):
        return (self.model_call_budget is not None and
                self._model_calls_so_far() >= self.model_call_budget)

    def run(self):
        if self.max_unclustered is not None:
            rows = [r[0] for r in self.kg.db.execute(
                "SELECT id FROM observations WHERE status='active' "
                "AND cluster_id IS NULL ORDER BY created_at,id")]
            self._eligible_ids = set(rows[:self.max_unclustered])
            self.deferred_unclustered = max(
                0, len(rows) - self.max_unclustered)
        try:
            self.judge.start()
        except ModelUnavailable as e:
            self.model_status = "degraded"
            self._circuit_open = True
            self.pending.append({"kind": "startup",
                                 "reason": f"model unavailable: {e}"})
        try:
            self._expire_leases()
            self._split_bundled()
            self._lifecycle()
            self._link_unlinked()
            self._merge_entities()
            self._judge_observations()
            _only = None
            if self._eligible_ids is not None:
                _only = set(self._eligible_ids)
                for _oid in list(_only):
                    _only.update(self.kg.observation_family(_oid))
            self.kg.ensure_clusters(only_observation_ids=_only)
            proposals = self._derive_work()
            proposals += self._model_proposals()
            self.kg.ensure_clusters(only_observation_ids=_only)
            self._recompute_work()
        finally:
            try:
                self.judge.close()
            except Exception:
                pass
        verdict_counts = {}
        for _, _, _, verdict, _ in self.judged_pairs:
            verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1
        summary = {
            "run_id": self.run_id, "today": self.today,
            "decisions": self.decisions,
            "judge_calls": self.judge_calls,
            "splitter_calls": self.splitter_calls,
            "proposal_calls": self.proposal_calls,
            "model_calls": self.judge_calls + self.splitter_calls +
                           self.proposal_calls,
            "cache_hits": self.cache_hits,
            "deterministic_verdicts": self.deterministic_verdicts,
            "skipped_inactive_pairs": self.skipped_inactive_pairs,
            "splitter_prefiltered": self.splitter_prefiltered,
            "verdict_counts": verdict_counts,
            "model_status": self.model_status,
            "pending_model_operations": len(self.pending),
            "deferred_unclustered": self.deferred_unclustered,
            "budget_exhausted": self._budget_exhausted(),
            "pending": self.pending,
            "proposals": proposals,
        }
        self.kg._event("consolidator", "consolidation", self.run_id,
                       "completed",
                       {"judge_calls": self.judge_calls,
                        "splitter_calls": self.splitter_calls,
                        "proposal_calls": self.proposal_calls,
                        "decisions": len(self.decisions),
                        "model_status": self.model_status,
                        "pending": len(self.pending)})
        self.kg.db.commit()
        return summary


# Harness compatibility: one consolidator, no triage/miner stages.
Sweep = Consolidator


def triage(kg, classifier=None):
    return []


def mine(kg, miner=None, judge=None):
    return []
