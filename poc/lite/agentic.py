#!/usr/bin/env python3
"""Fully agentic consolidator: primary Ceres Lite POC path.

The model is given a persistent playbook, a bounded batch of
unclustered observations, and comprehensive tools.  It chooses the
next tool, inspects the result, and revises its approach until the
batch is complete or a bound pauses it.  Tool sequence is under
agent control; Python enforces atomic writes, eligibility,
cooldowns, one-open-workflow-per-cluster, and workflow identity.

The older fixed-sequence Consolidator in core.py remains only as a
comparison baseline.  Observers are write-only and never read Ceres
data.  The workflow system owns investigation/execution; Ceres owns
traces, clusters, reinforcement/decay, and dispatch judgment.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta

try:
    import kg as kgmod
except ImportError:  # pragma: no cover
    from . import kg as kgmod

PLAYBOOK = """\
You are the Ceres Lite consolidator agent. Your two jobs:
1. Cluster the bounded batch of unclustered observations given to you.
2. Decide, per affected cluster, whether to dispatch a workflow item
   now or defer, with a specific evidence-based reason.

Persistent playbook:
- Be economical: one retrieval pass, then act. If complete summaries
  are in context, do not search per observation. Do not re-list or
  re-search what you already saw this pass. At most one search per
  distinct issue before acting on clear results.
- Check counts first. If active cluster summaries fit comfortably
  (roughly <=30), read them together before searching. If many,
  search by meaning/keyword instead of listing everything.
- If a match is unclear, try another search (meaning, then keyword,
  or vice versa) and inspect original traces before deciding.
- Ask separately: same maintenance issue? Do the claims agree, or
  are they competing/opposing? Preserve competing claims in separate
  clusters; never merge opposing claims into one signal.
- Count independent support separately from repeated reports by the
  same author. Reinforcement is evidence, not a dispatch threshold.
- A high-impact singleton in a quiet area may merit dispatch. A
  heavily repeated weak/cosmetic signal may merit deferral.
- Corroborated concrete cleanup with no prior workflow normally
  merits dispatch; deferral needs a specific blocker, not caution.
- Also disposition affected high-reinforcement undispatched
  clusters you encounter: repeated weak/cosmetic signals should be
  explicitly deferred with reason, not silently ignored.
- Before dispatching a pre-existing cluster, check prior workflow
  outcomes including expired/suppressed/completed/no_action; a
  cluster you just created has none. Explain why it merits a slot.
- Embeddings are first-class retrieval tools, not decisions. You may
  cluster without semantic search when summaries suffice.
- Bias false splits over false merges.
- Before finish, dispatch or defer every cluster you created or
  joined in this pass, with a specific reason.
- Finish only when every batch observation is clustered, or pause
  explicitly when a bound is reached. Unfinished observations stay
  unclustered for the next pass.

Batching (primary path): include dispatch/defer for affected
clusters in the same batch whenever judgment is clear. Submit
straightforward cases in ONE apply_consolidation turn using ONLY
this line protocol (no JSON, no prose):
apply_consolidation <batch-id>
create|new1|O1,O2|summary|reason
join|O3|C42|reason
preserve_competing|O4|C42|summary|reason
dispatch|new1|title|reason
defer|C42|reason
update_summary|C42|summary|reason
Local refs resolve to durable cluster IDs in code. Cluster targets
may use the short alias from summaries. Leave ambiguous observations
pending and request more evidence with read tools. Batches <=3
operations, summaries/titles <=8 words, reasons <=6 words. Receipts
report applied / already_applied / rejected / pending per operation.

For non-batch tools reply with exactly one JSON object:
{"tool": "<tool name>", "args": {...}, "reason": "<why this tool now>"}
Use {"tool": "finish", "args": {"summary": "..."}, "reason": "..."}
only when scoped outstanding work is decided. No prose outside the
JSON object or batch lines.
"""

SINGLE_ACTION_PLAYBOOK = PLAYBOOK.split("Batching (primary path):")[0] + """Reply with exactly one JSON object per turn:
{"tool": "<tool name>", "args": {...}, "reason": "<why this tool now>"}
Use {"tool": "finish", "args": {"summary": "..."}, "reason": "..."}
only when scoped outstanding work is decided. No prose outside JSON.
"""

TOOL_SPECS = {
    "counts": "counts() -> observation/cluster/workflow counts by state",
    "list_cluster_summaries": (
        "list_cluster_summaries(status?, limit?, cursor?) -> "
        "{total,returned,next_cursor,complete,items[compact]}"),
    "search_meaning": "search_meaning(query, k?) -> {total,returned,complete,items[compact]}",
    "search_keyword": "search_keyword(query, k?) -> {total,returned,complete,items[compact]}",
    "inspect_cluster": "inspect_cluster(cluster_id) -> summary + traces",
    "inspect_observation": "inspect_observation(observation_id)",
    "prior_workflow_outcomes": (
        "prior_workflow_outcomes(cluster_id) -> epochs/outcomes incl. "
        "expired/suppressed"),
    "join_cluster": (
        "join_cluster(observation_id, cluster_id, reason)"),
    "create_cluster": (
        "create_cluster(observation_id, summary, reason)"),
    "preserve_competing": (
        "preserve_competing(observation_id, competing_cluster_id, "
        "summary, reason) -> new separate cluster linked as competing"),
    "update_summary": "update_summary(cluster_id, summary, reason)",
    "dispatch": (
        "dispatch(cluster_id, title, rationale) -> reserve epoch/key, "
        "create workflow item if workflow system attached"),
    "defer": "defer(cluster_id, reason) -> record deferral decision",
    "outstanding_work": (
        "outstanding_work(limit?) -> unclustered / awaiting-judgment / "
        "reserved-dispatch counts and compact items"),
    "apply_consolidation": (
        "apply_consolidation(operations, batch_id?) -> receipts; "
        "operations kinds create/join/preserve_competing/"
        "update_summary/dispatch/defer with local refs"),
    "finish": "finish(summary)",
}


def _loads(raw, default):
    try:
        v = json.loads(raw or "")
        return v if isinstance(v, type(default)) else default
    except Exception:
        return default



def parse_model_action(raw):
    text = str(raw).strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and lines[0].startswith("apply_consolidation"):
        batch_id = lines[0].split(maxsplit=1)[1] if len(
            lines[0].split(maxsplit=1)) > 1 else "batch"
        operations = []
        for line in lines[1:]:
            parts = [part.strip() for part in line.split("|")]
            if parts and parts[0] == "create" and len(parts) >= 3:
                parts[2] = [x.strip() for x in parts[2].split(",")
                            if x.strip()]
            operations.append(parts)
        if not operations:
            raise ValueError("empty batch")
        return {"tool": "apply_consolidation",
                "args": {"batch_id": batch_id,
                         "operations": operations},
                "reason": "batch"}
    action = json.loads(text[text.index("{"):text.rindex("}") + 1])
    if not isinstance(action, dict) or not action.get("tool"):
        raise ValueError("missing tool")
    return action

class ConsolidatorTools:
    """Comprehensive tools; code enforces invariants atomically."""

    def __init__(self, kg, workflow_system=None):
        self.kg = kg
        self.workflow = workflow_system
        self.calls = []
        # Runner scope: None = unrestricted (direct tool use/tests).
        self.allowed_observation_ids = None
        self.allowed_decision_cluster_ids = None
        self.affected_cluster_ids = set()
        self.batching = True

    # -- read tools ----------------------------------------------------
    def counts(self):
        q = lambda sql: self.kg.db.execute(sql).fetchone()[0]  # noqa
        by = lambda table, col: {r[0]: r[1] for r in self.kg.db.execute(  # noqa
            f"SELECT {col},COUNT(*) FROM {table} GROUP BY {col}")}
        return {
            "observations_by_status": by("observations", "status"),
            "unclustered_active": q(
                "SELECT COUNT(*) FROM observations WHERE "
                "status='active' AND cluster_id IS NULL"),
            "clusters_by_status": by("clusters", "status"),
            "clusters_by_workflow_state": by("clusters", "workflow_state"),
            "work_by_status": by("work_items", "status"),
            "active_clusters": q(
                "SELECT COUNT(*) FROM clusters WHERE status IN "
                "('open','dispatched','dropped')"),
            "outstanding": self.outstanding_counts(),
        }

    def outstanding_counts(self):
        q = lambda sql: self.kg.db.execute(sql).fetchone()[0]  # noqa
        return {
            "unclustered": q(
                "SELECT COUNT(*) FROM observations WHERE "
                "status='active' AND cluster_id IS NULL"),
            "awaiting_judgment": q(
                "SELECT COUNT(*) FROM clusters WHERE "
                "decision_state='awaiting' AND status='open' AND "
                "dispatch_reserved_key IS NULL AND "
                "(workflow_state IS NULL OR workflow_state='completed')"),
            "reserved_dispatch": q(
                "SELECT COUNT(*) FROM clusters WHERE "
                "dispatch_reserved_key IS NOT NULL"),
        }

    def _evidence_hash(self, cluster_id):
        ids = [r[0] for r in self.kg.db.execute(
            "SELECT id FROM observations WHERE cluster_id=? AND "
            "status IN ('active','duplicate') ORDER BY id",
            (cluster_id,))]
        return hashlib.sha256(
            "\n".join(ids).encode()).hexdigest()[:16]

    def _mark_awaiting(self, cluster_id):
        self.affected_cluster_ids.add(cluster_id)
        self.kg.db.execute(
            "UPDATE clusters SET decision_state='awaiting',"
            "decision_evidence_hash=?,"
            "decision_pending_since=COALESCE(decision_pending_since,?),"
            "dispatch_decision=NULL,dispatch_decision_reason=NULL,"
            "dispatch_decided_at=NULL WHERE id=? AND "
            "dispatch_reserved_key IS NULL AND "
            "(workflow_state IS NULL OR workflow_state='completed')",
            (self._evidence_hash(cluster_id), self.kg.now(),
             cluster_id))

    def _mark_decided(self, cluster_id, state="decided"):
        self.kg.db.execute(
            "UPDATE clusters SET decision_state=?,"
            "decision_evidence_hash=?,decision_pending_since=NULL "
            "WHERE id=?",
            (state, self._evidence_hash(cluster_id), cluster_id))

    def _compact_summary(self, row, similarity=None, overlap=None):
        d = dict(row)
        members = self.kg.db.execute(
            "SELECT id,author FROM observations WHERE cluster_id=? "
            "AND status IN ('active','duplicate') ORDER BY id",
            (d["id"],)).fetchall()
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
            "member_observation_ids": [m[0] for m in members],
            "authors": sorted({m[1] for m in members}),
            "cooldown_until": d.get("cooldown_until"),
            "expires_at": d.get("expires_at"),
        }
        if similarity is not None:
            out["similarity"] = round(similarity, 4)
        if overlap is not None:
            out["keyword_overlap"] = overlap
        return out

    def outstanding_work(self, limit=50):
        limit = max(1, int(limit))
        unclustered = [r[0] for r in self.kg.db.execute(
            "SELECT id FROM observations WHERE status='active' AND "
            "cluster_id IS NULL ORDER BY created_at,id LIMIT ?",
            (limit,))]
        awaiting_rows = self.kg.db.execute(
            "SELECT * FROM clusters WHERE decision_state='awaiting' "
            "AND status='open' AND dispatch_reserved_key IS NULL AND "
            "(workflow_state IS NULL OR workflow_state='completed') "
            "ORDER BY COALESCE(decision_pending_since,created_at),id "
            "LIMIT ?", (limit,)).fetchall()
        reserved_rows = self.kg.db.execute(
            "SELECT * FROM clusters WHERE "
            "dispatch_reserved_key IS NOT NULL ORDER BY "
            "dispatch_reserved_at,id LIMIT ?", (limit,)).fetchall()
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
                "work_id": r["work_id"]} for r in reserved_rows],
            "returned": {
                "unclustered": len(unclustered),
                "awaiting_judgment": len(awaiting_rows),
                "reserved_dispatch": len(reserved_rows)},
            "complete": all(
                counts[k] <= limit for k in counts),
        }

    def _resolve_cluster_id(self, cluster_id):
        if not cluster_id:
            return cluster_id
        row = self.kg.db.execute(
            "SELECT id FROM clusters WHERE id=? OR guid=?",
            (cluster_id, cluster_id)).fetchone()
        if row:
            return row[0]
        rows = self.kg.db.execute(
            "SELECT id FROM clusters WHERE guid LIKE ? OR id LIKE ?",
            (str(cluster_id) + "%", "%" + str(cluster_id) + "%")).fetchall()
        return rows[0][0] if len(rows) == 1 else cluster_id

    def _check_observation_scope(self, observation_id):
        if self.allowed_observation_ids is not None and \
                observation_id not in self.allowed_observation_ids:
            raise ValueError(
                f"observation {observation_id} outside scoped batch")

    def _check_decision_scope(self, cluster_id):
        if self.allowed_decision_cluster_ids is None:
            return
        cid = self._resolve_cluster_id(cluster_id)
        if cid not in self.allowed_decision_cluster_ids and \
                cid not in self.affected_cluster_ids:
            raise ValueError(
                f"cluster {cluster_id} outside scoped decisions")

    def _cluster_summary(self, row):
        d = dict(row)
        d.pop("embedding", None)
        members = self.kg.db.execute(
            "SELECT id,author,created_at,status FROM observations "
            "WHERE cluster_id=? ORDER BY created_at,id",
            (d["id"],)).fetchall()
        d["member_observation_ids"] = [m[0] for m in members]
        d["authors"] = sorted({m[1] for m in members})
        return d

    def list_cluster_summaries(self, status=None, limit=200,
                               cursor=None):
        limit = max(1, int(limit))
        offset = int(cursor or 0)
        rows = self.kg.list_clusters(status=status, limit=100000)
        total = len(rows)
        page = rows[offset:offset + limit]
        items = []
        for r in page:
            row = self.kg.db.execute(
                "SELECT * FROM clusters WHERE id=?",
                (r["id"],)).fetchone()
            items.append(self._compact_summary(row))
        next_cursor = offset + len(page)
        return {"total": total, "returned": len(items),
                "cursor": offset,
                "next_cursor": next_cursor if next_cursor < total else None,
                "complete": next_cursor >= total, "items": items}

    def search_meaning(self, query, k=10):
        k = max(1, int(k))
        qvec = self.kg.embedder.encode([query])[0]
        hits = []
        for r in self.kg.db.execute(
                "SELECT * FROM clusters WHERE embedding IS NOT NULL"):
            sim = float(kgmod.blob_to_vec(r["embedding"]) @ qvec)
            hits.append((sim, r))
        hits.sort(key=lambda x: -x[0])
        items = [self._compact_summary(r, similarity=sim)
                 for sim, r in hits[:k]]
        return {"total": len(hits), "returned": len(items),
                "next_cursor": None, "complete": len(items) >= len(hits),
                "items": items}

    def search_keyword(self, query, k=10):
        k = max(1, int(k))
        tokens = set(re.findall(r"[a-z0-9_]+", query.lower()))
        hits = []
        for r in self.kg.db.execute("SELECT * FROM clusters"):
            text = (r["representative_text"] or "").lower()
            member_text = " ".join(
                x[0].lower() for x in self.kg.db.execute(
                    "SELECT text FROM observations WHERE cluster_id=?",
                    (r["id"],)))
            overlap = len(tokens & set(re.findall(
                r"[a-z0-9_]+", text + " " + member_text)))
            if overlap:
                hits.append((overlap, r))
        hits.sort(key=lambda x: -x[0])
        items = [self._compact_summary(r, overlap=overlap)
                 for overlap, r in hits[:k]]
        return {"total": len(hits), "returned": len(items),
                "next_cursor": None, "complete": len(items) >= len(hits),
                "items": items}

    def inspect_cluster(self, cluster_id):
        c = self.kg.get_cluster(self._resolve_cluster_id(cluster_id))
        if not c:
            return {"error": f"no cluster {cluster_id}"}
        c["prior_workflow_outcomes"] = self.prior_workflow_outcomes(
            c["id"])
        return c

    def inspect_observation(self, observation_id):
        return self.kg.get_observation(observation_id) or {
            "error": f"no observation {observation_id}"}

    def prior_workflow_outcomes(self, cluster_id):
        c = self.kg.get_cluster(self._resolve_cluster_id(cluster_id))
        if not c:
            return {"error": f"no cluster {cluster_id}"}
        work = [dict(r) for r in self.kg.db.execute(
            "SELECT id,title,status,dispatch_state,workflow_id,"
            "dispatch_epoch,idempotency_key,external_outcome,"
            "rejection_reason,cooldown_until,dispatch_rationale,"
            "created_at,updated_at FROM work_items WHERE cluster_id=? "
            "ORDER BY created_at,id", (c["id"],))]
        return {"cluster_id": c["id"], "cluster_status": c["status"],
                "workflow_state": c.get("workflow_state"),
                "disposition": c.get("disposition"),
                "cooldown_until": c.get("cooldown_until"),
                "expires_at": c.get("expires_at"),
                "dispatch_epoch": c.get("dispatch_epoch"),
                "reserved_epoch": c.get("dispatch_reserved_epoch"),
                "reserved_key": c.get("dispatch_reserved_key"),
                "work_items": work,
                "events": self.kg.list_cluster_history(c["id"])[-10:],
                "events_total": len(self.kg.list_cluster_history(c["id"]))}

    # -- write tools (atomic, invariant-enforcing) ---------------------
    def _refresh_cluster(self, cluster_id):
        rows = self.kg.db.execute(
            "SELECT * FROM observations WHERE cluster_id=? "
            "ORDER BY created_at,id", (cluster_id,)).fetchall()
        active = [r for r in rows if r["status"] in
                  ("active", "duplicate")]
        authors = {r["author"] for r in active}
        latest = max([r["created_at"] for r in active],
                     default=self.kg.now())
        expires = (datetime.fromisoformat(
            latest.replace("Z", "+00:00")) + timedelta(
                days=self.kg.decay["cluster_ttl_days"])).isoformat(
                    timespec="seconds")
        # Representative embedding = member centroid.
        emb = None
        vecs = [kgmod.blob_to_vec(r["embedding"]) for r in active
                if r["embedding"]]
        if vecs:
            import numpy as np
            centroid = np.mean(vecs, axis=0)
            norm = float(np.linalg.norm(centroid)) or 1.0
            emb = kgmod.vec_to_blob(centroid / norm)
        self.kg.db.execute(
            "UPDATE clusters SET reinforcement=?,distinct_authors=?,"
            "expires_at=?,embedding=COALESCE(?,embedding),"
            "status=CASE WHEN status='expired' THEN 'open' ELSE status END,"
            "updated_at=? WHERE id=?",
            (len(active), len(authors), expires, emb, self.kg.now(),
             cluster_id))

    def join_cluster(self, observation_id, cluster_id, reason=""):
        self._check_observation_scope(observation_id)
        self.kg.db.execute("BEGIN IMMEDIATE")
        try:
            o = self.kg.db.execute(
                "SELECT * FROM observations WHERE id=?",
                (observation_id,)).fetchone()
            resolved = self._resolve_cluster_id(cluster_id)
            c = self.kg.db.execute(
                "SELECT * FROM clusters WHERE id=?",
                (resolved,)).fetchone()
            if not o or o["status"] != "active":
                raise ValueError("observation not active")
            if o["cluster_id"]:
                raise ValueError(
                    f"observation already clustered in {o['cluster_id']}")
            if not c:
                raise ValueError("no such cluster")
            self.kg.db.execute(
                "UPDATE observations SET cluster_id=? WHERE id=?",
                (c["id"], observation_id))
            self._refresh_cluster(c["id"])
            self._mark_awaiting(c["id"])
            self.kg._event("agentic-consolidator", "observation",
                           observation_id, "joined_cluster",
                           {"cluster_id": c["id"], "reason": reason})
            self.kg.db.commit()
        except Exception:
            self.kg.db.rollback()
            raise
        return self.inspect_cluster(c["id"])

    def create_cluster(self, observation_id, summary, reason=""):
        self._check_observation_scope(observation_id)
        if not summary or not str(summary).strip():
            raise ValueError("create_cluster requires summary")
        self.kg.db.execute("BEGIN IMMEDIATE")
        try:
            o = self.kg.db.execute(
                "SELECT * FROM observations WHERE id=?",
                (observation_id,)).fetchone()
            if not o or o["status"] != "active":
                raise ValueError("observation not active")
            if o["cluster_id"]:
                raise ValueError(
                    f"observation already clustered in {o['cluster_id']}")
            cid = "cluster:" + str(uuid.uuid4())
            guid = str(uuid.uuid4())
            expires = (datetime.fromisoformat(
                self.kg.now().replace("Z", "+00:00")) + timedelta(
                    days=self.kg.decay["cluster_ttl_days"])).isoformat(
                        timespec="seconds")
            self.kg.db.execute(
                "INSERT INTO clusters(id,representative_text,embedding,"
                "embedding_model,entity_id,reinforcement,distinct_authors,"
                "status,expires_at,created_at,updated_at,guid) "
                "VALUES(?,?,?,?,?,1,1,'open',?,?,?,?)",
                (cid, summary, self.kg._embed(summary),
                 self.kg.embedder.name, o["entity_id"], expires,
                 self.kg.now(), self.kg.now(), guid))
            self.kg.db.execute(
                "UPDATE observations SET cluster_id=? WHERE id=?",
                (cid, observation_id))
            self._refresh_cluster(cid)
            self._mark_awaiting(cid)
            self.kg._event("agentic-consolidator", "cluster", cid,
                           "created", {"observation_id": observation_id,
                                       "summary": summary,
                                       "reason": reason})
            self.kg.db.commit()
        except Exception:
            self.kg.db.rollback()
            raise
        return self.inspect_cluster(cid)

    def preserve_competing(self, observation_id, competing_cluster_id,
                           summary, reason=""):
        created = self.create_cluster(observation_id, summary, reason)
        other = self.kg.get_cluster(self._resolve_cluster_id(competing_cluster_id))
        if not other:
            return {"error": "competing cluster not found",
                    "created": created}
        # Link dispute both ways on representative observations.
        mine = created["observations"][0]["id"]
        theirs = other["observations"][0]["id"] if other["observations"] \
            else None
        if theirs:
            for a, b in ((mine, theirs), (theirs, mine)):
                r = self.kg.db.execute(
                    "SELECT disputed_with_json FROM observations "
                    "WHERE id=?", (a,)).fetchone()
                disputes = _loads(r[0], [])
                if not any(d.get("id") == b for d in disputes):
                    disputes.append({"id": b, "blocks_work": True,
                                     "reason": reason or "competing claim"})
                self.kg.db.execute(
                    "UPDATE observations SET disputed_with_json=? "
                    "WHERE id=?", (json.dumps(disputes), a))
            self.kg._event("agentic-consolidator", "cluster",
                           created["id"], "competing_cluster_preserved",
                           {"competing_cluster_id": other["id"],
                            "reason": reason})
            self.kg.db.commit()
        return {"created": self.inspect_cluster(created["id"]),
                "competing_cluster_id": other["id"]}

    def update_summary(self, cluster_id, summary, reason=""):
        c = self.kg.get_cluster(self._resolve_cluster_id(cluster_id))
        if not c:
            return {"error": f"no cluster {cluster_id}"}
        self.kg.db.execute(
            "UPDATE clusters SET representative_text=?,embedding=?,"
            "embedding_model=?,updated_at=? WHERE id=?",
            (summary, self.kg._embed(summary), self.kg.embedder.name,
             self.kg.now(), c["id"]))
        self.affected_cluster_ids.add(c["id"])
        self.kg._event("agentic-consolidator", "cluster", c["id"],
                       "summary_updated", {"summary": summary,
                                           "reason": reason})
        self.kg.db.commit()
        return self.inspect_cluster(c["id"])

    def defer(self, cluster_id, reason):
        if not reason or not str(reason).strip():
            return {"error": "defer requires a specific reason"}
        self._check_decision_scope(cluster_id)
        c = self.kg.get_cluster(self._resolve_cluster_id(cluster_id))
        if not c:
            return {"error": f"no cluster {cluster_id}"}
        self.affected_cluster_ids.add(c["id"])
        self.kg.db.execute(
            "UPDATE clusters SET dispatch_decision='defer',"
            "dispatch_decision_reason=?,dispatch_decided_at=?,"
            "updated_at=? WHERE id=?",
            (reason, self.kg.now(), self.kg.now(), c["id"]))
        self._mark_decided(c["id"], "decided")
        self.kg._event("agentic-consolidator", "cluster", c["id"],
                       "dispatch_deferred", {"reason": reason})
        self.kg.db.commit()
        return {"cluster_id": c["id"], "decision": "defer",
                "reason": reason}

    def reserve_dispatch(self, cluster_id, title, rationale):
        """Cluster owns dispatch retries.

        Atomically reserve epoch + idempotency key on the cluster
        BEFORE any remote workflow call.  Reuse the reservation after
        restart/crash.  Two work rows for one cluster cannot create
        two workflows: reservation/open state lives on the cluster.
        """
        if not rationale or not str(rationale).strip():
            return {"error": "dispatch requires specific rationale"}
        self._check_decision_scope(cluster_id)
        self.kg.db.execute("BEGIN IMMEDIATE")
        try:
            resolved = self._resolve_cluster_id(cluster_id)
            c = self.kg.db.execute(
                "SELECT * FROM clusters WHERE id=?",
                (resolved,)).fetchone()
            if not c:
                raise ValueError("no such cluster")
            c = dict(c)
            if c["workflow_state"] in ("open", "not_yet") and \
                    c["workflow_id"]:
                self.kg.db.commit()
                return {"cluster_id": c["id"], "decision": "already_open",
                        "workflow_id": c["workflow_id"],
                        "epoch": c["dispatch_epoch"],
                        "idempotency_key": c["idempotency_key"]}
            if c["dispatch_reserved_key"]:
                # Crash/restart reuse: same epoch/key, same work row.
                wid = c["work_id"]
                self.kg.db.commit()
                return {"cluster_id": c["id"], "decision": "reserved",
                        "work_id": wid,
                        "epoch": c["dispatch_reserved_epoch"],
                        "idempotency_key": c["dispatch_reserved_key"],
                        "reused_reservation": True}
            if c["cooldown_until"] and self.kg.now() < c["cooldown_until"]:
                self.kg.db.commit()
                return {"cluster_id": c["id"], "decision": "cooldown",
                        "cooldown_until": c["cooldown_until"],
                        "error": "cluster in cooldown"}
            if c["status"] in ("dropped", "completed") and \
                    c["outcome_at"]:
                new_obs = self.kg.db.execute(
                    "SELECT COUNT(*) FROM observations WHERE "
                    "cluster_id=? AND created_at>?",
                    (c["id"], c["outcome_at"])).fetchone()[0]
                need = self.kg.decay["recurrence_new_observations"] \
                    if c["status"] == "completed" else 1
                if new_obs < need:
                    self.kg.db.commit()
                    return {"cluster_id": c["id"],
                            "decision": "insufficient_recurrence",
                            "new_observations_since_outcome": new_obs,
                            "needed": need,
                            "error": "not enough post-outcome evidence"}
            epoch = int(c["dispatch_epoch"] or 0) + 1
            guid = c["guid"] or c["id"]
            key = f"cluster:{guid}:epoch:{epoch}"
            # Cluster owns dispatch: reuse its existing candidate work
            # row if present; otherwise one row per cluster epoch.
            # A second work row for the same cluster never gets its
            # own workflow -- reservation/open state lives here.
            existing_work = self.kg.db.execute(
                "SELECT id FROM work_items WHERE cluster_id=? AND "
                "status IN ('proposed','ready','blocked') "
                "ORDER BY created_at,id LIMIT 1", (c["id"],)).fetchone()
            wid = existing_work[0] if existing_work else \
                f"work:cluster-{guid}-epoch-{epoch}"
            members = [r[0] for r in self.kg.db.execute(
                "SELECT id FROM observations WHERE cluster_id=? AND "
                "status='active' ORDER BY created_at,id", (c["id"],))]
            if existing_work:
                self.kg.db.execute(
                    "UPDATE work_items SET dispatch_rationale=?,"
                    "dispatch_epoch=?,idempotency_key=?,updated_at=? "
                    "WHERE id=?", (rationale, epoch, key,
                                   self.kg.now(), wid))
            elif not self.kg.db.execute(
                    "SELECT id FROM work_items WHERE id=?",
                    (wid,)).fetchone():
                self.kg.db.execute(
                    "INSERT INTO work_items(id,type,title,description,"
                    "status,preconditions,entity_id,created_by,created_at,"
                    "updated_at,embedding,embedding_model,generation,"
                    "identity_key,justified_by_json,depends_on_json,"
                    "blocked_by_json,cluster_id,dispatch_rationale,"
                    "dispatch_epoch,idempotency_key) VALUES"
                    "(?,?,?,?, 'ready','[]',?,?,?,?,?,?,1,?,?,'[]','[]',"
                    "?,?,?,?)",
                    (wid, "investigation", title, c["representative_text"],
                     c["entity_id"], "agentic-consolidator",
                     self.kg.now(), self.kg.now(),
                     self.kg._embed(title), self.kg.embedder.name,
                     key, json.dumps(members), c["id"], rationale,
                     epoch, key))
            self.affected_cluster_ids.add(c["id"])
            self.kg.db.execute(
                "UPDATE clusters SET decision_state='reserved',"
                "work_id=?,dispatch_reserved_epoch=?,"
                "dispatch_reserved_key=?,dispatch_reserved_at=?,"
                "dispatch_decision='dispatch',"
                "dispatch_decision_reason=?,dispatch_decided_at=?,"
                "updated_at=? WHERE id=?",
                (wid, epoch, key, self.kg.now(), rationale,
                 self.kg.now(), self.kg.now(), c["id"]))
            self.kg._event("agentic-consolidator", "cluster", c["id"],
                           "dispatch_reserved",
                           {"work_id": wid, "epoch": epoch,
                            "idempotency_key": key,
                            "rationale": rationale})
            self.kg.db.commit()
            return {"cluster_id": c["id"], "decision": "reserved",
                    "work_id": wid, "epoch": epoch,
                    "idempotency_key": key, "reused_reservation": False}
        except Exception:
            self.kg.db.rollback()
            raise

    def dispatch(self, cluster_id, title, rationale,
                 after_remote_create=None):
        reserved = self.reserve_dispatch(cluster_id, title, rationale)
        if reserved.get("error") or \
                reserved.get("decision") == "already_open":
            return reserved
        wid = reserved["work_id"]
        # Payload carries reserved key; remote creation is idempotent.
        payload = self.kg.dispatch_payload(wid)
        payload["idempotency_key"] = reserved["idempotency_key"]
        payload["cluster_id"] = reserved["cluster_id"]
        if self.workflow is None:
            return {**reserved, "payload": payload,
                    "workflow_id": None,
                    "note": "reserved; no workflow system attached"}
        created = self.workflow.create_workflow_item(payload)
        if after_remote_create is not None:
            after_remote_create(created)  # crash-injection hook for tests
        ok = self.kg.dispatch_work(wid, created["workflow_id"],
                                   rationale=rationale)
        # dispatch_work recomputes epoch/key from cluster guid; align
        # reservation fields with the now-open workflow.
        self.kg.db.execute(
            "UPDATE clusters SET dispatch_reserved_epoch=NULL,"
            "dispatch_reserved_key=NULL,dispatch_reserved_at=NULL "
            "WHERE id=?", (reserved["cluster_id"],))
        self._mark_decided(reserved["cluster_id"], "dispatched")
        self.kg.db.commit()
        return {**reserved, "client_id": reserved["idempotency_key"],
                "dispatched": ok,
                "workflow_id": created["workflow_id"],
                "idempotent_replay": created.get("idempotent_replay"),
                "payload": payload}

    # -- batch action --------------------------------------------------
    def apply_consolidation(self, operations, batch_id=None,
                            after_remote_create=None):
        """Apply several independent decisions from one model turn.

        Local refs resolve to durable cluster IDs.  Each operation has
        a stable receipt identity; duplicate submission returns
        already_applied and never replays a side effect.  Invalid
        operations are rejected, dependents of a failed create are
        rejected, independent accepted operations persist.  Dispatch
        reservations commit locally before any external workflow call.
        """
        if not isinstance(operations, list) or not operations:
            return {"error": "operations must be a non-empty list",
                    "receipts": []}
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
            self.kg.db.execute(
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
                 self.kg.now(), self.kg.now()))
            self.kg.db.commit()

        def resolve_target(op):
            target = op.get("target") or op.get("cluster_id") or \
                op.get("cluster")
            if target in refs:
                return refs[target]
            if target in failed_refs:
                raise ValueError(f"dependent on failed ref {target}")
            return self._resolve_cluster_id(target)

        def observations_of(op):
            obs = op.get("observations") or op.get("observation_ids") or \
                op.get("observation_id") or op.get("observation")
            if isinstance(obs, str):
                return [obs]
            return list(obs or [])

        def validate_observations(obs_ids):
            if not obs_ids:
                raise ValueError("operation requires observation(s)")
            for oid in obs_ids:
                self._check_observation_scope(oid)
                if oid in assigned_in_batch:
                    raise ValueError(
                        f"observation {oid} assigned twice in batch")
                row = self.kg.db.execute(
                    "SELECT status,cluster_id FROM observations "
                    "WHERE id=?", (oid,)).fetchone()
                if not row or row[0] != "active":
                    raise ValueError(f"observation {oid} not active")
                if row[1]:
                    raise ValueError(
                        f"observation {oid} already clustered in {row[1]}")

        for index, raw_op in enumerate(operations):
            if isinstance(raw_op, (list, tuple)):
                kind0 = raw_op[0] if raw_op else None
                if kind0 == "create":
                    op = {"kind": "create", "ref": raw_op[1],
                          "observations": raw_op[2],
                          "summary": raw_op[3], "reason": raw_op[4]}
                elif kind0 == "join":
                    op = {"kind": "join", "observation": raw_op[1],
                          "target": raw_op[2], "reason": raw_op[3]}
                elif kind0 == "preserve_competing":
                    op = {"kind": "preserve_competing",
                          "observation": raw_op[1], "target": raw_op[2],
                          "summary": raw_op[3], "reason": raw_op[4]}
                elif kind0 == "dispatch":
                    op = {"kind": "dispatch", "target": raw_op[1],
                          "title": raw_op[2], "reason": raw_op[3]}
                elif kind0 == "defer":
                    op = {"kind": "defer", "target": raw_op[1],
                          "reason": raw_op[2]}
                elif kind0 == "update_summary":
                    op = {"kind": "update_summary", "target": raw_op[1],
                          "summary": raw_op[2], "reason": raw_op[3]}
                else:
                    op = {"kind": kind0}
            else:
                op = dict(raw_op or {})
            kind = op.get("kind") or op.get("type") or op.get("op")
            kind = {"join_cluster": "join", "create_cluster": "create"}.get(
                kind, kind)
            op_id = op_identity(index, op)
            receipt = {"op_id": op_id, "batch_id": batch_id,
                       "index": index, "kind": kind,
                       "ref": op.get("ref"), "status": "pending"}
            existing = self.kg.db.execute(
                "SELECT status,result_json FROM "
                "consolidation_operations WHERE op_id=?",
                (op_id,)).fetchone()
            if existing and existing[0] in ("applied", "already_applied"):
                prior = _loads(existing[1], {})
                receipt.update(prior)
                receipt["status"] = "already_applied"
                if receipt.get("cluster_id") and op.get("ref"):
                    refs[op["ref"]] = receipt["cluster_id"]
                for oid in observations_of(op):
                    assigned_in_batch[oid] = receipt.get("cluster_id")
                receipts.append(receipt)
                continue
            if existing and existing[0] == "rejected":
                prior = _loads(existing[1], {})
                receipt.update(prior)
                receipt["status"] = "rejected"
                if op.get("ref"):
                    failed_refs.add(op["ref"])
                receipts.append(receipt)
                continue
            try:
                reason = op.get("reason") or op.get("rationale") or ""
                if kind in ("create", "join", "preserve_competing",
                            "update_summary", "dispatch", "defer") and \
                        not str(reason).strip():
                    raise ValueError(f"{kind} requires a specific reason")
                if kind == "create":
                    obs_ids = observations_of(op)
                    validate_observations(obs_ids)
                    summary = op.get("summary") or op.get("title")
                    if not summary:
                        raise ValueError("create requires summary")
                    created = self.create_cluster(
                        obs_ids[0], summary, reason)
                    cid = created["id"]
                    for oid in obs_ids[1:]:
                        self.join_cluster(oid, cid, reason)
                    if op.get("ref"):
                        refs[op["ref"]] = cid
                    for oid in obs_ids:
                        assigned_in_batch[oid] = cid
                    receipt.update(status="applied", cluster_id=cid,
                                   observation_ids=obs_ids)
                elif kind == "join":
                    obs_ids = observations_of(op)
                    validate_observations(obs_ids)
                    cid = resolve_target(op)
                    if not cid:
                        raise ValueError("join requires target")
                    for oid in obs_ids:
                        joined = self.join_cluster(oid, cid, reason)
                        cid = joined["id"]
                    for oid in obs_ids:
                        assigned_in_batch[oid] = cid
                    receipt.update(status="applied", cluster_id=cid,
                                   observation_ids=obs_ids)
                elif kind == "preserve_competing":
                    obs_ids = observations_of(op)
                    validate_observations(obs_ids)
                    if len(obs_ids) != 1:
                        raise ValueError(
                            "preserve_competing takes one observation")
                    competing = resolve_target(op) or \
                        op.get("competing_cluster_id")
                    out = self.preserve_competing(
                        obs_ids[0], competing,
                        op.get("summary") or op.get("title") or "",
                        reason)
                    if out.get("error"):
                        raise ValueError(out["error"])
                    cid = out["created"]["id"]
                    if op.get("ref"):
                        refs[op["ref"]] = cid
                    assigned_in_batch[obs_ids[0]] = cid
                    receipt.update(status="applied", cluster_id=cid,
                                   observation_ids=obs_ids,
                                   competing_cluster_id=competing)
                elif kind == "update_summary":
                    cid = resolve_target(op)
                    out = self.update_summary(
                        cid, op.get("summary") or "", reason)
                    if out.get("error"):
                        raise ValueError(out["error"])
                    receipt.update(status="applied", cluster_id=out["id"])
                elif kind == "defer":
                    cid = resolve_target(op)
                    out = self.defer(cid, reason)
                    if out.get("error"):
                        raise ValueError(out["error"])
                    receipt.update(status="applied",
                                   cluster_id=out["cluster_id"],
                                   decision="defer", reason=reason)
                elif kind == "dispatch":
                    cid = resolve_target(op)
                    title = op.get("title") or \
                        "Investigate maintenance signal"
                    # Local phase only: reserve epoch/key atomically.
                    reserved = self.reserve_dispatch(cid, title, reason)
                    if reserved.get("error"):
                        raise ValueError(reserved["error"])
                    receipt.update(
                        status="pending",
                        cluster_id=reserved["cluster_id"],
                        decision=reserved.get("decision"),
                        work_id=reserved.get("work_id"),
                        epoch=reserved.get("epoch"),
                        idempotency_key=reserved.get("idempotency_key"),
                        workflow_id=reserved.get("workflow_id"),
                        reason=reason)
                    if reserved.get("decision") == "already_open":
                        receipt["status"] = "applied"
                    else:
                        external_dispatches.append(
                            (len(receipts), reserved["cluster_id"],
                             title, reason))
                else:
                    raise ValueError(f"unknown operation kind {kind!r}")
            except Exception as e:
                receipt.update(status="rejected", error=str(e))
                if op.get("ref"):
                    failed_refs.add(op["ref"])
            receipts.append(receipt)
            save_receipt(receipt, op)

        # External phase: all local assignments/reservations committed.
        for receipt_index, cid, title, reason in external_dispatches:
            receipt = receipts[receipt_index]
            try:
                out = self.dispatch(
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
                else:
                    receipt.update(status="pending",
                                   decision="reserved",
                                   note=out.get("note"))
            except Exception as e:
                # Reservation persists; next invocation reconciles with
                # the same epoch/key.  Never a duplicate workflow.
                receipt.update(status="pending",
                               error=f"{type(e).__name__}: {e}")
            save_receipt(receipt, operations[receipt_index])

        return {"batch_id": batch_id, "receipts": receipts,
                "refs": refs,
                "applied": sum(r["status"] == "applied" for r in receipts),
                "already_applied": sum(
                    r["status"] == "already_applied" for r in receipts),
                "rejected": sum(r["status"] == "rejected" for r in receipts),
                "pending": sum(r["status"] == "pending" for r in receipts),
                "outstanding": self.outstanding_counts()}


    def call(self, name, args):
        args = dict(args or {})
        fn = getattr(self, name, None)
        if name == "apply_consolidation" and not self.batching:
            result = {"error": "batching disabled in single-action mode"}
        elif name not in TOOL_SPECS or fn is None or name == "finish":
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
    """Agent-controlled tool loop over bounded outstanding work.

    Primary mode is batch-capable: one model turn may request
    information, apply one operation, or submit apply_consolidation
    with several independent decisions.  batching=False keeps the
    single-action loop as comparison mode with identical recovery.
    """

    def __init__(self, kg, model, workflow_system=None,
                 max_unclustered=20, max_tool_calls=60,
                 max_model_calls=60, token_budget=120000,
                 playbook=None, batching=True, max_pending=None):
        self.kg = kg
        self.model = model
        self.tools = ConsolidatorTools(kg, workflow_system)
        self.tools.batching = batching
        self.batching = batching
        self.max_unclustered = max_unclustered
        self.max_pending = max_pending or max_unclustered
        self.max_tool_calls = max_tool_calls
        self.max_model_calls = max_model_calls
        self.token_budget = token_budget
        self.playbook = playbook or (
            PLAYBOOK if batching else SINGLE_ACTION_PLAYBOOK)

    def _batch(self):
        rows = self.kg.db.execute(
            "SELECT id,text,author,created_at,entity_id,repository,"
            "file_path,directory_path,revision,location_kind FROM "
            "observations WHERE status='active' AND cluster_id IS NULL "
            "ORDER BY created_at,id LIMIT ?",
            (self.max_unclustered,)).fetchall()
        total = self.kg.db.execute(
            "SELECT COUNT(*) FROM observations WHERE status='active' "
            "AND cluster_id IS NULL").fetchone()[0]
        return [dict(r) for r in rows], total

    def _awaiting_ids(self):
        return [r[0] for r in self.kg.db.execute(
            "SELECT id FROM clusters WHERE decision_state='awaiting' "
            "AND status='open' AND dispatch_reserved_key IS NULL AND "
            "(workflow_state IS NULL OR workflow_state='completed') "
            "ORDER BY COALESCE(decision_pending_since,created_at),id "
            "LIMIT ?", (self.max_pending,))]

    def _reserved_rows(self):
        return self.kg.db.execute(
            "SELECT * FROM clusters WHERE "
            "dispatch_reserved_key IS NOT NULL ORDER BY "
            "dispatch_reserved_at,id").fetchall()

    def _reconcile_reserved(self):
        """Retry reserved dispatches with same epoch/key, no model."""
        recovered = []
        if self.tools.workflow is None:
            return recovered
        for row in self._reserved_rows():
            title_row = self.kg.db.execute(
                "SELECT title FROM work_items WHERE id=?",
                (row["work_id"],)).fetchone()
            title = title_row[0] if title_row else \
                row["representative_text"]
            rationale = row["dispatch_decision_reason"] or \
                "reserved dispatch reconciliation"
            # Reconciliation is system recovery, not a new decision:
            # bypass decision scope for this cluster only.
            saved = self.tools.allowed_decision_cluster_ids
            self.tools.allowed_decision_cluster_ids = None
            try:
                out = self.tools.dispatch(row["id"], title, rationale)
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

    def _scoped_outstanding(self, batch_ids, selected_awaiting):
        remaining_obs = [oid for oid in batch_ids
                         if not self.kg.db.execute(
                             "SELECT cluster_id FROM observations "
                             "WHERE id=?", (oid,)).fetchone()[0]]
        scope_clusters = set(selected_awaiting) | \
            self.tools.affected_cluster_ids
        awaiting = []
        reserved = []
        for cid in sorted(scope_clusters):
            row = self.kg.db.execute(
                "SELECT decision_state,dispatch_reserved_key,status,"
                "workflow_state FROM clusters WHERE id=?",
                (cid,)).fetchone()
            if not row:
                continue
            if row[1]:
                reserved.append(cid)
            elif row[0] == "awaiting" and row[2] == "open" and \
                    row[3] in (None, "completed"):
                awaiting.append(cid)
        return {"remaining_observation_ids": remaining_obs,
                "awaiting_cluster_ids": awaiting,
                "reserved_cluster_ids": reserved}

    def run(self):
        recovered = self._reconcile_reserved()
        selected_awaiting = self._awaiting_ids()
        if selected_awaiting:
            # Pending decisions first: do not admit new observations
            # until scoped awaiting clusters are decided.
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
        transcript = []
        receipts = []
        approx_tokens = 0
        model_calls = 0
        paused = None
        summary = None
        finish_rejections = 0
        seen_reads = set()
        parse_retries = 0
        parse_notice = ""

        def result(paused_value, summary_value):
            scoped = self._scoped_outstanding(
                batch_ids, selected_awaiting)
            return {
                "batch": batch_ids,
                "batching": self.batching,
                "deferred_unclustered": max(
                    0, total_unclustered - len(batch)),
                "remaining_unclustered_in_batch":
                    scoped["remaining_observation_ids"],
                "selected_awaiting_cluster_ids": selected_awaiting,
                "scoped_outstanding": scoped,
                "outstanding": self.tools.outstanding_counts(),
                "pending_counts": self.tools.outstanding_counts(),
                "recovered_reserved": recovered,
                "receipts": receipts,
                "finish_rejections": finish_rejections,
                "model_calls": model_calls,
                "tool_calls": [{"tool": c["tool"], "args": c["args"]}
                               for c in self.tools.calls],
                "transcript": transcript,
                "approx_tokens": approx_tokens,
                "paused": paused_value, "summary": summary_value,
                "playbook": self.playbook}

        if not batch and not selected_awaiting and not reserved_ids:
            return result(None, "idle: no outstanding work")

        tool_specs = dict(TOOL_SPECS)
        if not self.batching:
            tool_specs.pop("apply_consolidation", None)
        while True:
            scoped = self._scoped_outstanding(
                batch_ids, selected_awaiting)
            if model_calls >= self.max_model_calls:
                paused = "model_call_budget"
                break
            if len(self.tools.calls) >= self.max_tool_calls:
                paused = "tool_call_budget"
                break
            if approx_tokens >= self.token_budget:
                paused = "token_budget"
                break
            remaining_batch = [o for o in batch
                               if o["id"] in scoped[
                                   "remaining_observation_ids"]]
            awaiting_items = []
            for cid in scoped["awaiting_cluster_ids"]:
                row = self.kg.db.execute(
                    "SELECT * FROM clusters WHERE id=?",
                    (cid,)).fetchone()
                if row:
                    awaiting_items.append(
                        self.tools._compact_summary(row))
            prompt = (
                self.playbook + "\n\nTools:\n" +
                "\n".join(f"- {v}" for v in tool_specs.values()) +
                f"\n\nRemaining bounded observations "
                f"({len(remaining_batch)} selected of "
                f"{total_unclustered} unclustered):\n" +
                json.dumps(remaining_batch, separators=(",", ":")) +
                "\nClusters awaiting judgment in scope:\n" +
                json.dumps(awaiting_items, separators=(",", ":")) +
                f"\nReserved dispatch cluster IDs: "
                f"{scoped['reserved_cluster_ids']}\n"
                f"Outstanding counts: "
                f"{json.dumps(self.tools.outstanding_counts())}\n"
                "Compact action log:\n" +
                json.dumps([{
                    "tool": t.get("tool"),
                    "result": _summarize_result(t.get("result"))}
                    for t in transcript[-8:]], default=str,
                    separators=(",", ":"))[:6000] +
                "\nChoose next action. Batch lines or one JSON "
                "object only; reserve output space.")
            if approx_tokens + max(1, len(prompt) // 4) > \
                    self.token_budget and model_calls:
                paused = "token_budget"
                break
            approx_tokens += max(1, len(prompt) // 4)
            raw = self.model(prompt)
            model_calls += 1
            approx_tokens += max(1, len(str(raw)) // 4)
            try:
                action = parse_model_action(raw)
            except Exception:
                transcript.append({"error": "unparseable model output",
                                   "raw": str(raw)[:500]})
                if parse_retries < 1:
                    parse_retries += 1
                    parse_notice = (
                        "\nPrevious output was truncated/unparseable; "
                        "no operations were applied. Retry with a "
                        "smaller batch (<=2 operations), concise "
                        "reasons, batch lines or complete JSON only.")
                    continue
                paused = "unparseable_model_output"
                break
            parse_retries = 0
            parse_notice = ""
            tool = action.get("tool")
            args = action.get("args") or {}
            reason = action.get("reason", "")
            if tool == "finish":
                scoped = self._scoped_outstanding(
                    batch_ids, selected_awaiting)
                blockers = {
                    k: v for k, v in scoped.items() if v}
                # Reserved with no workflow system is visible
                # resumable state, not a clean finish.
                if blockers:
                    finish_rejections += 1
                    transcript.append({
                        "tool": "finish", "args": args,
                        "reason": reason,
                        "result": {"error": "premature_finish",
                                   "scoped_outstanding": scoped}})
                    if finish_rejections >= 2:
                        paused = "premature_finish"
                        summary = args.get("summary", "")
                        break
                    continue
                summary = args.get("summary", "")
                transcript.append({"tool": "finish", "args": args,
                                   "reason": reason})
                if total_unclustered > len(batch):
                    paused = "batch_cap"
                elif total_awaiting > len(selected_awaiting):
                    paused = "pending_cap"
                break
            read_tools = {"counts", "list_cluster_summaries",
                          "search_meaning", "search_keyword",
                          "inspect_cluster", "inspect_observation",
                          "prior_workflow_outcomes",
                          "outstanding_work"}
            read_key = None
            if tool in read_tools:
                read_key = (tool, json.dumps(args, sort_keys=True,
                                             default=str))
                if read_key in seen_reads:
                    tool_result = {
                        "error": "duplicate_read",
                        "hint": "prior result already in context; "
                                "batch, request different evidence, "
                                "or finish"}
                else:
                    seen_reads.add(read_key)
                    tool_result = self.tools.call(tool, args)
            else:
                seen_reads.clear()
                tool_result = self.tools.call(tool, args)
            if tool == "apply_consolidation" and isinstance(
                    tool_result, dict):
                receipts.extend(tool_result.get("receipts") or [])
            transcript.append({"tool": tool, "args": args,
                               "reason": reason,
                               "result": _summarize_result(tool_result)})
        return result(paused, summary)


def _summarize_result(result):
    """Compact receipts/summaries; never replay verbose traces."""
    if isinstance(result, list):
        if all(not isinstance(x, (dict, list)) for x in result):
            return result[:20]
        return {"count": len(result),
                "items": [_summarize_result(x) for x in result[:10]],
                "complete": len(result) <= 10}
    if isinstance(result, dict):
        keep = {}
        for k, v in result.items():
            if k in ("embedding", "payload", "events",
                     "prior_workflow_outcomes", "playbook"):
                continue
            if k == "observations" and isinstance(v, list):
                keep["observation_ids"] = [
                    o.get("id") if isinstance(o, dict) else o
                    for o in v]
                continue
            if k == "items" and isinstance(v, list):
                keep[k] = [{
                    kk: x.get(kk) for kk in (
                        "id", "summary", "status", "decision_state",
                        "dispatch_decision", "workflow_state",
                        "reinforcement", "distinct_authors",
                        "member_observation_ids", "similarity",
                        "keyword_overlap")
                    if isinstance(x, dict) and x.get(kk) is not None}
                    for x in v[:10]]
                continue
            if k == "receipts" and isinstance(v, list):
                keep[k] = [{
                    kk: r.get(kk) for kk in (
                        "op_id", "index", "kind", "ref", "status",
                        "cluster_id", "observation_ids", "decision",
                        "workflow_id", "epoch", "error")
                    if r.get(kk) is not None} for r in v]
                continue
            keep[k] = _summarize_result(v) if isinstance(
                v, (dict, list)) else (
                    v[:500] if isinstance(v, str) else v)
        return keep
    return result
