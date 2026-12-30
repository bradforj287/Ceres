#!/usr/bin/env python3
"""Dummy workflow system adhering to the generic interface.

Creating a workflow item spawns (simulated) investigators who check
whether something truly needs to happen.  States: open ->
completed[done|no_action] | not_yet -> completed.  Workflow ID is
ours; client_id (cluster GUID + epoch) is the idempotency key:
creating the same client_id twice returns the existing workflow.

The dummy investigator is deliberately simple and honest about it:
it keyword-checks the cluster representative/supporting observations
against a small policy (permanent/keep -> completed/no_action;
waiting/migration pending -> not_yet; otherwise completed/done).
A real workflow system replaces this with deep investigation,
evidence, certification, diffs, and rollouts.  Ceres Lite only
needs identity + state + disposition.
"""
from __future__ import annotations

import hashlib
import json
import re


class DummyWorkflowSystem:
    def __init__(self):
        self.workflows = {}       # workflow_id -> record
        self.by_client_id = {}    # client_id -> workflow_id
        self.created_count = 0

    def create_workflow_item(self, payload):
        client_id = payload["idempotency_key"]
        if client_id in self.by_client_id:
            wid = self.by_client_id[client_id]
            return {"workflow_id": wid, "state": self.workflows[wid]["state"],
                    "client_id": client_id, "idempotent_replay": True}
        self.created_count += 1
        wid = "W-" + hashlib.sha256(client_id.encode()).hexdigest()[:8]
        self.workflows[wid] = {
            "workflow_id": wid, "client_id": client_id,
            "cluster_id": payload.get("cluster_id"),
            "state": "open", "disposition": None,
            "payload": payload, "investigators_spawned": 3,
        }
        self.by_client_id[client_id] = wid
        return {"workflow_id": wid, "state": "open",
                "client_id": client_id, "idempotent_replay": False}

    def investigate(self, workflow_id):
        """Simulated deep investigation -> outcome dict for Ceres."""
        wf = self.workflows[workflow_id]
        if wf["state"] == "completed":
            return {"workflow_id": workflow_id, "state": "completed",
                    "disposition": wf["disposition"],
                    "reason": wf.get("reason")}
        text = " ".join(
            [wf["payload"].get("representative") or ""] +
            [o.get("text", "") for o in
             wf["payload"].get("supporting_observations", [])] +
            [str(d) for d in wf["payload"].get("disputes", [])]).lower()
        if re.search(r"permanent|must be kept|do not remove|"
                     r"still reads|still read", text):
            outcome = {"state": "completed", "disposition": "no_action",
                       "reason": "investigation: still needed / "
                                 "permanent; no action"}
        elif re.search(r"wait|migrat.*(pending|first|back)|not ready",
                       text):
            outcome = {"state": "not_yet",
                       "reason": "legitimate but waiting on migration",
                       "next_review_at": "2027-03-01T00:00:00+00:00"}
        else:
            outcome = {"state": "completed", "disposition": "done",
                       "reason": "investigation confirmed; work done"}
        wf.update(outcome)
        return {"workflow_id": workflow_id, **outcome}

    def poll(self, workflow_id):
        wf = self.workflows[workflow_id]
        return {"workflow_id": workflow_id, "state": wf["state"],
                "disposition": wf["disposition"],
                "reason": wf.get("reason"),
                "next_review_at": wf.get("next_review_at")}


def dispatch_cluster(kg, work_id, workflow_system, rationale=None,
                     at=None, after_remote_create=None):
    """Cluster-owned dispatch: reserve epoch/key atomically on the
    cluster BEFORE the remote call, reuse after crash/restart, then
    create the workflow item idempotently and record association.
    Two work rows for one cluster cannot create two workflows."""
    row = kg.db.execute(
        "SELECT cluster_id,title FROM work_items WHERE id=?",
        (work_id,)).fetchone()
    if row is None:
        return {"dispatched": False, "error": "no such work item"}
    if row["cluster_id"]:
        from lite.agentic import ConsolidatorTools
        tools = ConsolidatorTools(kg, workflow_system)
        return tools.dispatch(
            row["cluster_id"], row["title"],
            rationale or "consolidator dispatch judgment",
            after_remote_create=after_remote_create)
    payload = kg.dispatch_payload(work_id)
    created = workflow_system.create_workflow_item(payload)
    if after_remote_create is not None:
        after_remote_create(created)
    ok = kg.dispatch_work(work_id, created["workflow_id"], at=at,
                          rationale=rationale)
    return {"dispatched": ok, **created, "payload": payload}


def apply_outcome(kg, work_id, outcome, actor="workflow-system",
                  at=None):
    """Callback/poll result -> cluster state."""
    state = outcome["state"]
    if state == "open":
        return {"work_id": work_id, "workflow_state": "open"}
    return kg.record_external_outcome(
        work_id, state, actor, disposition=outcome.get("disposition"),
        reason=outcome.get("reason"),
        next_review_at=outcome.get("next_review_at"), at=at)


if __name__ == "__main__":
    print(json.dumps({"dummy": "workflow system",
                      "states": ["open", "completed", "not_yet"]}))
