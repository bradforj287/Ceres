#!/usr/bin/env python3
"""Ceres Lite demo: fully agentic consolidator is the primary path.

Agents write cheap arbitrary observations (write-only, independent).
The consolidator agent gets a playbook, bounded batch, and tools; it
chooses retrieval, clustering, and dispatch/defer itself.  Dummy
workflow outcomes feed back.  Old fixed-sequence pipeline remains
--path pipeline comparison baseline only.

Run: python3 poc/lite/demo.py [--judge local --model BAAI/bge-m3]
"""
from __future__ import annotations
import argparse, json, os, re, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); POC = os.path.dirname(HERE)
sys.path.insert(0, POC); sys.path.insert(0, os.path.join(POC, "scripts"))
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
from lite.agentic import AgenticConsolidator, ScriptedModel  # noqa: E402
from lite.dummy_workflow import DummyWorkflowSystem, apply_outcome, dispatch_cluster  # noqa: E402

def seed(kg):
    for oid, text, author in [
        ("obs:1", "nothing appears to be reading legacy_status_code; we may be able to delete it", "agent:a"),
        ("obs:2", "legacy_status_code looks unread now, probably safe to remove", "agent:b"),
        ("obs:3", "KDTreeImpl is dead code; nothing imports it", "agent:c"),
        ("obs:4", "JK-3003 is permanent; do not remove it", "agent:a"),
        ("obs:5", "the settings page icon is slightly misaligned", "agent:d"),
    ]:
        kg.observe(oid, text, author)
        print(f"write {oid} by {author} (independent trace)")
    # Structured workflow layer: unique linked identifier, idempotent.
    linked = kg.observe(
        "obs:knob-jk3003", "JK-3003 knob removal candidate",
        "workflow:knob-removal", external_namespace="knob-removal", external_link_id="JK-3003")
    rerun = kg.observe(
        "obs:knob-jk3003-rerun", "JK-3003 knob removal candidate",
        "workflow:knob-removal", external_namespace="knob-removal", external_link_id="JK-3003")
    chain = kg.get_observation_by_external_link(
        "knob-removal", "JK-3003")
    print(f"linked knob-removal:JK-3003 exists={chain['exists']} "
          f"cluster-of-one={linked['cluster_id']} "
          f"workflow_linked={chain['workflow']['linked']} "
          f"rerun already_inserted={rerun['already_inserted']} "
          f"existing={rerun['id']}")
    return linked["cluster_id"]

def scripted_demo_model(linked_cluster_id):
    return ScriptedModel([
        {"tool": "counts", "args": {}, "reason": "assess volume"},
        {"tool": "list_cluster_summaries", "args": {},
         "reason": "few clusters; read summaries together"},
        {"tool": "apply_consolidation", "args": {
            "batch_id": "demo-batch-1", "operations": [
                {"kind": "create", "ref": "legacy",
                 "observations": ["obs:1", "obs:2"],
                 "summary": "legacy_status_code appears unread",
                 "reason": "two independent agreeing traces"},
                {"kind": "dispatch", "target": "legacy",
                 "title": "Investigate removing legacy_status_code",
                 "reason": "concrete removal candidate, no prior workflow"},
                {"kind": "create", "ref": "kdtree",
                 "observations": ["obs:3"],
                 "summary": "KDTreeImpl is dead code",
                 "reason": "distinct signal"},
                {"kind": "dispatch", "target": "kdtree",
                 "title": "Investigate removing KDTreeImpl",
                 "reason": "concrete dead-code claim"},
                {"kind": "create", "ref": "keep",
                 "observations": ["obs:4"],
                 "summary": "JK-3003 is permanent, do not remove",
                 "reason": "keep claim preserved separately"},
                {"kind": "defer", "target": "keep",
                 "reason": "permanent keep claim; no removal dispatch"},
                {"kind": "create", "ref": "cosmetic",
                 "observations": ["obs:5"],
                 "summary": "settings icon slightly misaligned",
                 "reason": "weak cosmetic signal"},
                {"kind": "defer", "target": "cosmetic",
                 "reason": "cosmetic, does not merit workflow slot"},
                {"kind": "defer", "target": linked_cluster_id,
                 "reason": "linked knob candidate awaits structured flow"},
            ]}, "reason": "straightforward cases decided in one batch"},
        {"tool": "finish", "args": {"summary": "batch complete"},
         "reason": "all scoped clusters decided"},
    ])

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--judge", default="stub", choices=["stub", "local"])
    ap.add_argument("--model", default="hash")
    ap.add_argument("--path", default="agentic", choices=["agentic", "pipeline"])
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    out = args.out or tempfile.mkdtemp(prefix="ceres-lite-demo-")
    os.makedirs(out, exist_ok=True)
    kg = lite.LiteKG(os.path.join(out, "lite.db"), kgmod.get_embedder(args.model))
    kg.set_clock("2027-01-01T12:00:00+00:00")
    linked_cluster_id = seed(kg)
    workflow = DummyWorkflowSystem(); outcomes = []
    if args.path == "pipeline":
        summary = lite.Consolidator(kg, kgmod.get_judge(args.judge), today="2027-01-01").run()
        print(f"pipeline baseline: model_calls={summary['model_calls']}")
        for w in kg.db.execute("SELECT id,title FROM work_items WHERE status='ready' ORDER BY id").fetchall():
            d = dispatch_cluster(kg, w["id"], workflow, rationale="pipeline baseline dispatch")
            outcome = workflow.investigate(d["workflow_id"])
            outcomes.append({"work": w["title"], **outcome})
            print(f"dispatch {w['title']!r} -> {d['workflow_id']} outcome={outcome['state']}/{outcome.get('disposition')}")
        result = {"path": "pipeline", "model_calls": summary["model_calls"]}
    else:
        if args.judge == "local":
            from _common import local_ask
            judge = kgmod.get_judge("local"); judge.start()
            try:
                result = AgenticConsolidator(kg, lambda p: local_ask(p, max_tokens=1400), workflow_system=workflow, max_unclustered=20).run()
            finally:
                judge.close()
        else:
            result = AgenticConsolidator(kg, scripted_demo_model(linked_cluster_id), workflow_system=workflow, max_unclustered=20).run()
        print(f"agentic consolidator: model_calls={result['model_calls']} tool_calls={[c['tool'] for c in result['tool_calls']]}")
        for c in kg.list_clusters(limit=50):
            print(f"  cluster {c['id']} status={c['status']} workflow={c['workflow_state']} decision={c['dispatch_decision']} rep={c['representative_text'][:60]!r}")
            if c["workflow_id"]:
                outcome = workflow.investigate(c["workflow_id"])
                applied = apply_outcome(kg, c["work_id"], outcome)
                outcomes.append({"cluster": c["id"], **outcome})
                print(f"    outcome={outcome['state']}/{outcome.get('disposition')} applied={applied}")
    report = {"judge": args.judge, "path": args.path, "out": out,
              "result": {k: v for k, v in result.items() if k != "playbook"},
              "outcomes": outcomes,
              "clusters": [{k: c[k] for k in ("id", "guid", "status", "workflow_state", "disposition", "reinforcement", "workflow_id", "dispatch_epoch", "dispatch_decision", "dispatch_decision_reason")} for c in kg.list_clusters(limit=50)],
              "stats": kg.stats()}
    with open(os.path.join(out, "demo-report.json"), "w") as fh:
        json.dump(report, fh, indent=1, default=str)
    print(f"demo report: {os.path.join(out, 'demo-report.json')}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
