#!/usr/bin/env python3
"""Durable Ceres Lite core.

Storage is deliberately small: observations (immutable independent
traces), clusters (durable signal identity), dispatches (one record
per workflow epoch), consolidation_operations (batch receipts),
and events (append-only audit history).

There are no entities, graph edges, candidate-work derivation rules,
or fixed consolidation pipeline.  The agentic consolidator chooses
grouping and dispatch/defer; this module enforces identity,
eligibility, cooldowns, receipts, and recovery state.  A generic
workflow system owns investigation, certification, execution, and
rollout.

Observer independence is a core invariant: observation writers get
no feedback about other observations and there is no pre-write
search.  Consolidators, workflow investigators, and observability
tooling use the read API.
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

try:
    from .embeddings import (blob_to_vec, check_word_cap, cosine,
                             get_embedder, vec_to_blob)
except ImportError:  # direct module import in tests/tools
    from embeddings import (blob_to_vec, check_word_cap, cosine,
                            get_embedder, vec_to_blob)

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations(
  id TEXT PRIMARY KEY, text TEXT NOT NULL, author TEXT NOT NULL,
  author_kind TEXT NOT NULL DEFAULT 'agent',
  provenance_json TEXT NOT NULL DEFAULT '{}',
  embedding BLOB, embedding_model TEXT,
  status TEXT NOT NULL DEFAULT 'active', cluster_id TEXT,
  repository TEXT, revision TEXT, path TEXT, location_kind TEXT,
  line_range TEXT, symbol TEXT, task_context TEXT,
  external_namespace TEXT, external_link_id TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(external_namespace, external_link_id));
CREATE TABLE IF NOT EXISTS clusters(
  id TEXT PRIMARY KEY, guid TEXT NOT NULL UNIQUE,
  representative_text TEXT NOT NULL, embedding BLOB,
  embedding_model TEXT,
  reinforcement INTEGER NOT NULL DEFAULT 1,
  distinct_authors INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'open',
  decision_state TEXT NOT NULL DEFAULT 'awaiting',
  decision_evidence_hash TEXT, decision_pending_since TEXT,
  dispatch_decision TEXT, dispatch_decision_reason TEXT,
  dispatch_decided_at TEXT, dispatch_id TEXT,
  workflow_id TEXT, workflow_state TEXT, disposition TEXT,
  dispatch_epoch INTEGER NOT NULL DEFAULT 0, idempotency_key TEXT,
  dispatch_reserved_epoch INTEGER, dispatch_reserved_key TEXT,
  dispatch_reserved_at TEXT, cooldown_until TEXT, expires_at TEXT,
  next_review_at TEXT, outcome_at TEXT, outcome_reason TEXT,
  drop_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS dispatches(
  id TEXT PRIMARY KEY, cluster_id TEXT NOT NULL,
  epoch INTEGER NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL, rationale TEXT,
  observation_ids_json TEXT NOT NULL DEFAULT '[]',
  workflow_id TEXT, workflow_state TEXT NOT NULL DEFAULT 'reserved',
  disposition TEXT, outcome_reason TEXT, next_review_at TEXT,
  reserved_at TEXT NOT NULL, dispatched_at TEXT, outcome_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(cluster_id, epoch));
CREATE TABLE IF NOT EXISTS consolidation_operations(
  op_id TEXT PRIMARY KEY, batch_id TEXT, op_index INTEGER,
  kind TEXT, payload_json TEXT, status TEXT, result_json TEXT,
  created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  actor TEXT, object_type TEXT, object_id TEXT, action TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS idx_observations_cluster
  ON observations(cluster_id);
CREATE INDEX IF NOT EXISTS idx_observations_unclustered
  ON observations(status, cluster_id, created_at, id);
CREATE INDEX IF NOT EXISTS idx_clusters_decision
  ON clusters(decision_state, status);
CREATE INDEX IF NOT EXISTS idx_dispatches_cluster
  ON dispatches(cluster_id, epoch);
"""


def _json_loads(raw, default):
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (ValueError, TypeError):
        return default


def _plus_days(iso_ts, days):
    return (datetime.fromisoformat(str(iso_ts).replace("Z", "+00:00"))
            + timedelta(days=days)).isoformat(timespec="seconds")


class LiteStore:
    """SQLite-backed durable state for Ceres Lite."""

    # Simple TTL/cooldown decay; reference defaults, not tuned values.
    DECAY_PARAMS = {
        "cluster_ttl_days": 90,
        "dropped_cooldown_days": 30,
        "completed_retention_days": 90,
        "recurrence_new_observations": 2,
    }

    def __init__(self, db_path, embedder=None, now=None,
                 decay_params=None):
        self.decay = {**self.DECAY_PARAMS, **(decay_params or {})}
        self.embedder = embedder or get_embedder("hash")
        self._clock = now
        self.db = sqlite3.connect(db_path, timeout=30.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self.db.commit()
        models = {r[0] for r in self.db.execute(
            "SELECT DISTINCT embedding_model FROM observations "
            "WHERE embedding_model IS NOT NULL")}
        models |= {r[0] for r in self.db.execute(
            "SELECT DISTINCT embedding_model FROM clusters "
            "WHERE embedding_model IS NOT NULL")}
        foreign = models - {self.embedder.name}
        if foreign:
            raise ValueError(
                f"DB contains embeddings from {sorted(foreign)}, "
                f"configured embedder is {self.embedder.name!r}; "
                "refusing to mix embedding models")

    def close(self):
        self.db.close()

    def set_clock(self, ts):
        self._clock = ts

    def now(self):
        clock = self._clock
        if clock is None:
            return datetime.now(timezone.utc).isoformat(
                timespec="seconds")
        return clock() if callable(clock) else clock

    def _event(self, actor, object_type, object_id, action,
               detail=None):
        self.db.execute(
            "INSERT INTO events(ts,actor,object_type,object_id,"
            "action,detail_json) VALUES(?,?,?,?,?,?)",
            (self.now(), actor, object_type, object_id, action,
             json.dumps(detail or {})))

    def _embed(self, text):
        return vec_to_blob(self.embedder.encode([text])[0])

    # -- observation intake -------------------------------------------
    def observe(self, observation_id, text, author,
                author_kind="agent", provenance=None, created_at=None,
                location=None, external_namespace=None,
                external_link_id=None):
        """Write one independent observation.

        Location metadata is optional and ideally auto-captured:
        repository, revision, and path are the useful core;
        kind/line_range/symbol are extras.  The return value
        deliberately contains no hint about other observations.
        """
        check_word_cap(text, f"observation {observation_id}")
        if bool(external_namespace) != bool(external_link_id):
            raise ValueError(
                "external_namespace and external_link_id are "
                "both-or-neither")
        loc = dict(location or {})
        path = loc.get("path") or loc.get("file_path") or \
            loc.get("directory_path")
        kind = loc.get("kind") or loc.get("location_kind")
        if not kind:
            if loc.get("file_path"):
                kind = "file"
            elif loc.get("directory_path"):
                kind = "directory"
        line_range = loc.get("line_range")
        if isinstance(line_range, (list, tuple)):
            line_range = json.dumps(list(line_range))
        ts = created_at or self.now()
        embedding = vec_to_blob(self.embedder.encode([text])[0])
        # External identity is one durable unit: observation, its
        # dedicated cluster, and the assignment commit together.
        # BEGIN IMMEDIATE also serializes replay/repair of the same key.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if external_namespace:
                prior = self.observation_by_external_link(
                    external_namespace, external_link_id)
                if prior:
                    cluster_id = prior.get("cluster_id")
                    repaired = False
                    if not cluster_id:
                        # Legacy orphan from before atomic intake:
                        # repair on replay, never duplicate the trace.
                        cluster_id = self._create_linked_cluster(prior["id"])
                        repaired = True
                    self.db.commit()
                    return {"id": prior["id"],
                            "external_namespace": external_namespace,
                            "external_link_id": external_link_id,
                            "cluster_id": cluster_id,
                            "hint": None, "idempotent_replay": True,
                            "already_inserted": True,
                            "repaired_orphan": repaired}
            existing = self.db.execute(
                "SELECT text,author FROM observations WHERE id=?",
                (observation_id,)).fetchone()
            if existing:
                if existing["text"] == text and \
                        existing["author"] == author:
                    self.db.commit()
                    return {"id": observation_id, "hint": None,
                            "idempotent_replay": True}
                raise ValueError(
                    f"observation id {observation_id} already exists "
                    "with different text/author; observations are "
                    "immutable")
            self.db.execute(
                "INSERT INTO observations(id,text,author,author_kind,"
                "provenance_json,embedding,embedding_model,status,"
                "repository,revision,path,location_kind,line_range,"
                "symbol,task_context,external_namespace,"
                "external_link_id,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (observation_id, text, author, author_kind,
                 json.dumps(provenance or {}), embedding,
                 self.embedder.name, "active", loc.get("repository"),
                 loc.get("revision"), path, kind, line_range,
                 loc.get("symbol"), loc.get("task_context"),
                 external_namespace, external_link_id, ts))
            self._event(author, "observation", observation_id, "created", {
                "external_namespace": external_namespace,
                "external_link_id": external_link_id,
                "repository": loc.get("repository"),
                "revision": loc.get("revision"), "path": path})
            cluster_id = None
            if external_namespace:
                # Cluster of one by definition until independent
                # unlinked traces join it.
                cluster_id = self._create_linked_cluster(observation_id)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        if external_namespace:
            return {"id": observation_id,
                    "external_namespace": external_namespace,
                    "external_link_id": external_link_id,
                    "cluster_id": cluster_id, "hint": None,
                    "already_inserted": False}
        return {"id": observation_id, "hint": None}

    def _create_linked_cluster(self, observation_id):
        """Create/assign dedicated cluster inside caller transaction."""
        row = self.db.execute(
            "SELECT * FROM observations WHERE id=?",
            (observation_id,)).fetchone()
        if row["cluster_id"]:
            return row["cluster_id"]
        cluster_id = "cluster:" + str(uuid.uuid4())
        expires = _plus_days(row["created_at"],
                             self.decay["cluster_ttl_days"])
        self.db.execute(
            "INSERT INTO clusters(id,guid,representative_text,"
            "embedding,embedding_model,reinforcement,"
            "distinct_authors,status,decision_state,"
            "decision_pending_since,expires_at,created_at,updated_at) "
            "VALUES(?,?,?,?,?,1,1,'open','awaiting',?,?,?,?)",
            (cluster_id, str(uuid.uuid4()), row["text"],
             row["embedding"], row["embedding_model"], self.now(),
             expires, self.now(), self.now()))
        self.db.execute(
            "UPDATE observations SET cluster_id=? WHERE id=?",
            (cluster_id, observation_id))
        self._event("system", "cluster", cluster_id, "created", {
            "representative_observation": observation_id,
            "reason": "external-link cluster of one"})
        return cluster_id

    def expire_clusters(self):
        """Soft-expire unreinforced open/dropped clusters."""
        now = self.now()
        rows = self.db.execute(
            "SELECT id,status FROM clusters WHERE status IN "
            "('open','dropped') AND expires_at IS NOT NULL "
            "AND expires_at < ?", (now,)).fetchall()
        for row in rows:
            self.db.execute(
                "UPDATE clusters SET status='expired',updated_at=? "
                "WHERE id=?", (now, row["id"]))
            self._event("system", "cluster", row["id"], "expired",
                        {"prior_status": row["status"]})
        self.db.commit()
        return len(rows)

    # -- read API ------------------------------------------------------
    def get_cluster(self, cluster_id):
        row = self.db.execute(
            "SELECT * FROM clusters WHERE id=? OR guid=?",
            (cluster_id, cluster_id)).fetchone()
        if not row:
            return None
        out = dict(row)
        out.pop("embedding", None)
        out["observations"] = self.list_observations(
            cluster_id=row["id"])
        return out

    def list_clusters(self, status=None, updated_since=None,
                      workflow_state=None, limit=100):
        query = "SELECT * FROM clusters WHERE 1=1"
        args = []
        if status:
            query += " AND status=?"
            args.append(status)
        if workflow_state:
            query += " AND workflow_state=?"
            args.append(workflow_state)
        if updated_since:
            query += " AND updated_at>=?"
            args.append(updated_since)
        query += " ORDER BY updated_at DESC,id LIMIT ?"
        args.append(limit)
        out = []
        for row in self.db.execute(query, args):
            item = dict(row)
            item.pop("embedding", None)
            out.append(item)
        return out

    def get_observation(self, observation_id):
        row = self.db.execute(
            "SELECT * FROM observations WHERE id=?",
            (observation_id,)).fetchone()
        if not row:
            return None
        out = dict(row)
        out.pop("embedding", None)
        out["provenance"] = _json_loads(out.pop("provenance_json"), {})
        return out

    def list_observations(self, cluster_id=None, status=None,
                          author=None, since=None,
                          external_namespace=None,
                          external_link_id=None, limit=200):
        query = "SELECT * FROM observations WHERE 1=1"
        args = []
        for column, value in (
                ("cluster_id", cluster_id), ("status", status),
                ("author", author),
                ("external_namespace", external_namespace),
                ("external_link_id", external_link_id)):
            if value is not None:
                query += f" AND {column}=?"
                args.append(value)
        if since:
            query += " AND created_at>=?"
            args.append(since)
        query += " ORDER BY created_at,id LIMIT ?"
        args.append(limit)
        out = []
        for row in self.db.execute(query, args):
            item = dict(row)
            item.pop("embedding", None)
            item["provenance"] = _json_loads(
                item.pop("provenance_json"), {})
            out.append(item)
        return out

    def search_observations(self, query_text, k=10):
        query_vec = self.embedder.encode([query_text])[0]
        tokens = set(re.findall(r"[a-z0-9_]+", query_text.lower()))
        hits = []
        for row in self.db.execute(
                "SELECT * FROM observations WHERE status='active'"):
            similarity = cosine(blob_to_vec(row["embedding"]),
                                query_vec)
            overlap = len(tokens & set(re.findall(
                r"[a-z0-9_]+", row["text"].lower())))
            hits.append({"kind": "observation", "id": row["id"],
                         "text": row["text"],
                         "score": similarity + 0.05 * overlap,
                         "similarity": round(similarity, 4),
                         "cluster_id": row["cluster_id"]})
        return sorted(hits, key=lambda h: -h["score"])[:k]

    def search_identifier(self, identifier, limit=10, cursor=None):
        """Exact identifier lookup over raw active observations.

        This is deliberately not semantic search and not cluster
        search: it scans observation text across every cluster and
        pending/unclustered records, matches the identifier as a
        whole token, and returns truthful pagination.  Workflow
        investigators use it to refresh evidence before certification
        or a consequential action; an empty result is not proof that
        no reader/use exists in the codebase.
        """
        identifier = str(identifier or "").strip()
        if not identifier:
            raise ValueError("identifier must be non-empty")
        limit = max(1, int(limit))
        offset = int(cursor or 0)
        if offset < 0:
            raise ValueError("cursor must be non-negative")
        pattern = re.compile(
            r"(?<![A-Za-z0-9_])" + re.escape(identifier) +
            r"(?![A-Za-z0-9_])")
        matches = []
        for row in self.db.execute(
                "SELECT * FROM observations WHERE status='active' "
                "AND instr(text, ?) > 0 ORDER BY created_at,id",
                (identifier,)):
            if not pattern.search(row["text"]):
                continue
            item = dict(row)
            item.pop("embedding", None)
            item["provenance"] = _json_loads(
                item.pop("provenance_json"), {})
            matches.append(item)
        page = matches[offset:offset + limit]
        next_cursor = offset + len(page)
        return {"identifier": identifier, "total": len(matches),
                "returned": len(page), "cursor": offset,
                "next_cursor": (next_cursor
                                if next_cursor < len(matches) else None),
                "complete": next_cursor >= len(matches),
                "items": page}

    def search_clusters(self, query_text, k=10):
        seen, out = set(), []
        for hit in self.search_observations(query_text, k=k * 3):
            cluster_id = hit.get("cluster_id")
            if cluster_id and cluster_id not in seen:
                seen.add(cluster_id)
                cluster = self.get_cluster(cluster_id)
                if cluster:
                    cluster["score"] = hit["score"]
                    out.append(cluster)
            if len(out) >= k:
                break
        return out

    def observation_by_external_link(self, external_namespace,
                                     external_link_id):
        if not external_namespace or not external_link_id:
            return None
        row = self.db.execute(
            "SELECT id FROM observations WHERE external_namespace=? "
            "AND external_link_id=?",
            (external_namespace, external_link_id)).fetchone()
        return self.get_observation(row[0]) if row else None

    def exists_by_external_link(self, external_namespace,
                                external_link_id):
        return self.observation_by_external_link(
            external_namespace, external_link_id) is not None

    def list_by_external_namespace(self, external_namespace,
                                   limit=200):
        return self.list_observations(
            external_namespace=external_namespace, limit=limit)

    def get_observation_by_external_link(self, external_namespace,
                                         external_link_id):
        observation = self.observation_by_external_link(
            external_namespace, external_link_id)
        if not observation:
            return {"exists": False,
                    "external_namespace": external_namespace,
                    "external_link_id": external_link_id,
                    "observation": None, "cluster": None,
                    "workflow": None}
        cluster = (self.get_cluster(observation["cluster_id"])
                   if observation.get("cluster_id") else None)
        workflow = None
        if cluster:
            workflow = {
                "workflow_id": cluster.get("workflow_id"),
                "workflow_state": cluster.get("workflow_state"),
                "disposition": cluster.get("disposition"),
                "dispatch_epoch": cluster.get("dispatch_epoch"),
                "dispatch_decision": cluster.get("dispatch_decision"),
                "dispatch_decision_reason": cluster.get(
                    "dispatch_decision_reason"),
                "cooldown_until": cluster.get("cooldown_until"),
                "linked": bool(cluster.get("workflow_id"))}
        return {"exists": True,
                "external_namespace": external_namespace,
                "external_link_id": external_link_id,
                "observation": observation, "cluster": cluster,
                "workflow": workflow}

    def list_cluster_history(self, cluster_id):
        cluster = self.get_cluster(cluster_id)
        if not cluster:
            return []
        ids = [cluster["id"], cluster["guid"]]
        ids += [o["id"] for o in cluster["observations"]]
        if cluster.get("dispatch_id"):
            ids.append(cluster["dispatch_id"])
        placeholders = ",".join("?" * len(ids))
        out = []
        for row in self.db.execute(
                "SELECT * FROM events WHERE object_id IN "
                f"({placeholders}) ORDER BY ts,id", ids):
            item = dict(row)
            item["detail"] = _json_loads(item.pop("detail_json"), {})
            out.append(item)
        return out

    def list_workflow_epochs(self, cluster_id):
        cluster = self.get_cluster(cluster_id)
        if not cluster:
            return []
        out = []
        for row in self.db.execute(
                "SELECT * FROM dispatches WHERE cluster_id=? "
                "ORDER BY epoch", (cluster["id"],)):
            item = dict(row)
            item["observation_ids"] = _json_loads(
                item.pop("observation_ids_json"), [])
            out.append(item)
        return out

    def stats(self):
        count = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa
        return {
            "observations": count(
                "SELECT COUNT(*) FROM observations"),
            "clusters": count("SELECT COUNT(*) FROM clusters"),
            "dispatches": count("SELECT COUNT(*) FROM dispatches"),
            "events": count("SELECT COUNT(*) FROM events"),
            "unclustered": count(
                "SELECT COUNT(*) FROM observations WHERE "
                "status='active' AND cluster_id IS NULL")}

    # -- dispatch ------------------------------------------------------
    def dispatch_payload(self, dispatch_id):
        row = self.db.execute(
            "SELECT * FROM dispatches WHERE id=?",
            (dispatch_id,)).fetchone()
        if row is None:
            raise KeyError(dispatch_id)
        cluster = self.get_cluster(row["cluster_id"])
        supporting = []
        for observation_id in _json_loads(
                row["observation_ids_json"], []):
            observation = self.get_observation(observation_id)
            if observation:
                supporting.append({
                    key: observation.get(key) for key in (
                        "id", "text", "author", "author_kind",
                        "created_at", "status", "repository",
                        "revision", "path", "location_kind",
                        "line_range", "symbol")})
        latest = max((o["created_at"] for o in supporting),
                     default=None)
        return {
            "idempotency_key": row["idempotency_key"],
            "cluster_id": row["cluster_id"],
            "cluster_guid": cluster["guid"],
            "dispatch_id": row["id"],
            "dispatch_epoch": row["epoch"],
            "title": row["title"],
            "representative": cluster["representative_text"],
            "supporting_observations": supporting,
            "reinforcement": cluster["reinforcement"],
            "distinct_authors": cluster["distinct_authors"],
            "freshness": {
                "latest_observation_at": latest,
                "cluster_expires_at": cluster["expires_at"]},
            "dispatch_rationale": row["rationale"]}

    def record_dispatch(self, dispatch_id, workflow_id, at=None):
        """Record remote workflow identity for a reserved dispatch."""
        at = at or self.now()
        row = self.db.execute(
            "SELECT * FROM dispatches WHERE id=?",
            (dispatch_id,)).fetchone()
        if row is None:
            return False
        if row["workflow_id"]:
            return row["workflow_id"] == workflow_id
        cluster = self.db.execute(
            "SELECT * FROM clusters WHERE id=?",
            (row["cluster_id"],)).fetchone()
        if cluster["workflow_state"] in ("open", "not_yet") and \
                cluster["workflow_id"] not in (None, workflow_id):
            return False
        self.db.execute(
            "UPDATE dispatches SET workflow_id=?,"
            "workflow_state='open',dispatched_at=?,updated_at=? "
            "WHERE id=?", (workflow_id, at, at, dispatch_id))
        self.db.execute(
            "UPDATE clusters SET status='dispatched',"
            "decision_state='dispatched',workflow_state='open',"
            "workflow_id=?,dispatch_id=?,dispatch_epoch=?,"
            "idempotency_key=?,dispatch_reserved_epoch=NULL,"
            "dispatch_reserved_key=NULL,dispatch_reserved_at=NULL,"
            "updated_at=? WHERE id=?",
            (workflow_id, dispatch_id, row["epoch"],
             row["idempotency_key"], at, row["cluster_id"]))
        self._event(workflow_id, "dispatch", dispatch_id,
                    "dispatched", {
                        "cluster_id": row["cluster_id"],
                        "workflow_id": workflow_id,
                        "epoch": row["epoch"],
                        "idempotency_key": row["idempotency_key"]})
        self.db.commit()
        return True

    def record_workflow_outcome(self, dispatch_id, outcome, actor,
                                disposition=None, reason=None,
                                at=None, next_review_at=None):
        """Record workflow outcome: not_yet or completed."""
        if outcome not in ("not_yet", "completed"):
            raise ValueError(f"unknown workflow outcome {outcome!r}")
        if outcome == "completed" and disposition not in (
                "done", "no_action"):
            raise ValueError(
                "completed requires disposition done|no_action")
        at = at or self.now()
        row = self.db.execute(
            "SELECT * FROM dispatches WHERE id=?",
            (dispatch_id,)).fetchone()
        if row is None:
            raise KeyError(dispatch_id)
        if row["workflow_state"] == "completed":
            # Callback replay is idempotent; a completed epoch cannot
            # move backwards to not_yet or change disposition.
            cluster = self.get_cluster(row["cluster_id"])
            return {"dispatch_id": dispatch_id,
                    "workflow_state": "completed",
                    "disposition": row["disposition"],
                    "cluster_status": cluster["status"],
                    "cooldown_until": cluster["cooldown_until"],
                    "idempotent_replay": True}
        if outcome == "not_yet":
            self.db.execute(
                "UPDATE dispatches SET workflow_state='not_yet',"
                "outcome_reason=?,next_review_at=?,updated_at=? "
                "WHERE id=?",
                (reason, next_review_at, at, dispatch_id))
            self.db.execute(
                "UPDATE clusters SET status='dispatched',"
                "decision_state='dispatched',"
                "workflow_state='not_yet',next_review_at=?,"
                "outcome_reason=?,outcome_at=?,updated_at=? "
                "WHERE id=?",
                (next_review_at, reason, at, at, row["cluster_id"]))
            self._event(actor, "dispatch", dispatch_id,
                        "workflow_not_yet", {"reason": reason})
            self.db.commit()
            return {"dispatch_id": dispatch_id,
                    "workflow_state": "not_yet",
                    "cluster_status": "dispatched",
                    "next_review_at": next_review_at}
        if disposition == "done":
            cluster_status = "completed"
            cooldown = _plus_days(
                at, self.decay["completed_retention_days"])
            drop_sql = "drop_count"
        else:
            cluster_status = "dropped"
            cooldown = _plus_days(
                at, self.decay["dropped_cooldown_days"])
            drop_sql = "drop_count + 1"
        self.db.execute(
            "UPDATE dispatches SET workflow_state='completed',"
            "disposition=?,outcome_reason=?,outcome_at=?,"
            "updated_at=? WHERE id=?",
            (disposition, reason, at, at, dispatch_id))
        self.db.execute(
            "UPDATE clusters SET status=?,decision_state='decided',"
            "workflow_state='completed',disposition=?,"
            "outcome_reason=?,outcome_at=?,cooldown_until=?,"
            f"drop_count={drop_sql},next_review_at=NULL,"
            "updated_at=? WHERE id=?",
            (cluster_status, disposition, reason, at, cooldown, at,
             row["cluster_id"]))
        self._event(actor, "dispatch", dispatch_id,
                    "workflow_completed", {
                        "disposition": disposition, "reason": reason,
                        "cooldown_until": cooldown})
        self.db.commit()
        return {"dispatch_id": dispatch_id,
                "workflow_state": "completed",
                "disposition": disposition,
                "cluster_status": cluster_status,
                "cooldown_until": cooldown}
