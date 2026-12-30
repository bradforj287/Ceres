#!/usr/bin/env python3
"""Offline Ceres Lite quickstart.

Default mode is deterministic and scripted: it exercises the durable
store, canonical structured decisions, dispatch reservation, dummy
workflow, and outcome recording without a model server or network.
Scripted mode is executor evidence only; it does not show that a
model chooses well.

Model mode uses an already-running OpenAI-compatible endpoint:

    CERES_LITE_BASE_URL=https://api.example.com/v1 \
    CERES_LITE_MODEL=<served-model-id> \
    python3 poc/lite/demo.py --mode model \
        --embedding-model BAAI/bge-m3

The endpoint is configuration, not part of the Ceres Lite contract.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
if POC not in sys.path:
    sys.path.insert(0, POC)

from lite import (  # noqa: E402
    AgenticConsolidator,
    DummyWorkflowSystem,
    LiteStore,
    OpenAICompatibleAdapter,
    ScriptedModel,
    apply_outcome,
    get_embedder,
)


OBSERVATIONS = [
    ("obs:1",
     "nothing appears to be reading legacy_status_code; we may be "
     "able to delete it",
     "agent:a"),
    ("obs:2",
     "legacy_status_code looks unread now, probably safe to remove",
     "agent:b"),
    ("obs:3", "KDTreeImpl is dead code; nothing imports it", "agent:c"),
    ("obs:4", "JK-3003 is permanent; do not remove it", "agent:a"),
    ("obs:5", "the settings page icon is slightly misaligned",
     "agent:d"),
]


def seed(store):
    for observation_id, text, author in OBSERVATIONS:
        store.observe(observation_id, text, author)
        print(f"write {observation_id} by {author} "
              "(independent trace)")
    linked = store.observe(
        "obs:knob-jk3003", "JK-3003 knob removal candidate",
        "workflow:knob-removal",
        external_namespace="knob-removal",
        external_link_id="JK-3003")
    rerun = store.observe(
        "obs:knob-jk3003-rerun", "JK-3003 knob removal candidate",
        "workflow:knob-removal",
        external_namespace="knob-removal",
        external_link_id="JK-3003")
    chain = store.get_observation_by_external_link(
        "knob-removal", "JK-3003")
    print(
        "linked knob-removal:JK-3003 "
        f"exists={chain['exists']} "
        f"cluster-of-one={bool(linked['cluster_id'])} "
        f"workflow_linked={chain['workflow']['linked']} "
        f"rerun already_inserted={rerun['already_inserted']} "
        f"existing={rerun['id']}")
    return linked["cluster_id"]


def scripted_demo_model(linked_cluster_id):
    """Deterministic decisions using the canonical contract."""
    return ScriptedModel([
        {"tool": "submit_decisions", "args": {
            "batch_id": "demo-pending", "decisions": [{
                "ref": "linked",
                "observation_ids": ["obs:knob-jk3003"],
                "action": "existing", "target": linked_cluster_id,
                "disposition": "defer",
                "rationale":
                    "linked knob candidate awaits structured flow"}]},
         "reason": "pending decisions first"},
        {"tool": "finish", "args": {"summary": "pending decided"},
         "reason": "scoped pending work decided"},
        {"tool": "submit_decisions", "args": {
            "batch_id": "demo-decisions", "decisions": [
                {"ref": "legacy",
                 "observation_ids": ["obs:1", "obs:2"],
                 "action": "create",
                 "summary": "legacy_status_code appears unread",
                 "disposition": "dispatch",
                 "title": "Investigate removing legacy_status_code",
                 "rationale":
                     "two independent agreeing traces; concrete "
                     "removal candidate, no prior workflow"},
                {"ref": "kdtree", "observation_ids": ["obs:3"],
                 "action": "create",
                 "summary": "KDTreeImpl is dead code",
                 "disposition": "dispatch",
                 "title": "Investigate removing KDTreeImpl",
                 "rationale": "concrete dead-code claim"},
                {"ref": "keep", "observation_ids": ["obs:4"],
                 "action": "create",
                 "summary": "JK-3003 is permanent, do not remove",
                 "disposition": "defer",
                 "rationale":
                     "permanent keep claim; no removal dispatch"},
                {"ref": "cosmetic", "observation_ids": ["obs:5"],
                 "action": "create",
                 "summary": "settings icon slightly misaligned",
                 "disposition": "defer",
                 "rationale":
                     "cosmetic, does not merit workflow slot"},
            ]},
         "reason": "complete context; decisions submitted together"},
        {"tool": "finish", "args": {"summary": "batch complete"},
         "reason": "all scoped clusters decided"},
    ])


def run_passes(store, model, workflow):
    passes = []
    for pass_index in range(8):
        result = AgenticConsolidator(
            store, model, workflow_system=workflow,
            max_unclustered=20, pass_index=pass_index).run()
        passes.append(result)
        if not any(result["outstanding"].values()):
            break
    return passes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="scripted",
                        choices=["scripted", "model"],
                        help="scripted is offline executor evidence; "
                             "model uses a configured endpoint")
    parser.add_argument("--embedding-model", default="hash",
                        help="hash (offline, non-semantic) or a "
                             "sentence-transformers model name")
    parser.add_argument("--base-url",
                        default=os.environ.get("CERES_LITE_BASE_URL"),
                        help="OpenAI-compatible base URL for model mode")
    parser.add_argument("--model",
                        default=os.environ.get("CERES_LITE_MODEL"),
                        help="served model id for model mode")
    parser.add_argument("--api-key-env", default="CERES_LITE_API_KEY",
                        help="environment variable holding an optional "
                             "API key for model mode")
    parser.add_argument("--output-tokens", type=int, default=8000,
                        help="runtime-adapter per-response request limit")
    parser.add_argument("--out",
                        help="optional directory for lite.db and "
                             "demo-report.json; default is in-memory")
    args = parser.parse_args(argv)

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        db_path = os.path.join(args.out, "lite.db")
    else:
        db_path = ":memory:"
    store = LiteStore(db_path, get_embedder(args.embedding_model))
    store.set_clock("2027-01-01T12:00:00+00:00")
    linked_cluster_id = seed(store)
    workflow = DummyWorkflowSystem()

    if args.mode == "model":
        if not args.base_url or not args.model:
            parser.error(
                "model mode requires --base-url/--model or "
                "CERES_LITE_BASE_URL/CERES_LITE_MODEL")
        model = OpenAICompatibleAdapter(
            base_url=args.base_url,
            model=args.model,
            api_key=os.environ.get(args.api_key_env),
            max_tokens=args.output_tokens)
    else:
        model = scripted_demo_model(linked_cluster_id)

    passes = run_passes(store, model, workflow)
    model_calls = sum(p["model_calls"] for p in passes)
    tool_calls = [call for p in passes for call in p["tool_calls"]]
    print(f"consolidator mode={args.mode} model_calls={model_calls} "
          f"tool_calls={[c['tool'] for c in tool_calls]}")

    outcomes = []
    clusters = sorted(store.list_clusters(limit=50),
                      key=lambda c: c["representative_text"])
    for cluster in clusters:
        print(
            f"  cluster status={cluster['status']} "
            f"workflow={cluster['workflow_state']} "
            f"decision={cluster['dispatch_decision']} "
            f"reinforcement={cluster['reinforcement']} "
            f"rep={cluster['representative_text'][:60]!r}")
        if cluster["workflow_id"]:
            outcome = workflow.investigate(cluster["workflow_id"])
            applied = apply_outcome(
                store, cluster["dispatch_id"], outcome)
            outcomes.append({"cluster_id": cluster["id"], **outcome})
            print(
                f"    outcome={outcome['state']}/"
                f"{outcome.get('disposition')} "
                f"cluster_status={applied['cluster_status']}")

    report = {
        "mode": args.mode,
        "embedding_model": args.embedding_model,
        "model_calls": model_calls,
        "tool_calls": tool_calls,
        "outstanding": passes[-1]["outstanding"],
        "outcomes": outcomes,
        "clusters": [
            {key: cluster[key] for key in (
                "id", "guid", "status", "workflow_state", "disposition",
                "reinforcement", "distinct_authors", "workflow_id",
                "dispatch_id", "dispatch_epoch", "dispatch_decision",
                "dispatch_decision_reason")}
            for cluster in store.list_clusters(limit=50)],
        "stats": store.stats(),
    }
    if args.out:
        report_path = os.path.join(args.out, "demo-report.json")
        with open(report_path, "w") as handle:
            json.dump(report, handle, indent=1, default=str)
        print(f"demo report: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
