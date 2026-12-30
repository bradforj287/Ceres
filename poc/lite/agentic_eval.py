#!/usr/bin/env python3
"""Acceptance fixtures for the fully agentic consolidator.

A. Agent-selected retrieval/dispatch:
   - small fixture: read all summaries, group paraphrases, zero
     semantic searches;
   - larger fixture: choose how to locate a buried match among many
     clusters; opposing claim kept in a separate ordinary cluster; high-impact
     singleton dispatched; heavily repeated weak signal deferred.
   Embeddings are available in both.  Playbook, tool calls, selected
   cluster IDs, dispatch/defer decisions and rationales are saved.

Scripted mode: a stronger agent authors the action sequence
(labelled honestly; executor evidence only).  Model mode: a
configured OpenAI-compatible model chooses tools itself through the
same loop -- that is inference evidence.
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
from lite import (  # noqa: E402
    AgenticConsolidator, DummyWorkflowSystem, LiteStore,
    OpenAICompatibleAdapter, ScriptedModel, get_embedder)
from lite.agentic import ConsolidatorTools  # noqa: E402


def seed_cluster(store, tools, oid, text, author, summary):
    store.observe(oid, text, author)
    created = tools.create_cluster(oid, summary, "seed fixture")
    tools.defer(created["id"], "seed fixture: pre-existing decision")
    return created["id"]


def small_fixture(model_factory, embedder):
    store = LiteStore(":memory:", embedder)
    store.set_clock("2027-01-01T12:00:00+00:00")
    tools = ConsolidatorTools(store)
    cid = seed_cluster(
        store, tools, "seed:1",
        "nothing appears to be reading legacy_status_code",
        "agent:seed", "legacy_status_code appears unread")
    store.observe("obs:a", "legacy_status_code looks unused now",
               "agent:a")
    store.observe("obs:b", "no remaining consumers of the old status flag",
               "agent:b")
    workflow = DummyWorkflowSystem()
    model = model_factory("small", {"cluster_id": cid})
    result = AgenticConsolidator(
        store, model, workflow_system=workflow,
        max_unclustered=10).run()
    cluster = store.get_cluster(cid)
    checks = {
        "paraphrases_grouped": all(
            o["cluster_id"] == cid for o in store.list_observations()
            if o["id"] in ("obs:a", "obs:b")),
        "zero_semantic_searches": not any(
            c["tool"] == "search_meaning"
            for c in result["tool_calls"]),
        "summaries_in_prepared_context":
            result["prepared_context"]["cluster_history"]["complete"]
            and result["prepared_context"]["cluster_history"]["returned"] == 1,
        "dispatched": cluster["workflow_state"] == "open",
    }
    return {"fixture": "small", "checks": checks, "result": result,
            "cluster": {k: cluster[k] for k in (
                "id", "guid", "status", "workflow_state",
                "reinforcement", "distinct_authors", "workflow_id",
                "dispatch_epoch", "dispatch_decision_reason")}}


def large_fixture(model_factory, embedder, n_noise=60):
    store = LiteStore(":memory:", embedder)
    store.set_clock("2027-01-01T12:00:00+00:00")
    tools = ConsolidatorTools(store)
    buried = None
    for i in range(n_noise):
        cid = seed_cluster(
            store, tools, f"seed:noise-{i}",
            f"module_{i} has a stale comment about old behavior {i}",
            "agent:seed", f"stale comment in module_{i}")
        if i == 37:
            buried = seed_cluster(
                store, tools, "seed:buried",
                "the retry queue silently drops jobs when the disk "
                "fills", "agent:seed",
                "retry queue silently drops jobs on disk full")
    weak = seed_cluster(
        store, tools, "seed:weak-0",
        "the settings page icon is slightly misaligned",
        "agent:seed", "settings icon slightly misaligned")
    for i in range(1, 6):
        oid = f"seed:weak-{i}"
        store.observe(oid, f"settings icon alignment looks off by a "
                        f"pixel (report {i})", f"agent:weak-{i}")
        tools.join_cluster(oid, weak, "seed repeated weak signal")
    tools.defer(weak, "seed fixture: weak signal previously deferred")
    # Make the buried match deterministically absent from the first
    # prepared summary page (same-timestamp UUID order is random):
    # retrieval, not luck, must locate it.  Weak stays recent.
    store.db.execute(
        "UPDATE clusters SET updated_at=? WHERE id=?",
        ("2026-12-01T12:00:00+00:00", buried))
    store.db.execute(
        "UPDATE clusters SET updated_at=? WHERE id=?",
        ("2027-01-01T12:00:01+00:00", weak))
    store.db.commit()
    # Batch: buried paraphrase, opposing claim, high-impact singleton.
    store.observe("obs:buried",
               "when storage fills up, queued retries vanish without "
               "any error", "agent:x")
    store.observe("obs:opposing",
               "the retry queue must keep dropping jobs on disk full; "
               "that backpressure is intentional and load-bearing",
               "agent:y")
    store.observe("obs:weak-new",
               "settings icon is still off by about a pixel",
               "agent:weak-new")
    store.observe("obs:singleton",
               "the auth token cache never expires revoked tokens; "
               "revoked sessions stay valid indefinitely", "agent:z")
    workflow = DummyWorkflowSystem()
    model = model_factory("large", {"buried": buried, "weak": weak})
    result = AgenticConsolidator(
        store, model, workflow_system=workflow,
        max_unclustered=10, max_tool_calls=80,
        max_model_calls=80).run()
    obs = {o["id"]: o for o in store.list_observations(limit=500)}
    buried_cluster = store.get_cluster(buried)
    weak_cluster = store.get_cluster(weak)
    singleton_cluster_id = obs["obs:singleton"]["cluster_id"]
    singleton = store.get_cluster(singleton_cluster_id) \
        if singleton_cluster_id else {}
    checks = {
        "buried_match_found": obs["obs:buried"]["cluster_id"] == buried,
        "opposing_separate_cluster":
            obs["obs:opposing"]["cluster_id"] not in (None, buried),
        "singleton_dispatched":
            singleton.get("workflow_state") == "open",
        "repeated_weak_deferred":
            weak_cluster.get("dispatch_decision") == "defer" and
            not weak_cluster.get("workflow_id"),
        "used_retrieval_tool": any(
            c["tool"] in ("search_meaning", "search_keyword",
                          "search_identifier",
                          "list_cluster_summaries")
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
            {"tool": "submit_decisions", "args": {
                "batch_id": "small-fixture", "decisions": [{
                    "ref": "legacy",
                    "observation_ids": ["obs:a", "obs:b"],
                    "action": "join", "target": cid,
                    "disposition": "dispatch",
                    "title": "Investigate removing legacy_status_code",
                    "rationale": "three independent traces agree the flag is unread; concrete removal candidate, no prior workflow"}]},
             "reason": "complete summaries supplied; act without search"},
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
        {"tool": "create_cluster",
         "args": {"observation_id": "obs:opposing",
                  "summary": "retry-queue dropping on disk full is "
                             "intentional backpressure",
                  "reason": "opposing claim; ordinary separate cluster"},
         "reason": "opposing claim must not merge"},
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
        {"tool": "submit_decisions",
         "args": {"batch_id": "large-fixture-decisions", "decisions": [
             {"ref": "buried", "observation_ids": ["obs:buried"],
              "action": "existing", "target": buried,
              "disposition": "dispatch",
              "title": "Investigate retry queue silent drops",
              "rationale": "independent traces agree jobs vanish on disk full"},
             {"ref": "weak", "observation_ids": ["obs:weak-new"],
              "action": "existing", "target": weak,
              "disposition": "defer",
              "rationale": "six reports but cosmetic one-pixel alignment; repeated weak signal does not merit a slot"},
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
            awaiting = prompt.split('"awaiting_judgment":',1)[-1]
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
                decisions = [{
                    "ref": "singleton",
                    "observation_ids": ["obs:singleton"],
                    "action": "existing", "target": cid,
                    "disposition": "dispatch",
                    "title": "Investigate revoked-token expiry",
                    "rationale": "single observation but security-critical: revoked sessions valid indefinitely"}]
                if opposing:
                    decisions.append({
                        "ref": "opposing",
                        "observation_ids": ["obs:opposing"],
                        "action": "existing", "target": opposing,
                        "disposition": "defer",
                        "rationale": "opposing intentional-backpressure claim kept separate; no dispatch until investigators resolve"})
                return json.dumps({
                    "tool": "submit_decisions",
                    "args": {"batch_id": "large-fixture-final",
                             "decisions": decisions},
                    "reason": "batch singleton dispatch + opposing defer"})
            return json.dumps({"tool": "finish",
                               "args": {"summary": "done"},
                               "reason": "batch complete"})

    return DynamicScript(actions)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="scripted",
                        choices=["scripted", "model"],
                        help="scripted is executor evidence; model "
                             "uses a configured endpoint")
    parser.add_argument("--embedding-model", default="hash",
                        help="hash (offline, non-semantic) or a "
                             "sentence-transformers model name")
    parser.add_argument("--base-url",
                        default=os.environ.get("CERES_LITE_BASE_URL"))
    parser.add_argument("--model",
                        default=os.environ.get("CERES_LITE_MODEL"))
    parser.add_argument("--api-key-env", default="CERES_LITE_API_KEY")
    parser.add_argument("--out")
    parser.add_argument("--output-tokens", type=int, default=8000)
    args = parser.parse_args(argv)
    embedder = get_embedder(args.embedding_model)
    if args.mode == "scripted":
        factory = scripted_factory
    else:
        if not args.base_url or not args.model:
            parser.error(
                "model mode requires --base-url/--model or "
                "CERES_LITE_BASE_URL/CERES_LITE_MODEL")
        factory = lambda name, ids: OpenAICompatibleAdapter(  # noqa: E731
            base_url=args.base_url, model=args.model,
            api_key=os.environ.get(args.api_key_env),
            max_tokens=args.output_tokens)
    reports = [small_fixture(factory, embedder),
               large_fixture(factory, embedder)]
    out = {"mode": args.mode,
           "embedding_model": args.embedding_model,
           "fixtures": reports,
           "all_checks_pass": all(
               all(r["checks"].values()) for r in reports)}
    text = json.dumps(out, indent=1, default=str)
    if args.out:
        with open(args.out, "w") as handle:
            handle.write(text)
    print(json.dumps({
        "mode": args.mode,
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
