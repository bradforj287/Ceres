#!/usr/bin/env python3
"""Fully agentic consolidator: primary Ceres Lite POC path.

Boundaries: contract.py is the runtime-neutral agent contract;
this module is the durable core/tool executor; runtime_adapter.py
is the removable model-runtime accommodation.  The model chooses
retrieval and decisions; Python enforces atomic writes, eligibility,
cooldowns, one-open-workflow-per-cluster, and workflow identity.

Observers are write-only and never read Ceres Lite data.  The
consolidator consolidates active clusters only: expired records are
filtered before context, ranking, totals, and limits, and cannot be
joined, dispatched, deferred, or revived.  Archive/audit reads live
outside this tool surface.  The workflow system owns
investigation/execution; Ceres owns traces, clusters,
reinforcement/decay, and dispatch judgment.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta

try:
    from .contract import (DECISION_SCHEMA, PLAYBOOK,
                           TOOL_SPECS,
                           EnvelopeError, compact_history,
                           decisions_to_operations, summarize_result,
                           validate_operation_envelope)
    from .embeddings import blob_to_vec, centroid_blob, cosine
    from .runtime_adapter import ModelOutputError, ModelResponse
    from .runtime_adapter import parse_model_action

except ImportError:  # pragma: no cover - direct script imports
    from contract import (DECISION_SCHEMA, PLAYBOOK,
                          TOOL_SPECS,
                          EnvelopeError, compact_history,
                          decisions_to_operations, summarize_result,
                          validate_operation_envelope)
    from embeddings import blob_to_vec, centroid_blob, cosine
    from runtime_adapter import ModelOutputError, ModelResponse
    from runtime_adapter import parse_model_action


def _loads(raw, default):
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except Exception:
        return default


class ConsolidatorTools:
    """Comprehensive tools; code enforces invariants atomically."""

    def __init__(self, store, workflow_system=None):
        self.store = store
        self.workflow = workflow_system
        self.calls = []
        # Runner scope: None = unrestricted (direct tool use/tests).
        self.allowed_observation_ids = None
        self.allowed_decision_cluster_ids = None
        self.affected_cluster_ids = set()
        self._txn_depth = 0

    # -- read tools ----------------------------------------------------
    # Every model-facing read is active-only.  The store owns the one
    # active definition; filtering happens before ranking, limiting,
    # totals, pagination, and completeness claims.  There is no
    # include-expired option on this surface.
    def counts(self):
        active_clusters = self.store._active_cluster_rows()
        active_observations = self.store._active_observation_rows()
        active_ids = [r["id"] for r in active_clusters]
        by = lambda rows, col: {  # noqa: E731
            value: sum(1 for r in rows if r[col] == value)
            for value in sorted({r[col] for r in rows},
                                key=lambda v: str(v))}
        if active_ids:
            placeholders = ",".join("?" * len(active_ids))
            dispatches_by_state = {
                row[0]: row[1] for row in self.store.db.execute(
                    "SELECT workflow_state,COUNT(*) FROM dispatches "
                    f"WHERE cluster_id IN ({placeholders}) "
                    "GROUP BY workflow_state", active_ids)}
        else:
            dispatches_by_state = {}
        return {
            "observations_by_status": by(
                active_observations, "status"),
            "unclustered_active": sum(
                1 for r in active_observations
                if r["cluster_id"] is None),
            "clusters_by_status": by(active_clusters, "status"),
            "clusters_by_workflow_state": by(
                active_clusters, "workflow_state"),
            "dispatches_by_state": dispatches_by_state,
            "active_clusters": len(active_clusters),
            "outstanding": self.outstanding_counts(),
        }

    def _awaiting_rows(self):
        # Decision index prefilters; effective activity still checked
        # in Python before any count/limit is derived.
        rows = [r for r in self.store.db.execute(
                    "SELECT * FROM clusters "
                    "WHERE decision_state='awaiting' "
                    "AND status!='expired' "
                    "ORDER BY updated_at DESC,id")
                if self.store.is_cluster_active(r)
                and not r["dispatch_reserved_key"]
                and r["workflow_state"] in (None, "completed")]
        return rows

    def _reserved_rows(self):
        return [r for r in self.store.db.execute(
                    "SELECT * FROM clusters "
                    "WHERE status!='expired' "
                    "AND dispatch_reserved_key IS NOT NULL "
                    "ORDER BY updated_at DESC,id")
                if self.store.is_cluster_active(r)]

    def outstanding_counts(self):
        return {
            "unclustered": len(self.store._active_pending_rows()),
            "awaiting_judgment": len(self._awaiting_rows()),
            "reserved_dispatch": len(self._reserved_rows()),
        }

    def _mark_awaiting(self, cluster_id):
        self.affected_cluster_ids.add(cluster_id)
        # Terminal-but-active clusters become awaiting/open when fresh
        # evidence joins; expired clusters are never reopened.
        self.store.db.execute(
            "UPDATE clusters SET decision_state='awaiting',"
            "status=CASE WHEN status IN ('completed','dropped') "
            "THEN 'open' ELSE status END,"
            "decision_pending_since=COALESCE(decision_pending_since,?),"
            "dispatch_decision=NULL,dispatch_decision_reason=NULL,"
            "dispatch_decided_at=NULL WHERE id=? AND "
            "status!='expired' AND dispatch_reserved_key IS NULL AND "
            "(workflow_state IS NULL OR workflow_state='completed')",
            (self.store.now(), cluster_id))

    def _mark_decided(self, cluster_id, state="decided"):
        self.store.db.execute(
            "UPDATE clusters SET decision_state=?,"
            "decision_pending_since=NULL WHERE id=?",
            (state, cluster_id))

    def _compact_summary(self, row, similarity=None, overlap=None):
        d = dict(row)
        members = [r for r in self.store.db.execute(
            "SELECT * FROM observations WHERE cluster_id=? "
            "AND status='active' ORDER BY created_at,id", (d["id"],))
            if self.store.is_observation_active(r)]
        deadline = self.store.cluster_effective_expiry(row)
        out = {
            "id": d["id"], "alias": (d.get("guid") or d["id"])[:8],
            "guid": d.get("guid"),
            "summary": (d.get("representative_text") or "")[:240],
            "status": d.get("status"),
            "decision_state": d.get("decision_state"),
            "dispatch_decision": d.get("dispatch_decision"),
            "workflow_state": d.get("workflow_state"),
            "workflow_id": d.get("workflow_id"),
            "reinforcement": d.get("reinforcement"),
            "distinct_authors": d.get("distinct_authors"),
            "member_observation_ids": [m["id"] for m in members],
            "authors": sorted({m["author"] for m in members}),
            "cooldown_until": d.get("cooldown_until"),
            "expires_at": d.get("expires_at"),
            "effective_expires_at": (
                deadline.isoformat(timespec="seconds")
                if deadline else None),
        }
        if similarity is not None:
            out["similarity"] = round(similarity, 4)
        if overlap is not None:
            out["keyword_overlap"] = overlap
        return out

    def outstanding_work(self, limit=50):
        limit = max(1, int(limit))
        unclustered = [r["id"] for r in
                       self.store._active_pending_rows()][:limit]
        awaiting_rows = sorted(
            self._awaiting_rows(),
            key=lambda r: (r["decision_pending_since"] or
                           r["created_at"], r["id"]))[:limit]
        reserved_rows = sorted(
            self._reserved_rows(),
            key=lambda r: (r["dispatch_reserved_at"] or "", r["id"])
            )[:limit]
        counts = self.outstanding_counts()
        return {
            "counts": counts,
            "unclustered_observation_ids": unclustered,
            "awaiting_judgment": [
                self._compact_summary(r) for r in awaiting_rows],
            "reserved_dispatch": [{
                **self._compact_summary(r),
                "reserved_epoch": r["dispatch_reserved_epoch"],
                "reserved_key": r["dispatch_reserved_key"],
                "dispatch_id": r["dispatch_id"]}
                for r in reserved_rows],
            "returned": {
                "unclustered": len(unclustered),
                "awaiting_judgment": len(awaiting_rows),
                "reserved_dispatch": len(reserved_rows)},
            "complete": all(counts[k] <= limit for k in counts),
        }

    def _resolve_cluster_id(self, cluster_id):
        """Resolve only active clusters for model-facing operations."""
        if not cluster_id:
            return cluster_id
        active = self.store._active_cluster_rows()
        for row in active:
            if cluster_id in (row["id"], row["guid"]):
                return row["id"]
        rows = [r for r in active
                if r["guid"].startswith(str(cluster_id)) or
                str(cluster_id) in r["id"]]
        return rows[0]["id"] if len(rows) == 1 else cluster_id

    def _check_observation_scope(self, observation_id):
        if self.allowed_observation_ids is not None and                 observation_id not in self.allowed_observation_ids:
            raise ValueError("observation outside scoped batch")

    def _check_decision_scope(self, cluster_id):
        if self.allowed_decision_cluster_ids is None:
            return
        cid = self._resolve_cluster_id(cluster_id)
        if cid not in self.allowed_decision_cluster_ids and                 cid not in self.affected_cluster_ids:
            raise ValueError("cluster outside scoped decisions")

    def list_cluster_summaries(self, status=None, limit=200,
                               cursor=None):
        limit = max(1, int(limit))
        offset = int(cursor or 0)
        rows = self.store.list_clusters(status=status, limit=100000)
        total = len(rows)
        page = rows[offset:offset + limit]
        items = []
        for r in page:
            row = self.store._cluster_row(r["id"])
            items.append(self._compact_summary(row))
        next_cursor = offset + len(page)
        return {"total": total, "returned": len(items),
                "cursor": offset,
                "next_cursor": next_cursor if next_cursor < total else None,
                "complete": next_cursor >= total, "items": items}

    def search_meaning(self, query, k=10, cursor=None):
        k = max(1, int(k)); offset = int(cursor or 0)
        qvec = self.store.embedder.encode([query])[0]
        hits = []
        for r in self.store._active_cluster_rows():
            if not r["embedding"]:
                continue
            sim = cosine(blob_to_vec(r["embedding"]), qvec)
            hits.append((sim, r))
        hits.sort(key=lambda x: -x[0])
        page = hits[offset:offset + k]
        items = [self._compact_summary(r, similarity=sim)
                 for sim, r in page]
        next_cursor = offset + len(page)
        return {"total": len(hits), "returned": len(items),
                "cursor": offset,
                "next_cursor": next_cursor if next_cursor < len(hits) else None,
                "complete": next_cursor >= len(hits), "items": items}

    def search_keyword(self, query, k=10, cursor=None):
        k = max(1, int(k)); offset = int(cursor or 0)
        tokens = set(re.findall(r"[a-z0-9_]+", query.lower()))
        hits = []
        for r in self.store._active_cluster_rows():
            text = (r["representative_text"] or "").lower()
            member_text = " ".join(
                x["text"].lower() for x in self.store.db.execute(
                    "SELECT * FROM observations WHERE cluster_id=? "
                    "AND status='active'",
                    (r["id"],))
                if self.store.is_observation_active(x))
            overlap = len(tokens & set(re.findall(
                r"[a-z0-9_]+", text + " " + member_text)))
            if overlap:
                hits.append((overlap, r))
        hits.sort(key=lambda x: -x[0])
        page = hits[offset:offset + k]
        items = [self._compact_summary(r, overlap=overlap)
                 for overlap, r in page]
        next_cursor = offset + len(page)
        return {"total": len(hits), "returned": len(items),
                "cursor": offset,
                "next_cursor": next_cursor if next_cursor < len(hits) else None,
                "complete": next_cursor >= len(hits), "items": items}

    def search_identifier(self, identifier, limit=10, cursor=None):
        """Exact raw active-observation identifier lookup."""
        return self.store.search_identifier(
            identifier, limit=limit, cursor=cursor)

    def inspect_cluster(self, cluster_id):
        c = self.store.get_cluster(self._resolve_cluster_id(cluster_id))
        if not c:
            return {"error": "cluster unavailable"}
        c["prior_workflow_outcomes"] = self.prior_workflow_outcomes(
            c["id"])
        return c

    def inspect_observation(self, observation_id):
        return self.store.get_observation(observation_id) or {
            "error": "observation unavailable"}

    def prior_workflow_outcomes(self, cluster_id):
        c = self.store.get_cluster(self._resolve_cluster_id(cluster_id))
        if not c:
            return {"error": "cluster unavailable"}
        dispatches = [dict(r) for r in self.store.db.execute(
            "SELECT id,epoch,title,rationale,workflow_id,"
            "workflow_state,disposition,idempotency_key,"
            "outcome_reason,next_review_at,reserved_at,"
            "dispatched_at,outcome_at,created_at,updated_at "
            "FROM dispatches WHERE cluster_id=? ORDER BY epoch",
            (c["id"],))]
        events = self.store.list_cluster_history(c["id"])
        return {"cluster_id": c["id"], "cluster_status": c["status"],
                "workflow_state": c.get("workflow_state"),
                "disposition": c.get("disposition"),
                "cooldown_until": c.get("cooldown_until"),
                "expires_at": c.get("expires_at"),
                "effective_expires_at": c.get("effective_expires_at"),
                "dispatch_epoch": c.get("dispatch_epoch"),
                "reserved_epoch": c.get("dispatch_reserved_epoch"),
                "reserved_key": c.get("dispatch_reserved_key"),
                "dispatches": dispatches,
                "events": events[-10:],
                "events_total": len(events)}

    # -- executor-internal mutations ----------------------------------
    # submit_decisions is the only model-facing write.  The methods
    # below are executor internals: they never appear in TOOL_SPECS,
    # and call() rejects them as unknown tools.  Each logical
    # operation and its receipt commit in one transaction (see
    # _apply_operations); a rejected operation leaves no partial
    # change.  Standalone calls (fixture seeding, reconciliation)
    # commit their own unit of work.
    def _commit_standalone(self):
        if not self._txn_depth:
            self.store.db.commit()

    def _refresh_cluster(self, cluster_id):
        active = self.store.db.execute(
            "SELECT * FROM observations WHERE cluster_id=? "
            "AND status='active' ORDER BY created_at,id",
            (cluster_id,)).fetchall()
        authors = {r["author"] for r in active}
        latest = max(
            [(r["confirmed_at"] or r["created_at"]) for r in active],
            default=self.store.now())
        expires = (datetime.fromisoformat(
            latest.replace("Z", "+00:00")) + timedelta(
                days=self.store.decay["cluster_ttl_days"])).isoformat(
                    timespec="seconds")
        emb = centroid_blob([blob_to_vec(r["embedding"])
                             for r in active if r["embedding"]])
        # Evidence refresh never revives an expired cluster and never
        # moves a terminal suppression deadline.
        self.store.db.execute(
            "UPDATE clusters SET reinforcement=?,distinct_authors=?,"
            "expires_at=?,embedding=COALESCE(?,embedding),"
            "updated_at=? WHERE id=? AND status!='expired'",
            (len(active), len(authors), expires, emb, self.store.now(),
             cluster_id))

    def _active_unclustered(self, observation_id):
        self._check_observation_scope(observation_id)
        o = self.store.db.execute(
            "SELECT * FROM observations WHERE id=?",
            (observation_id,)).fetchone()
        if not o or not self.store.is_observation_active(o):
            raise ValueError("observation unavailable")
        if o["cluster_id"]:
            raise ValueError("observation already clustered")
        return o

    def _join_cluster(self, observation_id, cluster_id, reason=""):
        self._active_unclustered(observation_id)
        resolved = self._resolve_cluster_id(cluster_id)
        c = self.store.db.execute(
            "SELECT * FROM clusters WHERE id=?",
            (resolved,)).fetchone()
        if not c or not self.store.is_cluster_active(c):
            raise ValueError("cluster unavailable")
        self.store.db.execute(
            "UPDATE observations SET cluster_id=? WHERE id=?",
            (c["id"], observation_id))
        self._refresh_cluster(c["id"])
        self._mark_awaiting(c["id"])
        self.store._event("agentic-consolidator", "observation",
                       observation_id, "joined_cluster",
                       {"cluster_id": c["id"], "reason": reason})
        self._commit_standalone()
        return self.inspect_cluster(c["id"])

    def _create_cluster(self, observation_id, summary, reason=""):
        self._active_unclustered(observation_id)
        if not summary or not str(summary).strip():
            raise ValueError("create requires summary")
        cid = "cluster:" + str(uuid.uuid4())
        guid = str(uuid.uuid4())
        evidence = self.store._observation_row(observation_id)
        base = evidence["confirmed_at"] or evidence["created_at"]
        expires = (datetime.fromisoformat(
            base.replace("Z", "+00:00")) + timedelta(
                days=self.store.decay["cluster_ttl_days"])).isoformat(
                    timespec="seconds")
        self.store.db.execute(
            "INSERT INTO clusters(id,representative_text,embedding,"
            "embedding_model,reinforcement,distinct_authors,"
            "status,expires_at,created_at,updated_at,guid) "
            "VALUES(?,?,?,?,1,1,'open',?,?,?,?)",
            (cid, summary, self.store._embed(summary),
             self.store.embedder.name, expires,
             self.store.now(), self.store.now(), guid))
        self.store.db.execute(
            "UPDATE observations SET cluster_id=? WHERE id=?",
            (cid, observation_id))
        self._refresh_cluster(cid)
        self._mark_awaiting(cid)
        self.store._event("agentic-consolidator", "cluster", cid,
                       "created", {"observation_id": observation_id,
                                   "summary": summary,
                                   "reason": reason})
        self._commit_standalone()
        return self.inspect_cluster(cid)

    def _defer(self, cluster_id, reason):
        if not reason or not str(reason).strip():
            return {"error": "defer requires a specific reason"}
        self._check_decision_scope(cluster_id)
        c = self.store.get_cluster(self._resolve_cluster_id(cluster_id))
        if not c:
            return {"error": "cluster unavailable"}
        self.store.db.execute(
            "UPDATE clusters SET dispatch_decision='defer',"
            "dispatch_decision_reason=?,dispatch_decided_at=?,"
            "updated_at=? WHERE id=?",
            (reason, self.store.now(), self.store.now(), c["id"]))
        self._mark_decided(c["id"], "decided")
        self.store._event("agentic-consolidator", "cluster", c["id"],
                       "dispatch_deferred", {"reason": reason})
        self._commit_standalone()
        return {"cluster_id": c["id"], "decision": "defer",
                "reason": reason}

    def _reserve_dispatch(self, cluster_id, title, rationale):
        """Reserve a dispatch epoch for an eligible cluster.

        Cluster owns dispatch retries: epoch + idempotency key are
        reserved on the cluster BEFORE any remote workflow call and
        reused after restart/crash, so retries cannot create two
        workflows.  Eligibility is enforced here, at dispatch time:
        scope, expiry, cooldown, post-outcome recurrence, and one
        open workflow per cluster.  Ineligible clusters get an error
        result and no reservation.
        """
        if not rationale or not str(rationale).strip():
            return {"error": "dispatch requires specific rationale"}
        self._check_decision_scope(cluster_id)
        resolved = self._resolve_cluster_id(cluster_id)
        c = self.store.db.execute(
            "SELECT * FROM clusters WHERE id=?",
            (resolved,)).fetchone()
        if not c or not self.store.is_cluster_active(c):
            return {"decision": "unavailable",
                    "error": "cluster unavailable"}
        c = dict(c)
        if c["workflow_state"] in ("open", "not_yet"):
            return {"cluster_id": c["id"], "decision": "already_open",
                    "workflow_id": c["workflow_id"],
                    "epoch": c["dispatch_epoch"],
                    "idempotency_key": c["idempotency_key"]}
        if c["dispatch_reserved_key"]:
            # Crash/restart reuse: same epoch/key/dispatch.
            return {"cluster_id": c["id"], "decision": "reserved",
                    "dispatch_id": c["dispatch_id"],
                    "epoch": c["dispatch_reserved_epoch"],
                    "idempotency_key": c["dispatch_reserved_key"],
                    "reused_reservation": True}
        open_dispatch = self.store.db.execute(
            "SELECT id,workflow_id FROM dispatches WHERE cluster_id=? "
            "AND workflow_state IN ('reserved','open','not_yet') "
            "ORDER BY epoch LIMIT 1", (c["id"],)).fetchone()
        if open_dispatch:
            return {"cluster_id": c["id"], "decision": "already_open",
                    "workflow_id": open_dispatch["workflow_id"],
                    "dispatch_id": open_dispatch["id"]}
        if c["cooldown_until"] and self.store.now() < c["cooldown_until"]:
            return {"cluster_id": c["id"], "decision": "cooldown",
                    "cooldown_until": c["cooldown_until"],
                    "error": "cluster in cooldown"}
        if c["workflow_state"] == "completed" and c["outcome_at"]:
            # Recurrence counts evidence confirmed at the source
            # strictly after closure, not evidence merely delivered
            # after closure.  Ordinary traces fall back to creation
            # time when no confirmation was supplied.  Externally
            # keyed traces are excluded: their confirmed_at is
            # mutable freshness state, and a rescan is never new
            # independent evidence.
            new_obs = self.store.db.execute(
                "SELECT COUNT(*) FROM observations WHERE "
                "cluster_id=? AND status='active' "
                "AND external_namespace IS NULL "
                "AND external_link_id IS NULL "
                "AND COALESCE(confirmed_at,created_at)>?",
                (c["id"], c["outcome_at"])).fetchone()[0]
            need = self.store.decay["recurrence_new_observations"] \
                if c["disposition"] == "done" else 1
            if new_obs < need:
                return {"cluster_id": c["id"],
                        "decision": "insufficient_recurrence",
                        "new_observations_since_outcome": new_obs,
                        "needed": need,
                        "error": "not enough post-outcome evidence"}
        epoch = int(c["dispatch_epoch"] or 0) + 1
        guid = c["guid"] or c["id"]
        key = f"cluster:{guid}:epoch:{epoch}"
        dispatch_id = f"dispatch:{guid}:epoch:{epoch}"
        members = [r[0] for r in self.store.db.execute(
            "SELECT id FROM observations WHERE cluster_id=? AND "
            "status='active' ORDER BY created_at,id", (c["id"],))]
        if not members:
            return {"cluster_id": c["id"], "decision": "empty",
                    "error": "cluster has no active observations"}
        self.store.db.execute(
            "INSERT INTO dispatches(id,cluster_id,epoch,"
            "idempotency_key,title,rationale,"
            "observation_ids_json,workflow_state,reserved_at,"
            "created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,'reserved',?,?,?)",
            (dispatch_id, c["id"], epoch, key, title, rationale,
             json.dumps(members), self.store.now(),
             self.store.now(), self.store.now()))
        self.store.db.execute(
            "UPDATE clusters SET decision_state='reserved',"
            "dispatch_id=?,dispatch_reserved_epoch=?,"
            "dispatch_reserved_key=?,dispatch_reserved_at=?,"
            "dispatch_decision='dispatch',"
            "dispatch_decision_reason=?,dispatch_decided_at=?,"
            "updated_at=? WHERE id=?",
            (dispatch_id, epoch, key, self.store.now(), rationale,
             self.store.now(), self.store.now(), c["id"]))
        self.store._event("agentic-consolidator", "cluster", c["id"],
                       "dispatch_reserved",
                       {"dispatch_id": dispatch_id, "epoch": epoch,
                        "idempotency_key": key,
                        "rationale": rationale})
        self._commit_standalone()
        return {"cluster_id": c["id"], "decision": "reserved",
                "dispatch_id": dispatch_id, "epoch": epoch,
                "idempotency_key": key, "reused_reservation": False}

    def _dispatch(self, cluster_id, title, rationale,
                  after_remote_create=None):
        reserved = self._reserve_dispatch(cluster_id, title, rationale)
        if reserved.get("error") or \
                reserved.get("decision") == "already_open":
            return reserved
        dispatch_id = reserved["dispatch_id"]
        # Payload carries reserved key; remote creation is idempotent.
        payload = self.store.dispatch_payload(dispatch_id)
        payload["idempotency_key"] = reserved["idempotency_key"]
        payload["cluster_id"] = reserved["cluster_id"]
        if self.workflow is None:
            return {**reserved, "payload": payload,
                    "workflow_id": None,
                    "note": "reserved; no workflow system attached"}
        created = self.workflow.create_workflow_item(payload)
        if after_remote_create is not None:
            after_remote_create(created)  # crash-injection hook for tests
        ok = self.store.record_dispatch(
            dispatch_id, created["workflow_id"])
        self._mark_decided(reserved["cluster_id"], "dispatched")
        self._commit_standalone()
        return {**reserved, "client_id": reserved["idempotency_key"],
                "dispatched": ok,
                "workflow_id": created["workflow_id"],
                "idempotent_replay": created.get("idempotent_replay"),
                "payload": payload}

    # -- operation executor (internal; submit_decisions is the API) ---
    def _apply_operations(self, operations, batch_id=None,
                          after_remote_create=None):
        """Apply validated operations from one decision submission.

        Local refs resolve to durable cluster IDs.  Each logical
        operation and its receipt commit together in one transaction:
        a rejected operation leaves no partial change (a failed
        two-observation create assigns neither observation), and a
        restart/retry of the same batch completes rejected or pending
        work exactly once.  Applied operations return
        already_applied and never replay a side effect.  Dependents
        of a failed create are rejected; independent operations
        persist.  Dispatch reservations commit locally before any
        external workflow call.
        """
        try:
            operations = validate_operation_envelope(operations)
        except EnvelopeError as exc:
            # Whole-envelope structural validation happens before any
            # mutation or receipt persistence.
            return exc.as_dict()
        canonical = json.dumps(operations, sort_keys=True, default=str)
        batch_id = batch_id or "batch:" + hashlib.sha256(
            canonical.encode()).hexdigest()[:24]
        refs = {}
        failed_refs = set()
        assigned_in_batch = {}
        receipts = []
        external_dispatches = []  # (receipt_index, cluster_id, title, reason)

        def op_identity(index, op):
            if op.get("op_id"):
                return str(op["op_id"])
            return "op:" + hashlib.sha256(json.dumps(
                {"batch_id": batch_id, "index": index, "op": op},
                sort_keys=True, default=str).encode()).hexdigest()[:24]

        def save_receipt(receipt, op):
            # Caller owns the transaction: receipt commits together
            # with the operation it describes.
            self.store.db.execute(
                "INSERT INTO consolidation_operations(op_id,batch_id,"
                "op_index,kind,payload_json,status,result_json,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(op_id) DO UPDATE SET status=excluded.status,"
                "result_json=excluded.result_json,"
                "updated_at=excluded.updated_at",
                (receipt["op_id"], batch_id, receipt["index"],
                 receipt["kind"], json.dumps(op, default=str),
                 receipt["status"],
                 json.dumps(receipt, default=str),
                 self.store.now(), self.store.now()))

        def resolve_target(op):
            target = op.get("target")
            if target in refs:
                return refs[target]
            if target in failed_refs:
                raise ValueError(f"dependent on failed ref {target}")
            return self._resolve_cluster_id(target)

        def validate_observations(obs_ids):
            if not obs_ids:
                raise ValueError("operation requires observation(s)")
            for oid in obs_ids:
                if oid in assigned_in_batch:
                    raise ValueError(
                        f"observation {oid} assigned twice in batch")
                self._active_unclustered(oid)

        for index, op in enumerate(operations):
            kind = op["kind"]
            op_id = op_identity(index, op)
            receipt = {"op_id": op_id, "batch_id": batch_id,
                       "index": index, "kind": kind,
                       "ref": op.get("ref"), "status": "pending"}
            existing = self.store.db.execute(
                "SELECT status,result_json FROM "
                "consolidation_operations WHERE op_id=?",
                (op_id,)).fetchone()
            if existing and existing[0] in ("applied", "already_applied"):
                prior = _loads(existing[1], {})
                receipt.update(prior)
                receipt["status"] = "already_applied"
                if receipt.get("cluster_id") and op.get("ref"):
                    refs[op["ref"]] = receipt["cluster_id"]
                if receipt.get("cluster_id") and not \
                        self.store.is_cluster_active(
                            receipt["cluster_id"]):
                    # Durable receipt remains for audit, but an
                    # expired identity does not re-enter model-visible
                    # tool results on replay/resume.
                    receipt.pop("cluster_id", None)
                    receipt.pop("observation_ids", None)
                    receipt.pop("workflow_id", None)
                    receipt.pop("dispatch_id", None)
                    receipt.pop("idempotency_key", None)
                for oid in op.get("observations") or []:
                    assigned_in_batch[oid] = receipt.get("cluster_id")
                receipts.append(receipt)
                continue
            if existing and existing[0] == "pending" and \
                    kind == "dispatch":
                # Reservation committed in an earlier attempt; only
                # the external phase remains.  Reuse the same
                # epoch/key so retry cannot duplicate the workflow.
                prior = _loads(existing[1], {})
                receipt.update(prior)
                receipt["status"] = "pending"
                receipts.append(receipt)
                external_dispatches.append(
                    (len(receipts) - 1, receipt["cluster_id"],
                     op["title"], op["reason"]))
                continue
            # New, previously rejected, or pending non-dispatch work:
            # (re-)execute atomically.  A rejected operation left no
            # partial change, so retrying it is safe.
            affected_before = set(self.affected_cluster_ids)
            try:
                self.store.db.execute("BEGIN IMMEDIATE")
                self._txn_depth += 1
                try:
                    reason = op["reason"]
                    if kind == "create":
                        obs_ids = op["observations"]
                        validate_observations(obs_ids)
                        created = self._create_cluster(
                            obs_ids[0], op["summary"], reason)
                        cid = created["id"]
                        for oid in obs_ids[1:]:
                            self._join_cluster(oid, cid, reason)
                        receipt.update(status="applied", cluster_id=cid,
                                       observation_ids=obs_ids)
                    elif kind == "join":
                        obs_ids = op["observations"]
                        validate_observations(obs_ids)
                        cid = resolve_target(op)
                        if not cid:
                            raise ValueError("join requires target")
                        for oid in obs_ids:
                            cid = self._join_cluster(
                                oid, cid, reason)["id"]
                        receipt.update(status="applied", cluster_id=cid,
                                       observation_ids=obs_ids)
                    elif kind == "defer":
                        out = self._defer(resolve_target(op), reason)
                        if out.get("error"):
                            raise ValueError(out["error"])
                        receipt.update(status="applied",
                                       cluster_id=out["cluster_id"],
                                       decision="defer", reason=reason)
                    elif kind == "dispatch":
                        cid = resolve_target(op)
                        # Local phase only: reserve epoch/key and the
                        # pending receipt in this same transaction.
                        reserved = self._reserve_dispatch(
                            cid, op["title"], reason)
                        if reserved.get("error"):
                            raise ValueError(reserved["error"])
                        receipt.update(
                            status="pending",
                            cluster_id=reserved["cluster_id"],
                            decision=reserved.get("decision"),
                            dispatch_id=reserved.get("dispatch_id"),
                            epoch=reserved.get("epoch"),
                            idempotency_key=reserved.get(
                                "idempotency_key"),
                            workflow_id=reserved.get("workflow_id"),
                            reason=reason)
                        if reserved.get("decision") == "already_open":
                            receipt["status"] = "applied"
                    else:  # pragma: no cover - envelope gate
                        raise ValueError(
                            f"unknown operation kind {kind!r}")
                    save_receipt(receipt, op)
                    self.store.db.commit()
                except Exception:
                    self.store.db.rollback()
                    raise
                finally:
                    self._txn_depth -= 1
            except Exception as e:
                # No partial change survived the rollback; record the
                # rejection on its own so retry state is durable.
                self.affected_cluster_ids = affected_before
                receipt.update(status="rejected", error=str(e))
                if op.get("ref"):
                    failed_refs.add(op["ref"])
                self.store.db.execute("BEGIN IMMEDIATE")
                try:
                    save_receipt(receipt, op)
                    self.store.db.commit()
                except Exception:
                    self.store.db.rollback()
                    raise
                receipts.append(receipt)
                continue
            if op.get("ref") and receipt.get("cluster_id"):
                refs[op["ref"]] = receipt["cluster_id"]
            for oid in op.get("observations") or []:
                assigned_in_batch[oid] = receipt.get("cluster_id")
            receipts.append(receipt)
            if kind == "dispatch" and receipt["status"] == "pending":
                external_dispatches.append(
                    (len(receipts) - 1, receipt["cluster_id"],
                     op["title"], op["reason"]))

        # External phase: all local assignments/reservations committed.
        for receipt_index, cid, title, reason in external_dispatches:
            receipt = receipts[receipt_index]
            try:
                out = self._dispatch(
                    cid, title, reason,
                    after_remote_create=after_remote_create)
                if out.get("error"):
                    receipt.update(status="pending", error=out["error"])
                elif out.get("workflow_id"):
                    receipt.update(status="applied",
                                   workflow_id=out["workflow_id"],
                                   decision="dispatch",
                                   idempotent_replay=out.get(
                                       "idempotent_replay"))
                elif out.get("decision") == "already_open":
                    receipt.update(status="applied",
                                   decision="already_open",
                                   workflow_id=out.get("workflow_id"))
                else:
                    receipt.update(status="pending",
                                   decision="reserved",
                                   note=out.get("note"))
            except Exception as e:
                # Reservation persists; next invocation reconciles with
                # the same epoch/key.  Never a duplicate workflow.
                receipt.update(status="pending",
                               error=f"{type(e).__name__}: {e}")
            self.store.db.execute("BEGIN IMMEDIATE")
            try:
                save_receipt(receipt, operations[receipt_index])
                self.store.db.commit()
            except Exception:
                self.store.db.rollback()
                raise

        # ``refs`` is executor-private resolution state: dependents
        # in this batch may need a durable ID even when replaying an
        # operation whose cluster has since expired.  Only mappings
        # to currently active clusters cross the model-facing
        # boundary; expired IDs remain only in durable receipts /
        # archive audit records.
        public_refs = {
            ref: cluster_id for ref, cluster_id in refs.items()
            if self.store.is_cluster_active(cluster_id)}
        return {"batch_id": batch_id, "receipts": receipts,
                "refs": public_refs,
                "applied": sum(r["status"] == "applied" for r in receipts),
                "already_applied": sum(
                    r["status"] == "already_applied" for r in receipts),
                "rejected": sum(r["status"] == "rejected" for r in receipts),
                "pending": sum(r["status"] == "pending" for r in receipts),
                "outstanding": self.outstanding_counts()}


    def submit_decisions(self, decisions, batch_id=None,
                         after_remote_create=None):
        """Canonical structured-decision entry point.

        Translates one decision per issue to validated core
        operations.  Structural errors reject the whole envelope
        before mutation; semantic failures retain per-operation
        receipts and dependency handling in the executor.
        """
        try:
            operations, unresolved = decisions_to_operations(decisions)
        except EnvelopeError as exc:
            return {**exc.as_dict(), "unresolved": []}
        if not operations:
            return {"batch_id": batch_id, "receipts": [],
                    "unresolved": unresolved, "applied": 0,
                    "already_applied": 0, "rejected": 0, "pending": 0,
                    "outstanding": self.outstanding_counts()}
        result = self._apply_operations(
            operations, batch_id=batch_id,
            after_remote_create=after_remote_create)
        result["unresolved"] = unresolved
        result["decisions"] = len(decisions)
        return result

    def call(self, name, args):
        args = dict(args or {})
        fn = getattr(self, name, None)
        if name not in TOOL_SPECS or fn is None or name == "finish":
            result = {"error": f"unknown tool {name}"}
        else:
            try:
                result = fn(**args)
            except TypeError as e:
                result = {"error": f"bad args for {name}: {e}"}
            except Exception as e:
                result = {"error": f"{type(e).__name__}: {e}"}
        self.calls.append({"tool": name, "args": args,
                           "result": result})
        return result


class ScriptedModel:
    """Deterministic model stand-in: actions are the model's choices.

    Used for tests and for stronger-agent experiments where a human/
    hosted agent authors the action sequence.  Labelled honestly in
    reports; it does not prove a local model chooses well.
    """

    def __init__(self, actions):
        self.actions = list(actions)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if not self.actions:
            return json.dumps({"tool": "finish",
                               "args": {"summary": "script exhausted"},
                               "reason": "no scripted actions left"})
        action = self.actions.pop(0)
        return action if isinstance(action, str) else json.dumps(action)


class AgenticConsolidator:
    """Agent-controlled loop over bounded outstanding work.

    The runner prepares context once, then lets the agent choose
    retrieval or structured decisions.  Resource ceilings are runner
    configuration, stated to the agent outside the canonical playbook.
    """

    def __init__(self, store, model, workflow_system=None,
                 max_unclustered=20, max_tool_calls=60,
                 max_model_calls=60, token_budget=120000,
                 playbook=None, max_pending=None,
                 summary_context_limit=32, history_max_chars=20000,
                 max_parse_retries=2, pass_index=0, run_id=None,
                 output_token_limit=None):
        self.store = store
        self.model = model
        self.tools = ConsolidatorTools(store, workflow_system)
        self.max_unclustered = max_unclustered
        self.max_pending = max_pending or max_unclustered
        self.max_tool_calls = max_tool_calls
        self.max_model_calls = max_model_calls
        self.token_budget = token_budget
        self.summary_context_limit = summary_context_limit
        self.history_max_chars = history_max_chars
        self.max_parse_retries = max_parse_retries
        self.pass_index = pass_index
        self.run_id = run_id or f"run:{uuid.uuid4()}"
        self.output_token_limit = output_token_limit or getattr(
            model, "max_tokens", None)
        self.playbook = playbook or PLAYBOOK

    def _batch(self):
        rows = self.store._active_pending_rows()
        batch = [{
            key: r[key] for key in (
                "id", "text", "author", "created_at", "confirmed_at",
                "repository", "path", "revision", "location_kind",
                "line_range", "symbol", "task_context")}
            for r in rows[:self.max_unclustered]]
        return batch, len(rows)

    def _awaiting_ids(self):
        rows = sorted(
            self.tools._awaiting_rows(),
            key=lambda r: (r["decision_pending_since"] or
                           r["created_at"], r["id"]))
        return [r["id"] for r in rows[:self.max_pending]]

    def _reserved_rows(self):
        return sorted(
            self.tools._reserved_rows(),
            key=lambda r: (r["dispatch_reserved_at"] or "", r["id"]))

    def _reconcile_reserved(self):
        """Retry reserved dispatches with same epoch/key, no model."""
        recovered = []
        if self.tools.workflow is None:
            return recovered
        for row in self._reserved_rows():
            title_row = self.store.db.execute(
                "SELECT title FROM dispatches WHERE id=?",
                (row["dispatch_id"],)).fetchone()
            title = title_row[0] if title_row else \
                row["representative_text"]
            rationale = row["dispatch_decision_reason"] or \
                "reserved dispatch reconciliation"
            saved = self.tools.allowed_decision_cluster_ids
            self.tools.allowed_decision_cluster_ids = None
            try:
                out = self.tools._dispatch(row["id"], title, rationale)
            except Exception as e:
                out = {"cluster_id": row["id"], "error": str(e)}
            finally:
                self.tools.allowed_decision_cluster_ids = saved
            recovered.append({
                "cluster_id": row["id"],
                "workflow_id": out.get("workflow_id"),
                "idempotency_key": row["dispatch_reserved_key"],
                "epoch": row["dispatch_reserved_epoch"],
                "error": out.get("error")})
        return recovered

    def _scoped_outstanding(self, batch_ids, selected_awaiting,
                            unresolved_ids=()):
        remaining_obs = []
        for oid in batch_ids:
            if oid in unresolved_ids:
                continue
            row = self.store._observation_row(oid)
            if row and not row["cluster_id"] and \
                    self.store.is_observation_active(row):
                remaining_obs.append(oid)
        scope_clusters = set(selected_awaiting) | \
            self.tools.affected_cluster_ids
        awaiting, reserved = [], []
        for cid in sorted(scope_clusters):
            row = self.store._cluster_row(cid)
            if not row or not self.store.is_cluster_active(row):
                continue
            if row["dispatch_reserved_key"]:
                reserved.append(cid)
            elif row["decision_state"] == "awaiting" and \
                    row["workflow_state"] in (None, "completed"):
                awaiting.append(cid)
        return {"remaining_observation_ids": remaining_obs,
                "awaiting_cluster_ids": awaiting,
                "reserved_cluster_ids": reserved}

    def _prepared_context(self, batch, total_unclustered,
                          selected_awaiting, reserved_ids):
        """Prepare evidence once with explicit completeness.

        Empty, complete, and partial active-cluster context are
        three different states and are labelled as such.  Expired
        records are filtered before summaries, outcomes, totals, and
        completeness are computed.  When summaries fit the configured
        context limit, all active summaries (and outcome state needed
        for safe dispatch) are supplied up front.
        """
        summaries = self.tools.list_cluster_summaries(
            limit=max(1, self.summary_context_limit))
        complete = summaries["complete"]
        outcomes = {}
        if complete:
            for item in summaries["items"]:
                if item.get("workflow_state") or \
                        item.get("cooldown_until") or \
                        item.get("status") in (
                            "dropped", "completed"):
                    outcomes[item["id"]] = \
                        self.tools.prior_workflow_outcomes(item["id"])
        awaiting_items = []
        for cid in selected_awaiting:
            row = self.store._cluster_row(cid)
            if row and self.store.is_cluster_active(row):
                awaiting_items.append(self.tools._compact_summary(row))
        return {
            "counts": self.tools.counts(),
            "selected_observations": batch,
            "selected_observation_count": len(batch),
            "total_unclustered": total_unclustered,
            "observations_complete": len(batch) >= total_unclustered,
            "awaiting_judgment": awaiting_items,
            "reserved_dispatch_cluster_ids": reserved_ids,
            "active_clusters": {
                "state": ("empty" if summaries["total"] == 0 else
                          "complete" if complete else "partial"),
                "total": summaries["total"],
                "returned": summaries["returned"],
                "next_cursor": summaries["next_cursor"],
                "complete": complete,
                "summaries": summaries["items"],
                "prior_outcomes": outcomes,
                "prior_outcomes_complete": complete,
            },
            "budgets": {
                "max_model_calls": self.max_model_calls,
                "max_tool_calls": self.max_tool_calls,
                "approx_token_budget": self.token_budget,
                "output_token_limit_per_response":
                    self.output_token_limit,
                "summary_context_limit": self.summary_context_limit,
            },
        }

    def run(self):
        # Record expiry that is already effective before selecting
        # candidates.  Reads/mutations also evaluate deadlines
        # directly, so correctness never depends on this sweep.
        # Context is rebuilt from live records on every invocation;
        # no saved prompt, cache, or prior tool history is reused.
        self.store.expire_due()
        recovered = self._reconcile_reserved()
        selected_awaiting = self._awaiting_ids()
        if selected_awaiting:
            batch = []
            total_unclustered = self.tools.outstanding_counts()[
                "unclustered"]
        else:
            batch, total_unclustered = self._batch()
        batch_ids = [o["id"] for o in batch]
        total_awaiting = self.tools.outstanding_counts()[
            "awaiting_judgment"]
        reserved_ids = [r["id"] for r in self._reserved_rows()]
        self.tools.allowed_observation_ids = set(batch_ids)
        self.tools.allowed_decision_cluster_ids = \
            set(selected_awaiting) | set(reserved_ids)
        context = self._prepared_context(
            batch, total_unclustered, selected_awaiting, reserved_ids)
        transcript, receipts, diagnostics = [], [], []
        unresolved = []
        unresolved_ids = set()
        approx_tokens = model_calls = finish_rejections = 0
        parse_retries = 0
        parse_notice = ""
        paused = summary = None

        def result(paused_value, summary_value):
            scoped = self._scoped_outstanding(
                batch_ids, selected_awaiting, unresolved_ids)
            return {
                "run_id": self.run_id, "pass_index": self.pass_index,
                "batch": batch_ids,
                "deferred_unclustered": max(
                    0, total_unclustered - len(batch)),
                "remaining_unclustered_in_batch":
                    scoped["remaining_observation_ids"],
                "selected_awaiting_cluster_ids": selected_awaiting,
                "scoped_outstanding": scoped,
                "outstanding": self.tools.outstanding_counts(),
                "pending_counts": self.tools.outstanding_counts(),
                "recovered_reserved": recovered,
                "receipts": receipts, "unresolved": unresolved,
                "finish_rejections": finish_rejections,
                "model_calls": model_calls,
                "tool_calls": [{"tool": c["tool"], "args": c["args"]}
                               for c in self.tools.calls],
                "transcript": transcript,
                "diagnostics": diagnostics,
                "prepared_context": {
                    k: v for k, v in context.items()
                    if k != "selected_observations"},
                "approx_tokens": approx_tokens,
                "paused": paused_value, "summary": summary_value,
                "playbook": self.playbook,
                "decision_schema": DECISION_SCHEMA}

        if not batch and not selected_awaiting and not reserved_ids:
            return result(None, "idle: no outstanding work")

        tool_specs = dict(TOOL_SPECS)
        read_tools = {"counts", "list_cluster_summaries",
                      "search_meaning", "search_keyword",
                      "inspect_cluster", "inspect_observation",
                      "search_identifier",
                      "prior_workflow_outcomes", "outstanding_work"}

        while True:
            scoped = self._scoped_outstanding(
                batch_ids, selected_awaiting, unresolved_ids)
            if model_calls >= self.max_model_calls:
                paused = "model_call_budget"; break
            if len(self.tools.calls) >= self.max_tool_calls:
                paused = "tool_call_budget"; break
            if approx_tokens >= self.token_budget:
                paused = "token_budget"; break
            remaining_batch = [o for o in batch if o["id"] in scoped[
                "remaining_observation_ids"]]
            awaiting_items = []
            for cid in scoped["awaiting_cluster_ids"]:
                row = self.store._cluster_row(cid)
                if row and self.store.is_cluster_active(row):
                    awaiting_items.append(
                        self.tools._compact_summary(row))
            live_context = self._prepared_context(
                remaining_batch, total_unclustered,
                scoped["awaiting_cluster_ids"],
                scoped["reserved_cluster_ids"])
            history, omitted = compact_history(
                transcript, self.history_max_chars)
            visible_reads = {
                (record.get("tool"), json.dumps(
                    record.get("args") or {}, sort_keys=True,
                    default=str))
                for record in history if record.get("tool") in read_tools
                and not (record.get("result") or {}).get("error")}
            turn_context = {
                **live_context,
                "selected_observations": remaining_batch,
                "awaiting_judgment": awaiting_items,
                "reserved_dispatch_cluster_ids":
                    scoped["reserved_cluster_ids"],
                "outstanding_counts": self.tools.outstanding_counts(),
                "budgets_remaining": {
                    "model_calls": self.max_model_calls - model_calls,
                    "tool_calls":
                        self.max_tool_calls - len(self.tools.calls),
                    "approx_tokens":
                        max(0, self.token_budget - approx_tokens),
                    "output_token_limit_per_response":
                        self.output_token_limit},
            }
            prompt = (
                self.playbook + "\n\nTools:\n" +
                "\n".join(f"- {v}" for v in tool_specs.values()) +
                "\n\nPrepared context (completeness is explicit):\n" +
                json.dumps(turn_context, default=str,
                           separators=(",", ":")) +
                "\nAction history (complete records only):\n" +
                json.dumps(history, default=str,
                           separators=(",", ":")) +
                (parse_notice or "") +
                "\nChoose next action: retrieve selectively for "
                "missing evidence, or submit structured decisions "
                "together when evidence is sufficient. Exactly one "
                "JSON object only.")
            if approx_tokens + max(1, len(prompt) // 4) > \
                    self.token_budget and model_calls:
                paused = "token_budget"; break
            approx_tokens += max(1, len(prompt) // 4)
            outstanding_before = self.tools.outstanding_counts()
            diagnostic = {
                "run_id": self.run_id, "pass": self.pass_index,
                "turn": model_calls + 1,
                "prompt_sha256": hashlib.sha256(
                    prompt.encode()).hexdigest(),
                "prompt_chars": len(prompt),
                "requested_max_tokens": self.output_token_limit,
                "effective_max_tokens": "unknown",
                "outstanding_before": outstanding_before,
                "history_omitted_records": omitted,
                "retry": bool(parse_notice)}
            try:
                raw = self.model(prompt)
            except Exception as exc:
                diagnostic.update(
                    error=f"{type(exc).__name__}: {exc}",
                    finish_reason=None,
                    outstanding_after=self.tools.outstanding_counts())
                diagnostics.append(diagnostic)
                paused = "model_unavailable"
                break
            model_calls += 1
            if isinstance(raw, ModelResponse):
                diagnostic.update(raw.diagnostics)
                raw_text = raw.text
            elif isinstance(raw, dict) and "text" in raw:
                diagnostic.update(raw.get("diagnostics") or {})
                raw_text = raw["text"]
            else:
                raw_text = str(raw)
                diagnostic.setdefault("finish_reason", None)
                diagnostic.setdefault("http_status", None)
            approx_tokens += max(1, len(raw_text) // 4)
            diagnostic["response_chars"] = len(raw_text)
            try:
                action = parse_model_action(raw_text)
            except ModelOutputError as exc:
                category = exc.category
                if diagnostic.get("finish_reason") == "length":
                    category = "length"
                diagnostic.update(
                    parse_outcome="rejected", parse_category=category,
                    parse_error=str(exc), parse_offset=exc.offset,
                    operation_count=0,
                    outstanding_after=self.tools.outstanding_counts())
                transcript.append({
                    "error": "unparseable_model_output",
                    "category": category, "offset": exc.offset,
                    "raw_excerpt": raw_text[:500]})
                if parse_retries < self.max_parse_retries:
                    parse_retries += 1
                    diagnostic["retry_decision"] = "retry_with_notice"
                    parse_notice = (
                        "\n\nRetry instruction: previous response "
                        f"failed category={category} "
                        f"offset={exc.offset}. "
                        + exc.correction() +
                        " Accepted operations from earlier turns are "
                        "durable; do not replay them. Pending work "
                        "is preserved in the prepared context.")
                    diagnostics.append(diagnostic)
                    continue
                diagnostic["retry_decision"] = "pause"
                diagnostics.append(diagnostic)
                paused = "unparseable_model_output"
                break
            parse_retries = 0
            parse_notice = ""
            tool = action.get("tool")
            args = action.get("args") or {}
            reason = action.get("reason", "")
            diagnostic.update(parse_outcome="accepted", tool=tool)
            if tool == "submit_decisions":
                diagnostic["operation_count"] = len(
                    args.get("decisions") or [])
            else:
                diagnostic["operation_count"] = 1 if tool else 0

            if tool == "finish":
                scoped = self._scoped_outstanding(
                    batch_ids, selected_awaiting, unresolved_ids)
                blockers = {k: v for k, v in scoped.items() if v}
                if blockers:
                    finish_rejections += 1
                    transcript.append({
                        "tool": "finish", "args": args,
                        "reason": reason,
                        "result": {"error": "premature_finish",
                                   "scoped_outstanding": scoped}})
                    diagnostic["validation_outcome"] = \
                        "premature_finish_rejected"
                    diagnostic["outstanding_after"] = \
                        self.tools.outstanding_counts()
                    diagnostics.append(diagnostic)
                    if finish_rejections >= 2:
                        paused = "premature_finish"
                        summary = args.get("summary", "")
                        break
                    continue
                summary = args.get("summary", "")
                transcript.append({"tool": "finish", "args": args,
                                   "reason": reason})
                diagnostic["validation_outcome"] = "accepted"
                diagnostic["outstanding_after"] = \
                    self.tools.outstanding_counts()
                diagnostics.append(diagnostic)
                if total_unclustered > len(batch):
                    paused = "batch_cap"
                elif total_awaiting > len(selected_awaiting):
                    paused = "pending_cap"
                break

            if tool in read_tools:
                read_key = (tool, json.dumps(
                    args, sort_keys=True, default=str))
                if read_key in visible_reads:
                    tool_result = {
                        "error": "duplicate_read",
                        "hint": "prior complete result is still "
                                "visible in action history; act, "
                                "request different evidence, or finish"}
                else:
                    tool_result = self.tools.call(tool, args)
            else:
                tool_result = self.tools.call(tool, args)
            if isinstance(tool_result, dict):
                receipts.extend(tool_result.get("receipts") or [])
                for item in tool_result.get("unresolved") or []:
                    unresolved.append(item)
                    unresolved_ids.update(
                        item.get("observation_ids") or [])
                diagnostic["validation_outcome"] = (
                    tool_result.get("error_category") or
                    ("error" if tool_result.get("error") else "accepted"))
                if tool_result.get("offset") is not None:
                    diagnostic["parse_offset"] = tool_result["offset"]
            transcript.append({
                "tool": tool, "args": args, "reason": reason,
                "result": summarize_result(tool_result)})
            diagnostic["outstanding_after"] = \
                self.tools.outstanding_counts()
            diagnostics.append(diagnostic)
        return result(paused, summary)

