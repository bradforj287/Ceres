#!/usr/bin/env python3
"""Acceptance fixtures for the fully agentic consolidator.

A. Agent-selected retrieval/dispatch:
   - small fixture: read all summaries, group paraphrases, zero
     semantic searches;
   - larger fixture: choose how to locate a buried match among many
     clusters; opposing claim preserved separately; high-impact
     singleton dispatched; heavily repeated weak signal deferred.
   Embeddings are available in both.  Playbook, tool calls, selected
   cluster IDs, dispatch/defer decisions and rationales are saved.

Scripted mode: a stronger agent authors the action sequence
(labelled honestly).  Local model mode: the local model chooses tools
itself through the same loop -- that is the local-agent evidence.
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
sys.path.insert(0, os.path.join(POC, "scripts"))
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
from lite.agentic import AgenticConsolidator, ScriptedModel  # noqa: E402
from lite.dummy_workflow import DummyWorkflowSystem  # noqa: E402


def seed_cluster(kg, tools, oid, text, author, summary):
    kg.observe(oid, text, author)
    created = tools.create_cluster(oid, summary, "seed fixture")
    tools.defer(created["id"], "seed fixture: pre-existing decision")
    return created["id"]


def small_fixture(model_factory, embedder):
    kg = lite.LiteKG(":memory:", embedder)
    kg.set_clock("2027-01-01T12:00:00+00:00")
    from lite.agentic import ConsolidatorTools
    tools = ConsolidatorTools(kg)
    cid = seed_cluster(
        kg, tools, "seed:1",
        "nothing appears to be reading legacy_status_code",
        "agent:seed", "legacy_status_code appears unread")
    kg.observe("obs:a", "legacy_status_code looks unused now",
               "agent:a")
    kg.observe("obs:b", "no remaining consumers of the old status flag",
               "agent:b")
    workflow = DummyWorkflowSystem()
    model = model_factory("small", {"cluster_id": cid})
    result = AgenticConsolidator(
        kg, model, workflow_system=workflow,
        max_unclustered=10).run()
    cluster = kg.get_cluster(cid)
    checks = {
        "paraphrases_grouped": all(
            o["cluster_id"] == cid for o in kg.list_observations()
            if o["id"] in ("obs:a", "obs:b")),
        "zero_semantic_searches": not any(
            c["tool"] == "search_meaning"
            for c in result["tool_calls"]),
        "read_summaries_early": any(
            c["tool"] == "list_cluster_summaries"
            for c in result["tool_calls"][:2]),
        "dispatched": cluster["workflow_state"] == "open",
    }
    return {"fixture": "small", "checks": checks, "result": result,
            "cluster": {k: cluster[k] for k in (
                "id", "guid", "status", "workflow_state",
                "reinforcement", "distinct_authors", "workflow_id",
                "dispatch_epoch", "dispatch_decision_reason")}}


def large_fixture(model_factory, embedder, n_noise=60):
    kg = lite.LiteKG(":memory:", embedder)
    kg.set_clock("2027-01-01T12:00:00+00:00")
    from lite.agentic import ConsolidatorTools
    tools = ConsolidatorTools(kg)
    buried = None
    for i in range(n_noise):
        cid = seed_cluster(
            kg, tools, f"seed:noise-{i}",
            f"module_{i} has a stale comment about old behavior {i}",
            "agent:seed", f"stale comment in module_{i}")
        if i == 37:
            buried = seed_cluster(
                kg, tools, "seed:buried",
                "the retry queue silently drops jobs when the disk "
                "fills", "agent:seed",
                "retry queue silently drops jobs on disk full")
    weak = seed_cluster(
        kg, tools, "seed:weak-0",
        "the settings page icon is slightly misaligned",
        "agent:seed", "settings icon slightly misaligned")
    for i in range(1, 6):
        oid = f"seed:weak-{i}"
        kg.observe(oid, f"settings icon alignment looks off by a "
                        f"pixel (report {i})", f"agent:weak-{i}")
        tools.join_cluster(oid, weak, "seed repeated weak signal")
    tools.defer(weak, "seed fixture: weak signal previously deferred")
    # Batch: buried paraphrase, opposing claim, high-impact singleton.
    kg.observe("obs:buried",
               "when storage fills up, queued retries vanish without "
               "any error", "agent:x")
    kg.observe("obs:opposing",
               "the retry queue must keep dropping jobs on disk full; "
               "that backpressure is intentional and load-bearing",
               "agent:y")
    kg.observe("obs:weak-new",
               "settings icon is still off by about a pixel",
               "agent:weak-new")
    kg.observe("obs:singleton",
               "the auth token cache never expires revoked tokens; "
               "revoked sessions stay valid indefinitely", "agent:z")
    workflow = DummyWorkflowSystem()
    model = model_factory("large", {"buried": buried, "weak": weak})
    result = AgenticConsolidator(
        kg, model, workflow_system=workflow,
        max_unclustered=10, max_tool_calls=80,
        max_model_calls=80).run()
    obs = {o["id"]: o for o in kg.list_observations(limit=500)}
    buried_cluster = kg.get_cluster(buried)
    weak_cluster = kg.get_cluster(weak)
    singleton_cluster_id = obs["obs:singleton"]["cluster_id"]
    singleton = kg.get_cluster(singleton_cluster_id) \
        if singleton_cluster_id else {}
    checks = {
        "buried_match_found": obs["obs:buried"]["cluster_id"] == buried,
        "opposing_preserved_separate":
            obs["obs:opposing"]["cluster_id"] not in (None, buried),
        "singleton_dispatched":
            singleton.get("workflow_state") == "open",
        "repeated_weak_deferred":
            weak_cluster.get("dispatch_decision") == "defer" and
            not weak_cluster.get("workflow_id"),
        "used_retrieval_tool": any(
            c["tool"] in ("search_meaning", "search_keyword")
            for c in result["tool_calls"]),
    }
    return {"fixture": "large", "n_noise_clusters": n_noise,
            "checks": checks, "result": result,
            "buried_cluster": {k: buried_cluster[k] for k in (
                "id", "reinforcement", "distinct_authors")},
            "weak_cluster": {k: weak_cluster[k] for k in (
                "id", "reinforcement", "dispatch_decision",
                "dispatch_decision_reason")},
            "singleton_cluster": {k: singleton.get(k) for k in (
                "id", "workflow_state", "dispatch_decision_reason")}}


def scripted_factory(name, ids):
    if name == "small":
        cid = ids["cluster_id"]
        return ScriptedModel([
            {"tool": "list_cluster_summaries", "args": {},
             "reason": "summaries fit; read together before searching"},
            {"tool": "join_cluster",
             "args": {"observation_id": "obs:a", "cluster_id": cid,
                      "reason": "paraphrase of unread flag"},
             "reason": "same issue, agreeing claim"},
            {"tool": "join_cluster",
             "args": {"observation_id": "obs:b", "cluster_id": cid,
                      "reason": "no consumers = unread"},
             "reason": "same issue, independent author"},
            {"tool": "prior_workflow_outcomes",
             "args": {"cluster_id": cid},
             "reason": "check existing investigation before dispatch"},
            {"tool": "dispatch",
             "args": {"cluster_id": cid,
                      "title": "Investigate removing legacy_status_code",
                      "rationale": "three independent traces agree the "
                                   "flag is unread; concrete removal "
                                   "candidate, no prior workflow"},
             "reason": "merits a workflow slot now"},
            {"tool": "finish", "args": {"summary": "grouped+dispatched"},
             "reason": "batch complete"},
        ])
    buried, weak = ids["buried"], ids["weak"]
    # Singleton cluster ID is created by the agent; dispatch/defer of
    # known clusters first, then create singleton and finish.  The
    # scripted dispatch of the singleton uses a dynamic model below.
    actions = [
        {"tool": "counts", "args": {},
         "reason": "assess volume before choosing retrieval"},
        {"tool": "search_meaning",
         "args": {"query": "retry queue drops jobs disk full", "k": 5},
         "reason": "too many summaries; locate buried match by meaning"},
        {"tool": "inspect_cluster", "args": {"cluster_id": buried},
         "reason": "verify original traces before joining"},
        {"tool": "join_cluster",
         "args": {"observation_id": "obs:buried",
                  "cluster_id": buried,
                  "reason": "same silent-drop issue, agreeing"},
         "reason": "buried paraphrase found"},
        {"tool": "preserve_competing",
         "args": {"observation_id": "obs:opposing",
                  "competing_cluster_id": buried,
                  "summary": "retry-queue dropping on disk full is "
                             "intentional backpressure",
                  "reason": "same issue, opposing claim; preserve"},
         "reason": "competing claim must not merge"},
        {"tool": "create_cluster",
         "args": {"observation_id": "obs:singleton",
                  "summary": "revoked auth tokens never expire",
                  "reason": "new high-impact issue"},
         "reason": "singleton, severe"},
        {"tool": "join_cluster",
         "args": {"observation_id": "obs:weak-new",
                  "cluster_id": weak,
                  "reason": "another repeat of cosmetic alignment"},
         "reason": "same weak issue, agreeing"},
        {"tool": "apply_consolidation",
         "args": {"batch_id": "large-fixture-decisions", "operations": [
             {"kind": "dispatch", "target": buried,
              "title": "Investigate retry queue silent drops",
              "reason": "independent traces agree jobs vanish on disk full"},
             {"kind": "defer", "target": weak,
              "reason": "six reports but cosmetic one-pixel alignment; "
                        "repeated weak signal does not merit a slot"},
         ]},
         "reason": "batch straightforward dispatch/defer decisions"},
    ]

    class DynamicScript(ScriptedModel):
        def __call__(self, prompt):
            if self.actions:
                return super().__call__(prompt)
            # Find singleton cluster ID from transcript in prompt.
            import re
            seg = prompt.rsplit('"tool": "create_cluster"', 1)[-1]
            m = re.findall(r"cluster:[0-9a-f-]{36}", seg)
            cid = m[0] if m else buried
            # Opposing cluster is awaiting in prompt scope.
            awaiting = prompt.split("Clusters awaiting judgment in scope:",1)[-1]
            pairs = re.findall(
                r'"id":"(cluster:[0-9a-f-]{36})"'
                r'(?:,"alias":"[^"]*")?,"guid":[^,]+,'
                r'"summary":"([^"]*)"', awaiting)
            cid = next((x for x, summary in pairs
                        if "revoked" in summary), cid)
            opposing = next((x for x, summary in pairs
                             if x != cid and "backpressure" in summary),
                            None)
            if not getattr(self, "_dispatched", False):
                self._dispatched = True
                ops = [{"kind": "dispatch", "target": cid,
                        "title": "Investigate revoked-token expiry",
                        "reason": "single observation but security-critical: "
                                  "revoked sessions valid indefinitely"}]
                if opposing:
                    ops.append({"kind": "defer", "target": opposing,
                                "reason": "competing intentional-backpressure "
                                          "claim preserved; no dispatch "
                                          "until investigators resolve"})
                return json.dumps({
                    "tool": "apply_consolidation",
                    "args": {"batch_id": "large-fixture-final",
                             "operations": ops},
                    "reason": "batch singleton dispatch + opposing defer"})
            return json.dumps({"tool": "finish",
                               "args": {"summary": "done"},
                               "reason": "batch complete"})

    return DynamicScript(actions)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--judge", default="scripted",
                    choices=["scripted", "local"])
    ap.add_argument("--model", default="hash")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    embedder = kgmod.get_embedder(args.model)
    if args.judge == "scripted":
        factory = scripted_factory
        reports = [small_fixture(factory, embedder),
                   large_fixture(factory, embedder)]
    else:
        from _common import local_ask
        judge = kgmod.get_judge("local")
        judge.start()
        try:
            factory = lambda name, ids: (  # noqa: E731
                lambda prompt: local_ask(prompt, max_tokens=8000))
            reports = [small_fixture(factory, embedder),
                       large_fixture(factory, embedder)]
        finally:
            judge.close()
    out = {"judge": args.judge, "embedding_model": args.model,
           "fixtures": reports,
           "all_checks_pass": all(
               all(r["checks"].values()) for r in reports)}
    text = json.dumps(out, indent=1, default=str)
    if args.out:
        with open(args.out, "w") as fh:
            fh.write(text)
    print(json.dumps({
        "judge": args.judge,
        "all_checks_pass": out["all_checks_pass"],
        "fixtures": [{"fixture": r["fixture"], "checks": r["checks"],
                      "model_calls": r["result"]["model_calls"],
                      "tool_calls": [c["tool"] for c in
                                     r["result"]["tool_calls"]],
                      "approx_tokens": r["result"]["approx_tokens"]}
                     for r in reports]}, indent=1))
    return 0 if out["all_checks_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
