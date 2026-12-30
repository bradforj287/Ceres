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
    """Deterministic synthetic agent using the canonical contract.

    Pass 1 resolves the pre-existing linked cluster awaiting judgment;
    pass 2 receives the five observations plus complete cluster
    history in prepared context and submits all decisions together.
    """
    return ScriptedModel([
        {"tool": "submit_decisions", "args": {
            "batch_id": "demo-pending", "decisions": [{
                "ref": "linked",
                "observation_ids": ["obs:knob-jk3003"],
                "action": "existing", "target": linked_cluster_id,
                "disposition": "defer",
                "rationale": "linked knob candidate awaits structured flow"}]},
         "reason": "pending decisions first"},
        {"tool": "finish", "args": {"summary": "pending decided"},
         "reason": "scoped pending work decided"},
        {"tool": "submit_decisions", "args": {
            "batch_id": "demo-decisions", "decisions": [
                {"ref": "legacy", "observation_ids": ["obs:1", "obs:2"],
                 "action": "create",
                 "summary": "legacy_status_code appears unread",
                 "disposition": "dispatch",
                 "title": "Investigate removing legacy_status_code",
                 "rationale": "two independent agreeing traces; concrete removal candidate, no prior workflow"},
                {"ref": "kdtree", "observation_ids": ["obs:3"],
                 "action": "create", "summary": "KDTreeImpl is dead code",
                 "disposition": "dispatch",
                 "title": "Investigate removing KDTreeImpl",
                 "rationale": "concrete dead-code claim"},
                {"ref": "keep", "observation_ids": ["obs:4"],
                 "action": "create",
                 "summary": "JK-3003 is permanent, do not remove",
                 "disposition": "defer",
                 "rationale": "permanent keep claim; no removal dispatch"},
                {"ref": "cosmetic", "observation_ids": ["obs:5"],
                 "action": "create",
                 "summary": "settings icon slightly misaligned",
                 "disposition": "defer",
                 "rationale": "cosmetic, does not merit workflow slot"},
            ]}, "reason": "complete context; decisions submitted together"},
        {"tool": "finish", "args": {"summary": "batch complete"},
         "reason": "all scoped clusters decided"},
    ])

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--judge", default="stub", choices=["stub", "local"])
    ap.add_argument("--model", default="hash")
    ap.add_argument("--path", default="agentic", choices=["agentic", "pipeline"])
    ap.add_argument("--out")
    ap.add_argument("--output-tokens", type=int, default=8000,
                    help="runtime-adapter per-response request limit")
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
            from lite.runtime_adapter import OpenAICompatibleAdapter
            judge = kgmod.get_judge("local"); judge.start()
            model = OpenAICompatibleAdapter(
                max_tokens=args.output_tokens)
            try:
                passes = []
                for pass_index in range(8):
                    result = AgenticConsolidator(
                        kg, model, workflow_system=workflow,
                        max_unclustered=20, pass_index=pass_index).run()
                    passes.append(result)
                    if not any(result["outstanding"].values()):
                        break
                result = {**passes[-1], "passes": passes,
                          "model_calls": sum(p["model_calls"] for p in passes),
                          "tool_calls": [c for p in passes for c in p["tool_calls"]],
                          "diagnostics": [d for p in passes for d in p["diagnostics"]]}
            finally:
                judge.close()
        else:
            model = scripted_demo_model(linked_cluster_id)
            passes = []
            for pass_index in range(8):
                result = AgenticConsolidator(
                    kg, model, workflow_system=workflow,
                    max_unclustered=20, pass_index=pass_index).run()
                passes.append(result)
                if not any(result["outstanding"].values()):
                    break
            result = {**passes[-1], "passes": passes,
                      "model_calls": sum(p["model_calls"] for p in passes),
                      "tool_calls": [c for p in passes for c in p["tool_calls"]],
                      "diagnostics": [d for p in passes for d in p["diagnostics"]]}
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
