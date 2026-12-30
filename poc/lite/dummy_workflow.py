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
            [str(d) for d in wf["payload"].get("competing_clusters", [])]).lower()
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


def dispatch_cluster(store, dispatch_id, workflow_system,
                     rationale=None, after_remote_create=None):
    """Create/record the workflow for one reserved dispatch.

    The dispatch row and cluster reservation must already exist.
    Replaying after a crash reuses the same idempotency key, so the
    workflow system returns the existing workflow instead of creating
    a duplicate.
    """
    row = store.db.execute(
        "SELECT cluster_id,title,rationale FROM dispatches WHERE id=?",
        (dispatch_id,)).fetchone()
    if row is None:
        return {"dispatched": False, "error": "no such dispatch"}
    try:
        from .agentic import ConsolidatorTools
    except ImportError:  # direct module import
        from agentic import ConsolidatorTools
    tools = ConsolidatorTools(store, workflow_system)
    return tools.dispatch(
        row["cluster_id"], row["title"],
        rationale or row["rationale"] or
        "consolidator dispatch judgment",
        after_remote_create=after_remote_create)


def apply_outcome(store, dispatch_id, outcome,
                  actor="workflow-system", at=None):
    """Record a workflow callback/poll result against a dispatch."""
    state = outcome["state"]
    if state == "open":
        return {"dispatch_id": dispatch_id, "workflow_state": "open"}
    return store.record_workflow_outcome(
        dispatch_id, state, actor,
        disposition=outcome.get("disposition"),
        reason=outcome.get("reason"),
        next_review_at=outcome.get("next_review_at"), at=at)


if __name__ == "__main__":
    print(json.dumps({"dummy": "workflow system",
                      "states": ["open", "completed", "not_yet"]}))
