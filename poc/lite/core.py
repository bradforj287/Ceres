#!/usr/bin/env python3
"""Durable Ceres Lite core.

Storage is deliberately small: observations (immutable independent
traces), clusters (durable signal identity), dispatches (one record
per workflow epoch), consolidation_operations (batch receipts), and
events (append-only audit history).

The consolidator consolidates *active* clusters only.  Expiry is
final: an expired cluster is invisible to model-facing reads, cannot
be joined or dispatched, and is never revived.  If the same issue
returns it starts as a new observation/cluster identity.  Expired
rows remain only for explicit archive/audit queries outside the
consolidator tool surface.

There are no entities, graph edges, candidate-work derivation rules,
or fixed consolidation pipeline.  The agentic consolidator chooses
grouping and dispatch/defer; this module enforces identity, active
lifecycle, eligibility, cooldowns, receipts, and recovery state.  A
generic workflow system owns investigation, certification,
execution, and rollout.

Observer independence is a core invariant: observation writers get
no feedback about other observations and there is no pre-write
search.  Consolidators use active reads; workflow investigators and
audit tooling may use explicit archive reads.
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
  created_at TEXT NOT NULL, confirmed_at TEXT, expired_at TEXT);
CREATE TABLE IF NOT EXISTS clusters(
  id TEXT PRIMARY KEY, guid TEXT NOT NULL UNIQUE,
  representative_text TEXT NOT NULL, embedding BLOB,
  embedding_model TEXT,
  reinforcement INTEGER NOT NULL DEFAULT 1,
  distinct_authors INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'open',
  decision_state TEXT NOT NULL DEFAULT 'awaiting',
  decision_pending_since TEXT,
  dispatch_decision TEXT, dispatch_decision_reason TEXT,
  dispatch_decided_at TEXT, dispatch_id TEXT,
  workflow_id TEXT, workflow_state TEXT, disposition TEXT,
  dispatch_epoch INTEGER NOT NULL DEFAULT 0, idempotency_key TEXT,
  dispatch_reserved_epoch INTEGER, dispatch_reserved_key TEXT,
  dispatch_reserved_at TEXT, cooldown_until TEXT, expires_at TEXT,
  expired_at TEXT,
  next_review_at TEXT, outcome_at TEXT, outcome_reason TEXT,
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
"""

# One index definition for fresh and migrated stores.  Stored status
# is only a prefilter: ownership/suppression/elapsed-deadline checks
# still decide effective activity before ranking, limits, counts, or
# pagination.  There is deliberately no ordinary
# dispatches(cluster_id, epoch) index: UNIQUE(cluster_id, epoch)
# already provides that access path.
INDEX_SCHEMA = """
CREATE INDEX IF NOT EXISTS idx_observations_cluster
  ON observations(cluster_id);
CREATE INDEX IF NOT EXISTS idx_observations_unclustered
  ON observations(status, cluster_id, created_at, id);
CREATE INDEX IF NOT EXISTS idx_observations_active_created
  ON observations(created_at, id)
  WHERE status='active';
CREATE INDEX IF NOT EXISTS idx_observations_external_history
  ON observations(external_namespace, external_link_id,
                  created_at, id)
  WHERE external_namespace IS NOT NULL
    AND external_link_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_clusters_decision
  ON clusters(decision_state, status);
CREATE INDEX IF NOT EXISTS idx_clusters_active_updated
  ON clusters(updated_at DESC, id)
  WHERE status!='expired';
CREATE UNIQUE INDEX IF NOT EXISTS active_external_identity
  ON observations(external_namespace, external_link_id)
  WHERE status='active'
    AND external_namespace IS NOT NULL
    AND external_link_id IS NOT NULL;
DROP INDEX IF EXISTS idx_dispatches_cluster;
"""


def _json_loads(raw, default):
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (ValueError, TypeError):
        return default


def _parse_ts(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _iso(value):
    return _parse_ts(value).isoformat(timespec="seconds")


def _plus_days(iso_ts, days):
    return (_parse_ts(iso_ts) + timedelta(days=days)).isoformat(
        timespec="seconds")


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
        self._migrate()
        self.db.executescript(INDEX_SCHEMA)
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

    def _migrate(self):
        """Migrate pre-lifecycle databases without losing history.

        The important change is external identity: lifetime UNIQUE
        becomes a partial unique index over active observations only.
        Rebuilding the table is the only SQLite way to drop that
        table constraint; all rows and any legacy extra columns are
        preserved.
        """
        columns = {
            row[1]: row for row in self.db.execute(
                "PRAGMA table_info(observations)")}
        table_sql = self.db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' "
            "AND name='observations'").fetchone()[0] or ""
        compact_sql = re.sub(r"\s+", "", table_sql.lower())
        lifetime_unique = (
            "unique(external_namespace,external_link_id)" in compact_sql)
        if lifetime_unique:
            self.db.execute("PRAGMA foreign_keys=OFF")
            try:
                self.db.execute("BEGIN IMMEDIATE")
                extra_columns = [
                    name for name in columns if name not in {
                        "id", "text", "author", "author_kind",
                        "provenance_json", "embedding",
                        "embedding_model", "status", "cluster_id",
                        "repository", "revision", "path",
                        "location_kind", "line_range", "symbol",
                        "task_context", "external_namespace",
                        "external_link_id", "created_at",
                        "confirmed_at", "expired_at"}]
                extra_defs = ""
                for name in extra_columns:
                    info = columns[name]
                    extra_defs += f', "{name}" {info[2] or "TEXT"}'
                self.db.execute(
                    "CREATE TABLE observations_migrated("
                    "id TEXT PRIMARY KEY, text TEXT NOT NULL, "
                    "author TEXT NOT NULL, "
                    "author_kind TEXT NOT NULL DEFAULT 'agent', "
                    "provenance_json TEXT NOT NULL DEFAULT '{}', "
                    "embedding BLOB, embedding_model TEXT, "
                    "status TEXT NOT NULL DEFAULT 'active', "
                    "cluster_id TEXT, repository TEXT, revision TEXT, "
                    "path TEXT, location_kind TEXT, line_range TEXT, "
                    "symbol TEXT, task_context TEXT, "
                    "external_namespace TEXT, external_link_id TEXT, "
                    "created_at TEXT NOT NULL, confirmed_at TEXT, "
                    f"expired_at TEXT{extra_defs})")
                common = [
                    name for name in columns if name not in (
                        "confirmed_at", "expired_at")]
                quoted = ",".join(f'"{name}"' for name in common)
                self.db.execute(
                    f"INSERT INTO observations_migrated({quoted}) "
                    f"SELECT {quoted} FROM observations")
                self.db.execute("DROP TABLE observations")
                self.db.execute(
                    "ALTER TABLE observations_migrated "
                    "RENAME TO observations")
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
            finally:
                self.db.execute("PRAGMA foreign_keys=ON")
            columns = {
                row[1]: row for row in self.db.execute(
                    "PRAGMA table_info(observations)")}
        if "confirmed_at" not in columns:
            self.db.execute(
                "ALTER TABLE observations ADD COLUMN confirmed_at TEXT")
        if "expired_at" not in columns:
            self.db.execute(
                "ALTER TABLE observations ADD COLUMN expired_at TEXT")
        cluster_columns = {
            row[1] for row in self.db.execute(
                "PRAGMA table_info(clusters)")}
        if "expired_at" not in cluster_columns:
            self.db.execute(
                "ALTER TABLE clusters ADD COLUMN expired_at TEXT")
        self.db.execute(
            "UPDATE observations SET confirmed_at=created_at "
            "WHERE confirmed_at IS NULL")
        self.db.executescript(INDEX_SCHEMA)
        self.db.commit()

    def close(self):
        self.db.close()

    def set_clock(self, ts):
        self._clock = ts

    def now(self):
        clock = self._clock
        if clock is None:
            return datetime.now(timezone.utc).isoformat(
                timespec="seconds")
        return _iso(clock() if callable(clock) else clock)

    def _event(self, actor, object_type, object_id, action,
               detail=None):
        self.db.execute(
            "INSERT INTO events(ts,actor,object_type,object_id,"
            "action,detail_json) VALUES(?,?,?,?,?,?)",
            (self.now(), actor, object_type, object_id, action,
             json.dumps(detail or {})))

    def _embed(self, text):
        return vec_to_blob(self.embedder.encode([text])[0])

    # -- active lifecycle definition ----------------------------------
    def _cluster_row(self, cluster_id):
        if not cluster_id:
            return None
        return self.db.execute(
            "SELECT * FROM clusters WHERE id=? OR guid=?",
            (cluster_id, cluster_id)).fetchone()

    def _observation_row(self, observation_id):
        if not observation_id:
            return None
        return self.db.execute(
            "SELECT * FROM observations WHERE id=?",
            (observation_id,)).fetchone()

    def _cluster_protected(self, row):
        """Reserved/live workflow ownership blocks expiry."""
        if row["dispatch_reserved_key"]:
            return True
        if row["workflow_state"] in ("open", "not_yet"):
            return True
        return self.db.execute(
            "SELECT 1 FROM dispatches WHERE cluster_id=? AND "
            "workflow_state IN ('reserved','open','not_yet') LIMIT 1",
            (row["id"],)).fetchone() is not None

    def _evidence_deadline(self, row):
        deadlines = []
        if row["expires_at"]:
            deadlines.append(_parse_ts(row["expires_at"]))
        latest = self.db.execute(
            "SELECT MAX(COALESCE(confirmed_at,created_at)) "
            "FROM observations WHERE cluster_id=?",
            (row["id"],)).fetchone()[0]
        base = latest or row["created_at"]
        deadlines.append(_parse_ts(base) + timedelta(
            days=self.decay["cluster_ttl_days"]))
        return max(deadlines)

    def cluster_effective_expiry(self, cluster_id_or_row):
        """Deadline at which a cluster expires, or None if protected.

        Effective expiry is the later of the evidence TTL deadline
        and any terminal suppression/cooldown deadline.  A reserved
        dispatch or live open/not_yet workflow has no expiry until
        ownership ends.  Already-expired clusters return their
        recorded/effective deadline.
        """
        row = (cluster_id_or_row
               if isinstance(cluster_id_or_row, sqlite3.Row)
               else self._cluster_row(cluster_id_or_row))
        if row is None:
            return None
        if row["status"] == "expired":
            if row["expired_at"]:
                return _parse_ts(row["expired_at"])
            # Legacy soft-expiry recorded only status/updated_at.
            return _parse_ts(row["updated_at"])
        if self._cluster_protected(row):
            return None
        deadlines = [self._evidence_deadline(row)]
        if row["cooldown_until"] and (
                row["workflow_state"] == "completed" or
                row["status"] in ("completed", "dropped") or
                row["disposition"] in ("done", "no_action")):
            deadlines.append(_parse_ts(row["cooldown_until"]))
        return max(deadlines)

    def is_cluster_active(self, cluster_id_or_row, at=None):
        row = (cluster_id_or_row
               if isinstance(cluster_id_or_row, sqlite3.Row)
               else self._cluster_row(cluster_id_or_row))
        if row is None or row["status"] == "expired":
            return False
        deadline = self.cluster_effective_expiry(row)
        return deadline is None or _parse_ts(at or self.now()) < deadline

    def _pending_deadline(self, row):
        base = row["confirmed_at"] or row["created_at"]
        return _parse_ts(base) + timedelta(
            days=self.decay["cluster_ttl_days"])

    def is_observation_active(self, observation_id_or_row, at=None):
        row = (observation_id_or_row
               if isinstance(observation_id_or_row, sqlite3.Row)
               else self._observation_row(observation_id_or_row))
        if row is None or row["status"] != "active":
            return False
        if row["cluster_id"]:
            cluster = self._cluster_row(row["cluster_id"])
            return bool(cluster and self.is_cluster_active(cluster, at))
        return _parse_ts(at or self.now()) < self._pending_deadline(row)

    def _active_cluster_rows(self, at=None):
        # Stored status is a partial-index prefilter only; effective
        # ownership/suppression/deadline checks run before callers
        # rank, limit, count, or paginate.
        return [row for row in self.db.execute(
            "SELECT * FROM clusters WHERE status!='expired' "
            "ORDER BY updated_at DESC,id")
            if self.is_cluster_active(row, at)]

    def _active_observation_rows(self, at=None):
        # INDEXED BY is deliberate: without it SQLite chooses the
        # pending-work index on status and then temp-sorts, even
        # when almost every row is retired.
        return [row for row in self.db.execute(
            "SELECT * FROM observations "
            "INDEXED BY idx_observations_active_created "
            "WHERE status='active' ORDER BY created_at,id")
            if self.is_observation_active(row, at)]

    def _active_pending_rows(self, at=None):
        return [row for row in self.db.execute(
            "SELECT * FROM observations WHERE status='active' "
            "AND cluster_id IS NULL ORDER BY created_at,id")
            if self.is_observation_active(row, at)]

    def _retire_cluster(self, row, at=None):
        """Record final expiry for one due, unprotected cluster."""
        deadline = self.cluster_effective_expiry(row)
        if deadline is None or _parse_ts(at or self.now()) < deadline:
            return False
        effective = deadline.isoformat(timespec="seconds")
        members = [r[0] for r in self.db.execute(
            "SELECT id FROM observations WHERE cluster_id=? "
            "ORDER BY created_at,id", (row["id"],))]
        already_expired = row["status"] == "expired"
        active_members = self.db.execute(
            "SELECT COUNT(*) FROM observations WHERE cluster_id=? "
            "AND status='active'", (row["id"],)).fetchone()[0]
        if already_expired and not active_members and row["expired_at"]:
            return False
        self.db.execute(
            "UPDATE clusters SET status='expired',"
            "decision_state='expired',decision_pending_since=NULL,"
            "expired_at=COALESCE(expired_at,?),updated_at=? WHERE id=?",
            (effective, self.now(), row["id"]))
        self.db.execute(
            "UPDATE observations SET status='expired',"
            "expired_at=COALESCE(expired_at,?) WHERE cluster_id=?",
            (effective, row["id"]))
        if already_expired:
            # Legacy soft-expiry retired only the cluster row.  Clean
            # member status so the active external-key index can be
            # reused; history/membership remain intact.
            return True
        self._event("system", "cluster", row["id"], "expired", {
            "effective_at": effective,
            "evidence_deadline": self._evidence_deadline(row).isoformat(
                timespec="seconds"),
            "suppression_deadline": row["cooldown_until"],
            "member_observation_ids": members})
        for observation_id in members:
            self._event("system", "observation", observation_id,
                        "expired", {
                            "cluster_id": row["id"],
                            "effective_at": effective})
        return True

    def _retire_pending_observation(self, row, at=None):
        if row["status"] != "active" or row["cluster_id"]:
            return False
        deadline = self._pending_deadline(row)
        if _parse_ts(at or self.now()) < deadline:
            return False
        effective = deadline.isoformat(timespec="seconds")
        self.db.execute(
            "UPDATE observations SET status='expired',expired_at=? "
            "WHERE id=?", (effective, row["id"]))
        self._event("system", "observation", row["id"], "expired", {
            "effective_at": effective, "pending": True})
        return True

    def expire_due(self, at=None):
        """Record all expiry that is already effective at ``at``.

        Correctness does not depend on this sweep: active reads and
        mutation checks evaluate deadlines directly.  The sweep only
        records final state.  Reserved/live workflows and terminal
        suppression windows are protected.  Pending unclustered
        observations use the same evidence TTL from their source
        confirmation time; they are preserved across restarts until
        that deadline, then retired as assigned-to-no-cluster archive
        rows and never recycled as pending work.
        """
        at = at or self.now()
        own_transaction = not self.db.in_transaction
        if own_transaction:
            self.db.execute("BEGIN IMMEDIATE")
        try:
            clusters = 0
            # Routine sweep scans only stored-non-expired clusters
            # (partial index) plus the narrow legacy case of an
            # expired cluster whose members were never retired.
            for row in self.db.execute(
                    "SELECT * FROM clusters WHERE status!='expired' "
                    "UNION ALL SELECT * FROM clusters "
                    "WHERE status='expired' AND EXISTS ("
                    "SELECT 1 FROM observations "
                    "WHERE observations.cluster_id=clusters.id "
                    "AND observations.status='active')").fetchall():
                clusters += bool(self._retire_cluster(row, at))
            observations = 0
            for row in self.db.execute(
                    "SELECT * FROM observations WHERE status='active' "
                    "AND cluster_id IS NULL "
                    "ORDER BY created_at,id").fetchall():
                observations += bool(
                    self._retire_pending_observation(row, at))
            if own_transaction:
                self.db.commit()
        except Exception:
            if own_transaction:
                self.db.rollback()
            raise
        return {"clusters": clusters, "observations": observations}

    def expire_clusters(self):
        """Record due cluster expiry; return clusters retired."""
        return self.expire_due()["clusters"]

    # -- observation intake -------------------------------------------
    def observe(self, observation_id, text, author,
                author_kind="agent", provenance=None, created_at=None,
                confirmed_at=None, location=None,
                external_namespace=None, external_link_id=None):
        """Write one independent observation.

        Location metadata is optional and ideally auto-captured:
        repository, revision, and path are the useful core;
        kind/line_range/symbol are extras.  The return value
        deliberately contains no hint about other observations.

        For an externally keyed producer, ``confirmed_at`` is the
        stable source-confirmation time (``created_at`` is accepted
        as that timestamp for compatibility).  A newer confirmation
        for the same active key refreshes freshness only; duplicate
        or older deliveries change nothing, and receipt time alone
        never makes an old scan fresh.  After expiry, a confirmation
        after the prior cutoff starts a new identity.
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
        receipt_at = self.now()
        created = _iso(created_at) if created_at else receipt_at
        explicit_confirmation = confirmed_at or created_at
        confirmation = (_iso(explicit_confirmation)
                        if explicit_confirmation else None)
        embedding = vec_to_blob(self.embedder.encode([text])[0])

        # BEGIN IMMEDIATE serializes external refresh/reuse and makes
        # observation + dedicated cluster + assignment one unit.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if external_namespace:
                result = self._observe_external_locked(
                    observation_id, text, author, author_kind,
                    provenance, created, confirmation, embedding, loc,
                    path, kind, line_range, external_namespace,
                    external_link_id)
                self.db.commit()
                return result

            existing = self._observation_row(observation_id)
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
            confirmed = confirmation or created
            deadline = _parse_ts(confirmed) + timedelta(
                days=self.decay["cluster_ttl_days"])
            already_expired = _parse_ts(receipt_at) >= deadline
            self.db.execute(
                "INSERT INTO observations(id,text,author,author_kind,"
                "provenance_json,embedding,embedding_model,status,"
                "repository,revision,path,location_kind,line_range,"
                "symbol,task_context,external_namespace,"
                "external_link_id,created_at,confirmed_at,expired_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (observation_id, text, author, author_kind,
                 json.dumps(provenance or {}), embedding,
                 self.embedder.name,
                 "expired" if already_expired else "active",
                 loc.get("repository"), loc.get("revision"), path,
                 kind, line_range, loc.get("symbol"),
                 loc.get("task_context"), None, None, created,
                 confirmed,
                 deadline.isoformat(timespec="seconds")
                 if already_expired else None))
            self._event(author, "observation", observation_id,
                        "expired" if already_expired else "created", {
                            "repository": loc.get("repository"),
                            "revision": loc.get("revision"),
                            "path": path,
                            "effective_at": (
                                deadline.isoformat(timespec="seconds")
                                if already_expired else None)})
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return {"id": observation_id, "hint": None}

    def _observe_external_locked(
            self, observation_id, text, author, author_kind,
            provenance, created, confirmation, embedding, loc, path,
            kind, line_range, external_namespace, external_link_id):
        rows = self.db.execute(
            "SELECT * FROM observations WHERE external_namespace=? "
            "AND external_link_id=? ORDER BY created_at,id",
            (external_namespace, external_link_id)).fetchall()
        active_owner = None
        prior_cutoff = None
        for row in rows:
            if row["cluster_id"]:
                cluster = self._cluster_row(row["cluster_id"])
                if cluster and self.is_cluster_active(cluster):
                    active_owner = row
                    continue
                if cluster:
                    # Retire the due owner in this same transaction
                    # before checking/refreshing/creating the key.
                    self._retire_cluster(cluster)
                    deadline = self.cluster_effective_expiry(cluster)
                else:
                    deadline = self._pending_deadline(row)
                    self._retire_pending_observation(row)
            elif self.is_observation_active(row):
                active_owner = row
                continue
            else:
                deadline = self._pending_deadline(row)
                self._retire_pending_observation(row)
            if deadline and (prior_cutoff is None or
                             deadline > prior_cutoff):
                prior_cutoff = deadline

        if active_owner is not None:
            owner = self._observation_row(active_owner["id"])
            cluster_id = owner["cluster_id"]
            repaired = False
            refreshed = False
            if not cluster_id:
                cluster_id = self._create_linked_cluster(owner["id"])
                repaired = True
                owner = self._observation_row(owner["id"])
            owner_confirmed = owner["confirmed_at"] or owner["created_at"]
            if confirmation and _parse_ts(confirmation) > \
                    _parse_ts(owner_confirmed):
                # Freshness only: preserve text/source/creation,
                # membership, support/authors, workflow/deadlines.
                self.db.execute(
                    "UPDATE observations SET confirmed_at=? WHERE id=?",
                    (confirmation, owner["id"]))
                cluster = self._cluster_row(cluster_id)
                evidence_deadline = self._evidence_deadline(cluster)
                # _evidence_deadline prefers stored expires_at, so
                # compute the refreshed deadline from members too.
                latest = self.db.execute(
                    "SELECT MAX(COALESCE(confirmed_at,created_at)) "
                    "FROM observations WHERE cluster_id=?",
                    (cluster_id,)).fetchone()[0]
                member_deadline = _parse_ts(latest) + timedelta(
                    days=self.decay["cluster_ttl_days"])
                evidence_deadline = max(evidence_deadline,
                                        member_deadline)
                self.db.execute(
                    "UPDATE clusters SET expires_at=?,updated_at=? "
                    "WHERE id=?",
                    (evidence_deadline.isoformat(timespec="seconds"),
                     self.now(), cluster_id))
                self._event(author, "observation", owner["id"],
                            "external_refreshed", {
                                "cluster_id": cluster_id,
                                "confirmed_at": confirmation,
                                "evidence_deadline":
                                    evidence_deadline.isoformat(
                                        timespec="seconds")})
                refreshed = True
                owner_confirmed = confirmation
            return {"id": owner["id"],
                    "external_namespace": external_namespace,
                    "external_link_id": external_link_id,
                    "cluster_id": cluster_id, "hint": None,
                    "idempotent_replay": True,
                    "already_inserted": True,
                    "repaired_orphan": repaired,
                    "refreshed": refreshed,
                    "confirmed_at": owner_confirmed}

        # No active owner.  Receipt time can start a genuinely first
        # identity, but it cannot revive/refresh an expired one.
        if confirmation is None:
            if prior_cutoff is not None:
                return {"hint": None, "already_inserted": False,
                        "stale_delivery": True, "refreshed": False}
            confirmation = created
        if prior_cutoff is not None and \
                _parse_ts(confirmation) <= prior_cutoff:
            return {"hint": None, "already_inserted": False,
                    "stale_delivery": True, "refreshed": False}
        deadline = _parse_ts(confirmation) + timedelta(
            days=self.decay["cluster_ttl_days"])
        if _parse_ts(self.now()) >= deadline:
            return {"hint": None, "already_inserted": False,
                    "stale_delivery": True, "refreshed": False}

        existing = self._observation_row(observation_id)
        if existing:
            if existing["text"] == text and existing["author"] == author \
                    and existing["external_namespace"] == \
                    external_namespace and \
                    existing["external_link_id"] == external_link_id:
                # Same supplied ID but its identity expired; a fresh
                # identity needs a fresh observation ID as well.
                return {"hint": None, "already_inserted": False,
                        "stale_delivery": True, "refreshed": False}
            raise ValueError(
                f"observation id {observation_id} already exists "
                "with different content; observations are immutable")
        self.db.execute(
            "INSERT INTO observations(id,text,author,author_kind,"
            "provenance_json,embedding,embedding_model,status,"
            "repository,revision,path,location_kind,line_range,"
            "symbol,task_context,external_namespace,external_link_id,"
            "created_at,confirmed_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (observation_id, text, author, author_kind,
             json.dumps(provenance or {}), embedding,
             self.embedder.name, "active", loc.get("repository"),
             loc.get("revision"), path, kind, line_range,
             loc.get("symbol"), loc.get("task_context"),
             external_namespace, external_link_id, created,
             confirmation))
        self._event(author, "observation", observation_id, "created", {
            "external_namespace": external_namespace,
            "external_link_id": external_link_id,
            "repository": loc.get("repository"),
            "revision": loc.get("revision"), "path": path,
            "confirmed_at": confirmation})
        cluster_id = self._create_linked_cluster(observation_id)
        return {"id": observation_id,
                "external_namespace": external_namespace,
                "external_link_id": external_link_id,
                "cluster_id": cluster_id, "hint": None,
                "already_inserted": False, "refreshed": False,
                "confirmed_at": confirmation}

    def _create_linked_cluster(self, observation_id):
        """Create/assign dedicated cluster inside caller transaction."""
        row = self._observation_row(observation_id)
        if row["cluster_id"]:
            return row["cluster_id"]
        cluster_id = "cluster:" + str(uuid.uuid4())
        base = row["confirmed_at"] or row["created_at"]
        expires = _plus_days(base, self.decay["cluster_ttl_days"])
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

    # -- active read API; archive reads are explicit ------------------
    def _cluster_dict(self, row, include_observations=True,
                      archive=False):
        out = dict(row)
        out.pop("embedding", None)
        deadline = self.cluster_effective_expiry(row)
        out["effective_expires_at"] = (
            deadline.isoformat(timespec="seconds") if deadline else None)
        out["active"] = self.is_cluster_active(row)
        if include_observations:
            member_sql = (
                "SELECT * FROM observations WHERE cluster_id=? "
                "ORDER BY created_at,id" if archive else
                "SELECT * FROM observations WHERE cluster_id=? "
                "AND status='active' ORDER BY created_at,id")
            members = self.db.execute(
                member_sql, (row["id"],)).fetchall()
            if not archive:
                members = [m for m in members
                           if self.is_observation_active(m)]
            out["observations"] = [
                self._observation_dict(m) for m in members]
        return out

    def _observation_dict(self, row):
        out = dict(row)
        out.pop("embedding", None)
        out["provenance"] = _json_loads(out.pop("provenance_json"), {})
        out["active"] = self.is_observation_active(row)
        return out

    def get_cluster(self, cluster_id):
        """Active cluster only; expired IDs are unavailable."""
        row = self._cluster_row(cluster_id)
        if row is None or not self.is_cluster_active(row):
            return None
        return self._cluster_dict(row)

    def get_cluster_archive(self, cluster_id):
        """Explicit audit read, including expired history."""
        row = self._cluster_row(cluster_id)
        return self._cluster_dict(row, archive=True) if row else None

    def list_clusters(self, status=None, updated_since=None,
                      workflow_state=None, limit=100):
        """Active clusters only, filtered before limit."""
        clauses = ["status!='expired'"]
        params = []
        if status:
            clauses.append("status=?")
            params.append(status)
        if workflow_state:
            clauses.append("workflow_state=?")
            params.append(workflow_state)
        if updated_since:
            clauses.append("updated_at>=?")
            params.append(updated_since)
        out = []
        for row in self.db.execute(
                "SELECT * FROM clusters WHERE " +
                " AND ".join(clauses) +
                " ORDER BY updated_at DESC,id", params):
            if not self.is_cluster_active(row):
                continue
            out.append(self._cluster_dict(
                row, include_observations=False))
            if len(out) >= limit:
                break
        return out

    def list_clusters_archive(self, status=None, updated_since=None,
                              workflow_state=None, limit=100):
        out = []
        for row in self.db.execute(
                "SELECT * FROM clusters ORDER BY updated_at DESC,id"):
            if status and row["status"] != status:
                continue
            if workflow_state and row["workflow_state"] != workflow_state:
                continue
            if updated_since and row["updated_at"] < updated_since:
                continue
            out.append(self._cluster_dict(
                row, include_observations=False, archive=True))
            if len(out) >= limit:
                break
        return out

    def get_observation(self, observation_id):
        """Active observation only; expired IDs are unavailable."""
        row = self._observation_row(observation_id)
        if row is None or not self.is_observation_active(row):
            return None
        return self._observation_dict(row)

    def get_observation_archive(self, observation_id):
        row = self._observation_row(observation_id)
        return self._observation_dict(row) if row else None

    def list_observations(self, cluster_id=None, status=None,
                          author=None, since=None,
                          external_namespace=None,
                          external_link_id=None, limit=200):
        """Active observations only, filtered before limit."""
        clauses = ["status='active'"]
        params = []
        for column, value in (
                ("cluster_id", cluster_id), ("status", status),
                ("author", author),
                ("external_namespace", external_namespace),
                ("external_link_id", external_link_id)):
            if value is not None:
                clauses.append(f"{column}=?")
                params.append(value)
        if since:
            clauses.append("created_at>=?")
            params.append(since)
        # Membership/external-history queries have their own access
        # paths; the general active listing uses the partial index.
        indexed_by = (
            "" if cluster_id is not None or
            (external_namespace is not None and
             external_link_id is not None)
            else " INDEXED BY idx_observations_active_created")
        out = []
        for row in self.db.execute(
                "SELECT * FROM observations" + indexed_by +
                " WHERE " + " AND ".join(clauses) +
                " ORDER BY created_at,id", params):
            if not self.is_observation_active(row):
                continue
            out.append(self._observation_dict(row))
            if len(out) >= limit:
                break
        return out

    def list_observations_archive(
            self, cluster_id=None, status=None, author=None,
            since=None, external_namespace=None, external_link_id=None,
            limit=200):
        out = []
        for row in self.db.execute(
                "SELECT * FROM observations ORDER BY created_at,id"):
            if cluster_id is not None and row["cluster_id"] != cluster_id:
                continue
            if status is not None and row["status"] != status:
                continue
            if author is not None and row["author"] != author:
                continue
            if external_namespace is not None and \
                    row["external_namespace"] != external_namespace:
                continue
            if external_link_id is not None and \
                    row["external_link_id"] != external_link_id:
                continue
            if since and row["created_at"] < since:
                continue
            out.append(self._observation_dict(row))
            if len(out) >= limit:
                break
        return out

    def search_observations(self, query_text, k=10):
        """Active observations, filtered before ranking/limit."""
        query_vec = self.embedder.encode([query_text])[0]
        tokens = set(re.findall(r"[a-z0-9_]+", query_text.lower()))
        hits = []
        for row in self._active_observation_rows():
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
        search: it scans observation text across every active cluster
        and pending/unclustered records, matches the identifier as a
        whole token, filters expired records before totals/paging,
        and returns truthful pagination.  Workflow investigators use
        it to refresh evidence before certification or a
        consequential action; an empty result is not proof that no
        reader/use exists in the codebase.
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
        for row in self._active_observation_rows():
            if identifier not in row["text"]:
                continue
            if not pattern.search(row["text"]):
                continue
            matches.append(self._observation_dict(row))
        page = matches[offset:offset + limit]
        next_cursor = offset + len(page)
        return {"identifier": identifier, "total": len(matches),
                "returned": len(page), "cursor": offset,
                "next_cursor": (next_cursor
                                if next_cursor < len(matches) else None),
                "complete": next_cursor >= len(matches),
                "items": page}

    def search_clusters(self, query_text, k=10):
        """Rank active clustered traces; expired filtered first."""
        query_vec = self.embedder.encode([query_text])[0]
        tokens = set(re.findall(r"[a-z0-9_]+", query_text.lower()))
        best = {}
        for row in self._active_observation_rows():
            if not row["cluster_id"]:
                continue
            similarity = cosine(blob_to_vec(row["embedding"]),
                                query_vec)
            overlap = len(tokens & set(re.findall(
                r"[a-z0-9_]+", row["text"].lower())))
            score = similarity + 0.05 * overlap
            if score > best.get(row["cluster_id"], -1):
                best[row["cluster_id"]] = score
        out = []
        for cluster_id, score in sorted(
                best.items(), key=lambda item: -item[1])[:k]:
            cluster = self.get_cluster(cluster_id)
            if cluster:
                cluster["score"] = score
                out.append(cluster)
        return out

    def observation_by_external_link(self, external_namespace,
                                     external_link_id):
        """Active external owner only."""
        if not external_namespace or not external_link_id:
            return None
        for row in self.db.execute(
                "SELECT * FROM observations WHERE status='active' "
                "AND external_namespace=? AND external_link_id=? "
                "ORDER BY created_at,id",
                (external_namespace, external_link_id)):
            if self.is_observation_active(row):
                return self._observation_dict(row)
        return None

    def exists_by_external_link(self, external_namespace,
                                external_link_id):
        return self.observation_by_external_link(
            external_namespace, external_link_id) is not None

    def list_by_external_namespace(self, external_namespace,
                                   limit=200):
        return self.list_observations(
            external_namespace=external_namespace, limit=limit)

    def list_by_external_namespace_archive(self, external_namespace,
                                           limit=200):
        return self.list_observations_archive(
            external_namespace=external_namespace, limit=limit)

    def _external_chain(self, observation, archive=False):
        if not observation:
            return None
        cluster = None
        if observation.get("cluster_id"):
            cluster = (self.get_cluster_archive(
                observation["cluster_id"]) if archive else
                self.get_cluster(observation["cluster_id"]))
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
                "effective_expires_at": cluster.get(
                    "effective_expires_at"),
                "linked": bool(cluster.get("workflow_id"))}
        return {"exists": True, "observation": observation,
                "cluster": cluster, "workflow": workflow}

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
        return {"external_namespace": external_namespace,
                "external_link_id": external_link_id,
                **self._external_chain(observation)}

    def get_external_link_archive(self, external_namespace,
                                  external_link_id):
        """Explicit audit chain for every identity under one key."""
        chains = []
        for row in self.db.execute(
                "SELECT * FROM observations WHERE "
                "external_namespace=? AND external_link_id=? "
                "ORDER BY created_at,id",
                (external_namespace, external_link_id)):
            chains.append(self._external_chain(
                self._observation_dict(row), archive=True))
        return {"external_namespace": external_namespace,
                "external_link_id": external_link_id,
                "identities": chains}

    def list_cluster_history(self, cluster_id):
        """Explicit audit events, including for expired clusters."""
        cluster = self.get_cluster_archive(cluster_id)
        if not cluster:
            return []
        ids = [cluster["id"], cluster["guid"]]
        ids += [o["id"] for o in cluster["observations"]]
        for row in self.db.execute(
                "SELECT id FROM dispatches WHERE cluster_id=?",
                (cluster["id"],)):
            ids.append(row[0])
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
        """Explicit audit epochs, including for expired clusters."""
        cluster = self.get_cluster_archive(cluster_id)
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
        """Active working-set counts plus explicit archive counts."""
        active_clusters = self._active_cluster_rows()
        active_observations = self._active_observation_rows()
        active_ids = [row["id"] for row in active_clusters]
        if active_ids:
            placeholders = ",".join("?" * len(active_ids))
            active_dispatches = self.db.execute(
                "SELECT COUNT(*) FROM dispatches WHERE cluster_id IN "
                f"({placeholders})", active_ids).fetchone()[0]
        else:
            active_dispatches = 0
        total_observations = self.db.execute(
            "SELECT COUNT(*) FROM observations").fetchone()[0]
        total_clusters = self.db.execute(
            "SELECT COUNT(*) FROM clusters").fetchone()[0]
        total_dispatches = self.db.execute(
            "SELECT COUNT(*) FROM dispatches").fetchone()[0]
        return {
            "observations": len(active_observations),
            "clusters": len(active_clusters),
            "dispatches": active_dispatches,
            "events": self.db.execute(
                "SELECT COUNT(*) FROM events").fetchone()[0],
            "unclustered": sum(
                1 for row in active_observations
                if row["cluster_id"] is None),
            "archived_observations":
                total_observations - len(active_observations),
            "archived_clusters": total_clusters - len(active_clusters),
            "archived_dispatches":
                total_dispatches - active_dispatches}

    # -- dispatch ------------------------------------------------------
    def dispatch_payload(self, dispatch_id):
        """Frozen reservation payload for an explicit dispatch ID."""
        row = self.db.execute(
            "SELECT * FROM dispatches WHERE id=?",
            (dispatch_id,)).fetchone()
        if row is None:
            raise KeyError(dispatch_id)
        cluster = self.get_cluster_archive(row["cluster_id"])
        supporting = []
        for observation_id in _json_loads(
                row["observation_ids_json"], []):
            observation = self.get_observation_archive(observation_id)
            if observation:
                supporting.append({
                    key: observation.get(key) for key in (
                        "id", "text", "author", "author_kind",
                        "created_at", "confirmed_at", "status",
                        "repository", "revision", "path",
                        "location_kind", "line_range", "symbol")})
        latest = max(
            ((o.get("confirmed_at") or o["created_at"])
             for o in supporting), default=None)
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
                "cluster_expires_at": cluster["expires_at"],
                "effective_expires_at":
                    cluster["effective_expires_at"]},
            "dispatch_rationale": row["rationale"]}

    def record_dispatch(self, dispatch_id, workflow_id, at=None):
        """Record remote workflow identity for a reserved dispatch."""
        at = _iso(at) if at else self.now()
        row = self.db.execute(
            "SELECT * FROM dispatches WHERE id=?",
            (dispatch_id,)).fetchone()
        if row is None:
            return False
        if row["workflow_id"]:
            return row["workflow_id"] == workflow_id
        cluster = self._cluster_row(row["cluster_id"])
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
            "expired_at=NULL,updated_at=? WHERE id=?",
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
        """Record workflow outcome: not_yet or completed.

        The workflow clock starts at the actual terminal outcome
        time.  Closing, polling, reading, retrying, or deferring
        never resets the evidence clock.  Completed callback replay
        cannot move the terminal deadline.
        """
        if outcome not in ("not_yet", "completed"):
            raise ValueError(f"unknown workflow outcome {outcome!r}")
        if outcome == "completed" and disposition not in (
                "done", "no_action"):
            raise ValueError(
                "completed requires disposition done|no_action")
        at = _iso(at) if at else self.now()
        row = self.db.execute(
            "SELECT * FROM dispatches WHERE id=?",
            (dispatch_id,)).fetchone()
        if row is None:
            raise KeyError(dispatch_id)
        if row["workflow_state"] == "completed":
            cluster = self.get_cluster_archive(row["cluster_id"])
            return {"dispatch_id": dispatch_id,
                    "workflow_state": "completed",
                    "disposition": row["disposition"],
                    "cluster_status": cluster["status"],
                    "cooldown_until": cluster["cooldown_until"],
                    "effective_expires_at":
                        cluster["effective_expires_at"],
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
                    "next_review_at": next_review_at,
                    "effective_expires_at": None}
        if disposition == "done":
            cluster_status = "completed"
            cooldown = _plus_days(
                at, self.decay["completed_retention_days"])
        else:
            cluster_status = "dropped"
            cooldown = _plus_days(
                at, self.decay["dropped_cooldown_days"])
        self.db.execute(
            "UPDATE dispatches SET workflow_state='completed',"
            "disposition=?,outcome_reason=?,outcome_at=?,"
            "updated_at=? WHERE id=?",
            (disposition, reason, at, at, dispatch_id))
        self.db.execute(
            "UPDATE clusters SET status=?,decision_state='decided',"
            "workflow_state='completed',disposition=?,"
            "outcome_reason=?,outcome_at=?,cooldown_until=?,"
            "next_review_at=NULL,updated_at=? WHERE id=?",
            (cluster_status, disposition, reason, at, cooldown, at,
             row["cluster_id"]))
        self._event(actor, "dispatch", dispatch_id,
                    "workflow_completed", {
                        "disposition": disposition, "reason": reason,
                        "cooldown_until": cooldown})
        self.db.commit()
        cluster = self._cluster_row(row["cluster_id"])
        deadline = self.cluster_effective_expiry(cluster)
        return {"dispatch_id": dispatch_id,
                "workflow_state": "completed",
                "disposition": disposition,
                "cluster_status": cluster_status,
                "cooldown_until": cooldown,
                "effective_expires_at": (
                    deadline.isoformat(timespec="seconds")
                    if deadline else None)}
