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
- Be economical: one retrieval pass, then act. Do not re-list or
  re-search what you already saw this pass.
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

Reply with exactly one JSON object per turn:
{"tool": "<tool name>", "args": {...}, "reason": "<why this tool now>"}
Use {"tool": "finish", "args": {"summary": "..."}, "reason": "..."}
when done. No prose outside JSON.
"""

TOOL_SPECS = {
    "counts": "counts() -> observation/cluster/workflow counts by state",
    "list_cluster_summaries": (
        "list_cluster_summaries(status?, limit?) -> cluster summaries "
        "incl. expired/suppressed if status omitted"),
    "search_meaning": "search_meaning(query, k?) -> clusters by embedding",
    "search_keyword": "search_keyword(query, k?) -> clusters by keywords",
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
    "finish": "finish(summary)",
}


def _loads(raw, default):
    try:
        v = json.loads(raw or "")
        return v if isinstance(v, type(default)) else default
    except Exception:
        return default


class ConsolidatorTools:
    """Comprehensive tools; code enforces invariants atomically."""

    def __init__(self, kg, workflow_system=None):
        self.kg = kg
        self.workflow = workflow_system
        self.calls = []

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
        }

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

    def list_cluster_summaries(self, status=None, limit=200):
        rows = self.kg.list_clusters(status=status, limit=int(limit))
        return [self._cluster_summary(
            self.kg.db.execute("SELECT * FROM clusters WHERE id=?",
                               (r["id"],)).fetchone()) for r in rows]

    def search_meaning(self, query, k=10):
        qvec = self.kg.embedder.encode([query])[0]
        hits = []
        for r in self.kg.db.execute(
                "SELECT * FROM clusters WHERE embedding IS NOT NULL"):
            sim = float(kgmod.blob_to_vec(r["embedding"]) @ qvec)
            hits.append((sim, r))
        hits.sort(key=lambda x: -x[0])
        out = []
        for sim, r in hits[:int(k)]:
            d = self._cluster_summary(r)
            d["similarity"] = round(sim, 4)
            out.append(d)
        return out

    def search_keyword(self, query, k=10):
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
        out = []
        for overlap, r in hits[:int(k)]:
            d = self._cluster_summary(r)
            d["keyword_overlap"] = overlap
            out.append(d)
        return out

    def inspect_cluster(self, cluster_id):
        c = self.kg.get_cluster(cluster_id)
        if not c:
            return {"error": f"no cluster {cluster_id}"}
        c["prior_workflow_outcomes"] = self.prior_workflow_outcomes(
            c["id"])
        return c

    def inspect_observation(self, observation_id):
        return self.kg.get_observation(observation_id) or {
            "error": f"no observation {observation_id}"}

    def prior_workflow_outcomes(self, cluster_id):
        c = self.kg.get_cluster(cluster_id)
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
                "events": self.kg.list_cluster_history(c["id"])}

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
        self.kg.db.execute("BEGIN IMMEDIATE")
        try:
            o = self.kg.db.execute(
                "SELECT * FROM observations WHERE id=?",
                (observation_id,)).fetchone()
            c = self.kg.db.execute(
                "SELECT * FROM clusters WHERE id=? OR guid=?",
                (cluster_id, cluster_id)).fetchone()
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
            self.kg._event("agentic-consolidator", "observation",
                           observation_id, "joined_cluster",
                           {"cluster_id": c["id"], "reason": reason})
            self.kg.db.commit()
        except Exception:
            self.kg.db.rollback()
            raise
        return self.inspect_cluster(c["id"])

    def create_cluster(self, observation_id, summary, reason=""):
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
        other = self.kg.get_cluster(competing_cluster_id)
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
        c = self.kg.get_cluster(cluster_id)
        if not c:
            return {"error": f"no cluster {cluster_id}"}
        self.kg.db.execute(
            "UPDATE clusters SET representative_text=?,embedding=?,"
            "embedding_model=?,updated_at=? WHERE id=?",
            (summary, self.kg._embed(summary), self.kg.embedder.name,
             self.kg.now(), c["id"]))
        self.kg._event("agentic-consolidator", "cluster", c["id"],
                       "summary_updated", {"summary": summary,
                                           "reason": reason})
        self.kg.db.commit()
        return self.inspect_cluster(c["id"])

    def defer(self, cluster_id, reason):
        if not reason or not str(reason).strip():
            return {"error": "defer requires a specific reason"}
        c = self.kg.get_cluster(cluster_id)
        if not c:
            return {"error": f"no cluster {cluster_id}"}
        self.kg.db.execute(
            "UPDATE clusters SET dispatch_decision='defer',"
            "dispatch_decision_reason=?,dispatch_decided_at=?,"
            "updated_at=? WHERE id=?",
            (reason, self.kg.now(), self.kg.now(), c["id"]))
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
        self.kg.db.execute("BEGIN IMMEDIATE")
        try:
            c = self.kg.db.execute(
                "SELECT * FROM clusters WHERE id=? OR guid=?",
                (cluster_id, cluster_id)).fetchone()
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
            self.kg.db.execute(
                "UPDATE clusters SET work_id=?,dispatch_reserved_epoch=?,"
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
        self.kg.db.commit()
        return {**reserved, "client_id": reserved["idempotency_key"],
                "dispatched": ok,
                "workflow_id": created["workflow_id"],
                "idempotent_replay": created.get("idempotent_replay"),
                "payload": payload}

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
    """Agent-controlled tool loop over a bounded batch."""

    def __init__(self, kg, model, workflow_system=None,
                 max_unclustered=20, max_tool_calls=60,
                 max_model_calls=60, token_budget=120000,
                 playbook=PLAYBOOK):
        self.kg = kg
        self.model = model
        self.tools = ConsolidatorTools(kg, workflow_system)
        self.max_unclustered = max_unclustered
        self.max_tool_calls = max_tool_calls
        self.max_model_calls = max_model_calls
        self.token_budget = token_budget
        self.playbook = playbook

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

    def run(self):
        batch, total_unclustered = self._batch()
        batch_ids = [o["id"] for o in batch]
        transcript = []
        approx_tokens = 0
        model_calls = 0
        paused = None
        summary = None
        if not batch:
            return {"batch": [], "deferred_unclustered": 0,
                    "model_calls": 0, "tool_calls": [],
                    "approx_tokens": 0, "paused": None,
                    "summary": "no unclustered observations",
                    "remaining_unclustered": 0}
        while True:
            remaining = [oid for oid in batch_ids if not self.kg.db.execute(
                "SELECT cluster_id FROM observations WHERE id=?",
                (oid,)).fetchone()[0]]
            if model_calls >= self.max_model_calls:
                paused = "model_call_budget"
                break
            if len(self.tools.calls) >= self.max_tool_calls:
                paused = "tool_call_budget"
                break
            if approx_tokens >= self.token_budget:
                paused = "token_budget"
                break
            prompt = (
                self.playbook + "\n\nTools:\n" +
                "\n".join(f"- {v}" for v in TOOL_SPECS.values()) +
                f"\n\nBounded batch ({len(batch)} of "
                f"{total_unclustered} unclustered):\n" +
                json.dumps(batch, indent=1) +
                f"\n\nRemaining unclustered in batch: {remaining}\n"
                f"Counts: {json.dumps(self.tools.counts())}\n"
                "Action log so far:\n" +
                json.dumps([{"tool": t.get("tool"), "args": t.get("args"),
                             "result_id": (t.get("result") or {}).get("id")
                             if isinstance(t.get("result"), dict) else None}
                            for t in transcript], default=str) +
                "\nRecent tool results:\n" +
                json.dumps(transcript[-2:], default=str)[:8000] +
                "\n\nChoose the next tool. One JSON object only.")
            approx_tokens += max(1, len(prompt) // 4)
            raw = self.model(prompt)
            model_calls += 1
            approx_tokens += max(1, len(str(raw)) // 4)
            try:
                action = json.loads(
                    str(raw)[str(raw).index("{"):str(raw).rindex("}") + 1])
            except Exception:
                transcript.append({"error": "unparseable model output",
                                   "raw": str(raw)[:500]})
                paused = "unparseable_model_output"
                break
            tool = action.get("tool")
            args = action.get("args") or {}
            reason = action.get("reason", "")
            if tool == "finish":
                summary = args.get("summary", "")
                transcript.append({"tool": "finish", "args": args,
                                   "reason": reason})
                break
            result = self.tools.call(tool, args)
            # Keep transcript bounded: summaries, not full traces.
            transcript.append({"tool": tool, "args": args,
                               "reason": reason,
                               "result": _summarize_result(result)})
        remaining = [oid for oid in batch_ids if not self.kg.db.execute(
            "SELECT cluster_id FROM observations WHERE id=?",
            (oid,)).fetchone()[0]]
        return {"batch": batch_ids,
                "deferred_unclustered": total_unclustered - len(batch),
                "remaining_unclustered_in_batch": remaining,
                "model_calls": model_calls,
                "tool_calls": [{"tool": c["tool"], "args": c["args"]}
                               for c in self.tools.calls],
                "transcript": transcript,
                "approx_tokens": approx_tokens,
                "paused": paused, "summary": summary,
                "playbook": self.playbook}


def _summarize_result(result):
    if isinstance(result, list):
        return {"count": len(result),
                "items": [_summarize_result(x) for x in result[:10]]}
    if isinstance(result, dict):
        keep = {}
        for k, v in result.items():
            if k in ("embedding", "payload", "events",
                     "observations", "prior_workflow_outcomes"):
                if k == "observations":
                    keep["observation_ids"] = [o.get("id") for o in v]
                continue
            keep[k] = _summarize_result(v) if isinstance(
                v, (dict, list)) else v
        return keep
    return result
