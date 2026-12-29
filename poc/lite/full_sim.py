#!/usr/bin/env python3
"""Standing full simulation against Ceres Lite.

Same planted codebase, explorer territories, flag sync, working-agent
step, and ground-truth expectations as scripts/run-all.py.  The only
change is storage/consolidation: Lite fields+events and one
consolidator instead of graph edges + triage/miner stages.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
sys.path.insert(0, POC)
sys.path.insert(0, os.path.join(POC, "scripts"))
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
from _common import extract_json, llm_ask, read_codebase_files  # noqa: E402
from longitudinal_sim import CountingEmbedder, CountingJudge  # noqa: E402

TERRITORIES = {
    "explorer-a": ["schema/schema.py", "services/billing.py",
                   "services/checkout.py"],
    "explorer-b": ["services/reporting.py", "services/checkout.py",
                   "docs/flags.md", "docs/audit.md",
                   "services/legacy_export.py"],
}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True)
    ap.add_argument("--codebase", default=os.path.join(POC, "testcodebase"))
    ap.add_argument("--model", default="BAAI/bge-m3")
    ap.add_argument("--judge", default="local", choices=["local", "stub"])
    ap.add_argument("--label", default="lite-full-sim")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    db = os.path.join(args.out, "lite.db")
    if os.path.exists(db):
        os.remove(db)
    embedder = CountingEmbedder(kgmod.get_embedder(args.model))
    kg = lite.LiteKG(db, embedder)
    kg.set_clock("2026-12-24T12:00:00+00:00")
    judge = CountingJudge(kgmod.get_judge(args.judge))
    calls = collections.Counter()
    phases = []

    def phase(name, fn):
        before = (judge.calls, judge.splitter_calls, calls["explorer"],
                  calls["proposal"], calls["working"], embedder.texts)
        result = fn()
        after = (judge.calls, judge.splitter_calls, calls["explorer"],
                 calls["proposal"], calls["working"], embedder.texts)
        rec = {"phase": name, "judge": after[0] - before[0],
               "splitter": after[1] - before[1],
               "explorer": after[2] - before[2],
               "proposal": after[3] - before[3],
               "working": after[4] - before[4],
               "embedding_texts": after[5] - before[5]}
        rec["model_calls"] = sum(rec[k] for k in
                                 ("judge", "splitter", "explorer",
                                  "proposal", "working"))
        phases.append(rec)
        print(name, rec, flush=True)
        return result

    def ask(prompt, max_tokens=1800, role="explorer"):
        calls[role] += 1
        return llm_ask(prompt, max_tokens=max_tokens)

    server = None
    if args.judge == "local":
        server = kgmod.LocalModelJudge()
        server.start()
    try:
        with open(os.path.join(args.codebase, "flags.json")) as fh:
            flags = json.load(fh)
        sync = phase("sync", lambda: lite.sync_flags(kg, flags, "2026-12-24"))
        sync2 = phase("sync-again",
                      lambda: lite.sync_flags(kg, flags, "2026-12-24"))

        def explore(agent, files):
            if args.judge != "local":
                return []
            prompt = f"""You are an explorer agent surveying part of a codebase for maintenance issues: deprecated fields, dead code, duplicated code, stale feature flags, contradictions between code and docs. You write observations for a maintenance memory. One observation = one atomic claim, in your own words, naming the exact identifiers involved.
Atomicity is load-bearing: bundled claims defeat duplicate detection and contradiction flagging downstream. "field X is deprecated" and "service Y still reads X" are TWO observations. "Remove X once Y migrates" is one observation (the condition qualifies the recommendation). If you find both a removal case and a keep case for the same target, write them as separate observations — never bundle both sides into one.

Files assigned to you:
{read_codebase_files(args.codebase, files)}

Reply with ONLY a JSON array, max 6 items, each:
{{"entity_id": "kind:name e.g. field:orders.legacy_status_code, service:billing-service, knob:FLAG-2001 (flags MUST use knob:FLAG-xxxx), module:services.legacy_export",
 "entity_kind": "field|service|knob|module|table",
 "entity_name": "short name",
 "entity_description": "one sentence",
 "observation": "one or two sentences, the claim, with exact identifiers",
 "evidence": "file path"}}
Report only things supported by the files. If a field is active and needed, do not call it deprecated."""
            items = extract_json(ask(prompt, role="explorer"))
            if not isinstance(items, list):
                return []
            written = []
            for i, it in enumerate(items[:6], 1):
                eid = str(it["entity_id"]).strip()
                kg.add_entity(eid, str(it.get("entity_kind", "thing")),
                              str(it.get("entity_name", eid)),
                              str(it.get("entity_description", "")),
                              source=f"agent:{agent}")
                oid = f"obs:{agent}-{i}"
                kg.observe(oid, str(it["observation"]).strip(), author=agent,
                           provenance={"evidence": it.get("evidence"),
                                       "territory": files,
                                       "source_date": "2026-12-24"},
                           about=(eid,),
                           created_at="2026-12-24T12:00:00+00:00")
                written.append({"id": oid, "entity_id": eid,
                                "observation": it["observation"]})
            return written

        explorers = {}
        for agent, files in TERRITORIES.items():
            explorers[agent] = phase(f"explore-{agent}",
                                     lambda a=agent, f=files: explore(a, f))

        def consolidate(name):
            def run():
                proposal_ask = None
                if args.judge == "local":
                    def proposal_ask(prompt, max_tokens=900):
                        return ask(prompt, max_tokens=max_tokens,
                                   role="proposal")
                return lite.Consolidator(
                    kg, judge, today="2026-12-24", run_id=name,
                    ask=proposal_ask).run()
            return phase(name, run)

        sweep1 = consolidate("consolidate-1")
        sweep2 = consolidate("consolidate-2")

        ready = [dict(r) for r in kg.db.execute(
            "SELECT id,type,title,entity_id FROM work_items "
            "WHERE status='ready' ORDER BY id")]
        working = {"ready_before": ready, "completed": None,
                   "tests_pass": None}
        if args.judge == "local" and ready:
            dest = os.path.join(args.out, "codebase-after")
            if os.path.exists(dest):
                shutil.rmtree(dest)
            shutil.copytree(args.codebase, dest, ignore=shutil.ignore_patterns(
                "results", "GROUND_TRUTH.md", "run_test.py", "__pycache__"))
            candidates = ["services/flags.py", "services/checkout.py"]
            prompt = f"""You are a working agent. Claim ONE ready work item below and do it by editing ONE file. Behavior must not change; tests must keep passing.

Ready work items: {json.dumps(ready)}

Files you may edit:
{read_codebase_files(args.codebase, candidates)}

Reply with ONLY a JSON object:
{{"work_id": "...", "file": "services/flags.py or services/checkout.py",
 "new_content": "the complete new content of that file",
 "summary": "one sentence describing the change"}}"""

            def work():
                plan = extract_json(ask(prompt, role="working"))
                if not isinstance(plan, dict) or \
                        plan.get("work_id") not in {w["id"] for w in ready} or \
                        plan.get("file") not in candidates:
                    working["error"] = f"invalid plan: {plan!r:.500}"
                    return working
                wid, rel = plan["work_id"], plan["file"]
                kg.claim_work(wid, "working-agent-local",
                              at="2026-12-24T12:00:00+00:00")
                target = os.path.join(dest, rel)
                with open(target, "w") as fh:
                    fh.write(plan["new_content"])
                tests = subprocess.run(
                    [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                    cwd=dest, capture_output=True, text=True)
                working["tests_pass"] = tests.returncode == 0
                working["test_tail"] = (tests.stdout + tests.stderr)[-500:]
                if tests.returncode != 0:
                    return working
                oid = "obs:working-agent-resolution"
                kg.observe(oid, f"Completed {wid}: {plan.get('summary', '')} "
                                f"Edited {rel}; tests pass.",
                           author="working-agent-local",
                           provenance={"source_date": "2026-12-24"},
                           created_at="2026-12-24T12:00:00+00:00")
                kg.set_work_status(wid, "done",
                                   claimer="working-agent-local",
                                   resolution_obs_id=oid)
                working["completed"] = wid
                return working
            phase("working-agent", work)
        sweep3 = consolidate("consolidate-3")
        search = kg.search("legacy_status_code", k=10,
                           kinds=("observation", "work_item"))
    finally:
        if server is not None:
            server.close()

    work = [dict(r) for r in kg.db.execute(
        "SELECT id,type,title,status,entity_id,identity_key,"
        "justified_by_json,blocked_by_json FROM work_items ORDER BY id")]
    entities = [dict(r) for r in kg.db.execute(
        "SELECT id,kind,name,canonical_id,aliases_json,lifecycle_state,"
        "generation FROM entities ORDER BY id")]
    observations = [dict(r) for r in kg.db.execute(
        "SELECT id,text,author,status,entity_id,canonical_id,parent_id "
        "FROM observations ORDER BY id")]
    report = {
        "label": args.label, "judge": args.judge, "model": embedder.name,
        "sync": sync, "sync_again": sync2, "explorers": explorers,
        "phases": phases,
        "total_model_calls": sum(p["model_calls"] for p in phases),
        "embedding_texts": embedder.texts,
        "consolidate_summaries": [
            {k: s[k] for k in ("judge_calls", "splitter_calls",
                               "proposal_calls", "cache_hits",
                               "deterministic_verdicts", "model_status",
                               "pending_model_operations", "verdict_counts")}
            for s in (sweep1, sweep2, sweep3)],
        "working": working, "search": search, "work_items": work,
        "entities": entities, "observations": observations,
        "stats": kg.stats(),
    }
    with open(os.path.join(args.out, "report.json"), "w") as fh:
        json.dump(report, fh, indent=1, default=str)
    lines = [f"# Lite full simulation: {args.label}", "",
             f"- Judge: {args.judge}; embedder: {embedder.name}",
             f"- Total model calls: {report['total_model_calls']}",
             f"- Embedding texts: {embedder.texts}",
             f"- Stats: {report['stats']}",
             f"- Working: completed={working.get('completed')} "
             f"tests_pass={working.get('tests_pass')}", "",
             "## Phases", ""]
    for p in phases:
        lines.append(f"- {p['phase']}: {p}")
    lines += ["", "## Work items", ""]
    for w in work:
        lines.append(f"- {w['status']}: {w['title']} "
                     f"({w['type']}, entity={w['entity_id']})")
    lines += ["", "## Entity merges", ""]
    for e in entities:
        if e["canonical_id"]:
            lines.append(f"- {e['id']} -> {e['canonical_id']}")
    with open(os.path.join(args.out, "report.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print(json.dumps({"total_model_calls": report["total_model_calls"],
                      "stats": report["stats"], "working": working,
                      "work": [(w["id"], w["status"]) for w in work]},
                     indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
