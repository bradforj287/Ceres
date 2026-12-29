#!/usr/bin/env python3
"""Ceres Lite end-to-end demo: stigmergic core + dummy workflow.

Scenario: agents notice things in a codebase, write cheap arbitrary
observations, the consolidator clusters/reinforces/decays, judges
dispatch (not a count), creates workflow items in a dummy workflow
system, and outcomes (completed done/no_action, not_yet) feed back.
Then: dropped-cluster cooldown + post-drop reinforcement redispatch,
cluster expiry/revival, and the rich query API.

Run: python3 poc/lite/demo.py [--judge stub|local]
Stub proves plumbing; local is the local-agent evidence path.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
sys.path.insert(0, POC)
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
from lite.dummy_workflow import (  # noqa: E402
    DummyWorkflowSystem, apply_outcome, dispatch_cluster)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--judge", default="stub", choices=["stub", "local"])
    ap.add_argument("--model", default="hash")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    out = args.out or tempfile.mkdtemp(prefix="ceres-lite-demo-")
    os.makedirs(out, exist_ok=True)
    kg = lite.LiteKG(os.path.join(out, "lite.db"),
                     kgmod.get_embedder(args.model))
    kg.set_clock("2027-01-01T12:00:00+00:00")
    judge = kgmod.get_judge(args.judge)
    workflow = DummyWorkflowSystem()
    log = []

    def note(msg):
        print(msg)
        log.append(msg)

    # 1. Cheap arbitrary observations from independent agents.
    kg.add_entity("field:legacy_status_code", "field",
                  "legacy_status_code", "Legacy status field.")
    kg.add_entity("class:KDTreeImpl", "class", "KDTreeImpl", "")
    kg.add_entity("knob:FLAG-3003", "knob", "FLAG-3003", "")
    writes = [
        ("obs:1", "nothing appears to be reading legacy_status_code; "
         "we may be able to delete it", "agent:a",
         "field:legacy_status_code"),
        ("obs:2", "legacy_status_code looks unread now, probably "
         "safe to remove", "agent:b", "field:legacy_status_code"),
        ("obs:3", "KDTreeImpl is dead code; nothing imports it",
         "agent:c", "class:KDTreeImpl"),
        ("obs:4", "FLAG-3003 is permanent; do not remove it",
         "agent:a", "knob:FLAG-3003"),
    ]
    for oid, text, author, eid in writes:
        # Writers read only the codebase/system of record, never
        # Ceres data; no pre-write search.  Dedup is consolidator's.
        res = kg.observe(oid, text, author, about=(eid,))
        note(f"write {oid} by {author} (independent trace)")

    # 2. Consolidate: cluster, reinforce, derive candidates.
    summary = lite.Consolidator(kg, judge, today="2027-01-01").run()
    note(f"consolidation: model_calls={summary['model_calls']} "
         f"clusters={len(kg.list_clusters())}")
    for c in kg.list_clusters():
        note(f"  cluster {c['id']} status={c['status']} "
             f"reinforcement={c['reinforcement']} "
             f"authors={c['distinct_authors']} "
             f"rep={c['representative_text'][:60]!r}")

    # 3. Dispatch judgment (not a count) + dummy workflow outcomes.
    outcomes = []
    for w in kg.db.execute(
            "SELECT id,title,status FROM work_items "
            "WHERE status='ready' ORDER BY id").fetchall():
        rationale = ("consolidator judgment: concrete, fresh, "
                     "reinforced signal; worth investigation")
        d = dispatch_cluster(kg, w["id"], workflow,
                             rationale=rationale)
        outcome = workflow.investigate(d["workflow_id"])
        applied = apply_outcome(kg, w["id"], outcome)
        outcomes.append({"work": w["title"], **outcome})
        note(f"dispatch {w['title']!r} -> {d['workflow_id']} "
             f"client_id={d['client_id']} outcome={outcome['state']}"
             f"/{outcome.get('disposition')} applied={applied}")
        # Idempotent retry: same client_id, no duplicate workflow.
        retry = workflow.create_workflow_item(d["payload"])
        note(f"  retry same client_id: idempotent="
             f"{retry['idempotent_replay']} "
             f"workflows_created={workflow.created_count}")

    # 4. Query API for investigator agents / UI.
    note(f"search_clusters('legacy_status_code unused'): "
         f"{[c['id'] for c in kg.search_clusters('legacy_status_code unused')]}")
    note(f"list_clusters(status='completed'): "
         f"{len(kg.list_clusters(status='completed'))}, "
         f"dropped/no_action: {len(kg.list_clusters(status='dropped'))}")

    report = {"judge": args.judge, "out": out, "log": log,
              "outcomes": outcomes,
              "clusters": [{k: c[k] for k in (
                  "id", "guid", "status", "workflow_state",
                  "disposition", "reinforcement", "workflow_id",
                  "dispatch_epoch")} for c in kg.list_clusters()],
              "stats": kg.stats()}
    with open(os.path.join(out, "demo-report.json"), "w") as fh:
        json.dump(report, fh, indent=1)
    note(f"demo report: {os.path.join(out, 'demo-report.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
