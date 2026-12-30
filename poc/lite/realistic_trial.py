#!/usr/bin/env python3
"""Realistic-codebase vetting trial for Ceres Lite.

Explorer agents get random task framings + random file subsets from a
real codebase.  Observer independence lock-in: explorers read ONLY
the codebase/system of record -- never Ceres observation/cluster
data, never each other's observations.  They write cheap arbitrary
maintenance observations.  The consolidator clusters/reinforces,
judges dispatch, and creates workflow items in the dummy workflow
system.  Output is a JSON report for qualitative vetting of
observations, clusters, and dispatch decisions -- not only metrics.

Run on the local machine (Local model local):
  constellation-lab/.venv/bin/python poc/lite/realistic_trial.py \
    --repo ~/example-bridge --out /tmp/lite-realistic \
    --judge local --model BAAI/bge-m3 --explorers 4 --seed 7
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
sys.path.insert(0, POC)
sys.path.insert(0, os.path.join(POC, "scripts"))
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
from lite.dummy_workflow import (  # noqa: E402
    DummyWorkflowSystem, apply_outcome, dispatch_cluster)

TASKS = [
    "You were fixing a flaky stream reconnect and noticed maintenance "
    "issues along the way.",
    "You were adding a new device type and noticed dead or duplicated "
    "code.",
    "You were debugging battery drain and noticed questionable "
    "defaults or missing guards.",
    "You were reviewing error handling and noticed silent failures or "
    "stale comments.",
    "You were tracing a config bug and noticed confusing naming or "
    "obsolete paths.",
    "You were writing tests and noticed untestable or duplicated "
    "logic.",
]
EXTS = (".mjs", ".js", ".ts", ".py")


def collect_files(repo, rng, per_explorer=3):
    files = []
    for root, dirs, names in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in
                   ("node_modules", ".git", "clips")]
        for n in names:
            if n.endswith(EXTS) and ".test." not in n:
                files.append(os.path.relpath(os.path.join(root, n), repo))
    files.sort()
    rng.shuffle(files)
    return files


def read_excerpt(repo, rel, limit=6000):
    try:
        with open(os.path.join(repo, rel), errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def explore(ask, repo, agent, task, files):
    body = "\n\n".join(f"=== {f} ===\n{read_excerpt(repo, f)}"
                       for f in files)
    prompt = (
        f"{task}\n\nRead ONLY the code below (the system of record). "
        "Write down arbitrary maintenance observations you genuinely "
        "notice: dead code, duplication, stale comments, missing "
        "guards, confusing naming, questionable defaults. Do not "
        "invent issues. Each observation must name the exact "
        "identifier/file it concerns. Reply JSON only: "
        '{"observations": [{"entity_id": "module:<path-or-name>", '
        '"entity_kind": "module", "entity_name": "...", '
        '"observation": "..."}]} with at most 4 observations.\n\n'
        + body)
    raw = ask(prompt, max_tokens=1200)
    try:
        data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        return data.get("observations") or []
    except Exception:
        return []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--judge", default="local",
                    choices=["stub", "local"])
    ap.add_argument("--model", default="BAAI/bge-m3")
    ap.add_argument("--explorers", type=int, default=4)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--path", default="agentic",
                    choices=["agentic", "pipeline"])
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    rng = random.Random(args.seed)
    files = collect_files(args.repo, rng)
    kg = lite.LiteKG(os.path.join(args.out, "lite.db"),
                     kgmod.get_embedder(args.model))
    kg.set_clock("2026-12-29T12:00:00+00:00")
    judge = kgmod.get_judge(args.judge)
    ask = None
    if args.judge == "local":
        from _common import local_ask
        ask = local_ask
    if args.judge == "local":
        judge.start()  # starts local model server for explorers too
    explorer_log = []
    for i in range(args.explorers):
        agent = f"explorer-{chr(97 + i)}"
        task = TASKS[i % len(TASKS)]
        subset = files[i * 3:(i + 1) * 3] or files[:3]
        items = explore(ask, args.repo, agent, task, subset) \
            if ask else []
        written = []
        for j, item in enumerate(items, 1):
            eid = str(item.get("entity_id") or "module:unknown").strip()
            text = str(item.get("observation") or "").strip()
            if not text:
                continue
            kg.add_entity(eid, str(item.get("entity_kind") or "module"),
                          str(item.get("entity_name") or eid), "",
                          source=f"agent:{agent}")
            oid = f"obs:{agent}-{j}"
            kg.observe(oid, text, author=agent, about=(eid,),
                       provenance={"files": subset, "task": task})
            written.append({"id": oid, "entity_id": eid, "text": text})
        explorer_log.append({"agent": agent, "task": task,
                             "files": subset, "written": written})
        print(f"[{agent}] files={subset} observations={len(written)}",
              flush=True)

    def proposal_ask(prompt, max_tokens=900):
        return ask(prompt, max_tokens=max_tokens)

    workflow = DummyWorkflowSystem()
    dispatches = []
    if args.path == "agentic" and ask:
        from lite.agentic import AgenticConsolidator
        result = AgenticConsolidator(
            kg, lambda p: ask(p, max_tokens=2000),
            workflow_system=workflow,
            max_unclustered=max(20, len(kg.list_observations(limit=500))),
            max_tool_calls=120, max_model_calls=120).run()
        summary = {"judge_calls": 0, "splitter_calls": 0,
                   "proposal_calls": result["model_calls"],
                   "model_calls": result["model_calls"],
                   "model_status": "agentic",
                   "tool_calls": [c["tool"] for c in result["tool_calls"]],
                   "transcript": result["transcript"]}
        for c in kg.list_clusters(limit=200):
            if c["workflow_id"]:
                outcome = workflow.investigate(c["workflow_id"])
                applied = apply_outcome(kg, c["work_id"], outcome)
                dispatches.append({
                    "cluster_id": c["id"], "title": c["representative_text"],
                    "workflow_id": c["workflow_id"],
                    "client_id": c["idempotency_key"],
                    "rationale": c["dispatch_decision_reason"],
                    "outcome": outcome, "applied": applied})
    else:
        summary = lite.Consolidator(
            kg, judge, today="2026-12-29",
            ask=proposal_ask if ask else None).run()
        for w in kg.db.execute(
                "SELECT id,title,status,entity_id FROM work_items "
                "WHERE status='ready' ORDER BY id").fetchall():
            d = dispatch_cluster(
                kg, w["id"], workflow,
                rationale="pipeline baseline dispatch")
            outcome = workflow.investigate(d["workflow_id"])
            applied = apply_outcome(kg, w["id"], outcome)
            dispatches.append({"work_id": w["id"], "title": w["title"],
                               "entity_id": w["entity_id"],
                               "workflow_id": d["workflow_id"],
                               "client_id": d["client_id"],
                               "outcome": outcome, "applied": applied})
    report = {
        "repo": args.repo, "seed": args.seed, "judge": args.judge,
        "explorers": explorer_log,
        "path": args.path,
        "consolidation": {k: summary.get(k) for k in (
            "judge_calls", "splitter_calls", "proposal_calls",
            "model_calls", "model_status", "tool_calls")},
        "clusters": [{k: c[k] for k in (
            "id", "guid", "status", "workflow_state", "disposition",
            "reinforcement", "distinct_authors",
            "representative_text", "entity_id")}
            for c in kg.list_clusters(limit=200)],
        "work": [dict(r) for r in kg.db.execute(
            "SELECT id,title,status,entity_id,cluster_id,"
            "dispatch_rationale FROM work_items ORDER BY id")],
        "dispatches": dispatches, "stats": kg.stats(),
    }
    if args.judge == "local":
        judge.close()
    with open(os.path.join(args.out, "report.json"), "w") as fh:
        json.dump(report, fh, indent=1)
    print(json.dumps({"observations": sum(
        len(e["written"]) for e in explorer_log),
        "clusters": len(report["clusters"]),
        "work": len(report["work"]),
        "dispatches": len(dispatches),
        "consolidation": report["consolidation"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
