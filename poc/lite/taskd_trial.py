#!/usr/bin/env python3
"""Task D: measure consolidation value on a realistic codebase.

Overlapping independent observers (each file seen by exactly two
observers, different task framings, write-only independence) produce
a frozen observation set.  The same frozen input is replayed through
three arms at comparable cost ceiling:
  raw      -- stateless single-agent review of all observations
  pipeline -- fixed-sequence Consolidator baseline
  agentic  -- fully agentic consolidator (primary path)
A blind reviewer (anonymized, shuffled candidates) builds gold
distinct actionable issues and maps each candidate to gold /
duplicate / false.  Report tokens + calls per verified issue.
Dummy workflow completions never establish usefulness; only blind
review does.

Run on mini:
  constellation-lab/.venv/bin/python poc/lite/taskd_trial.py \
    --repo /tmp/taskd/snapshot --out /tmp/taskd/run1 \
    --judge local --model BAAI/bge-m3 --seed 7
Replay only:
  python3 poc/lite/taskd_trial.py --observations frozen.json \
    --out /tmp/taskd/replay --judge stub
"""
from __future__ import annotations
import argparse, hashlib, json, os, random, sys, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__)); POC = os.path.dirname(HERE)
sys.path.insert(0, POC); sys.path.insert(0, os.path.join(POC, "scripts"))
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
from lite.agentic import AgenticConsolidator  # noqa: E402
from lite.dummy_workflow import DummyWorkflowSystem  # noqa: E402
from lite.realistic_trial import TASKS, explore  # noqa: E402

# 12 files, each seen by exactly 2 of 8 observers (two partitions).
PARTITIONS = [
    [["src/config.mjs", "src/clip.mjs", "src/state.mjs"],
     ["src/ws-server.mjs", "src/live-still.mjs", "src/bridge-id.mjs"],
     ["src/device-view.mjs", "src/boot.mjs", "src/redact.mjs"],
     ["server.mjs", "streams.mjs", "src/client.mjs"]],
    [["src/live-still.mjs", "src/bridge-id.mjs", "src/device-view.mjs"],
     ["src/boot.mjs", "src/redact.mjs", "server.mjs"],
     ["streams.mjs", "src/client.mjs", "src/config.mjs"],
     ["src/clip.mjs", "src/state.mjs", "src/ws-server.mjs"]],
]

class UsageAsk:
    """LocalModel ask capturing API usage tokens per call."""
    def __init__(self, role="model"):
        self.role = role; self.calls = []
    def __call__(self, prompt, max_tokens=1400):
        body = json.dumps({"model": "local_1_5",
            "messages": [{"role": "user", "content": prompt}],
            "reasoning_effort": "low", "max_tokens": max_tokens}).encode()
        req = urllib.request.Request(
            "http://127.0.0.1:8000/v1/chat/completions", data=body,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                data = json.load(r)
        except Exception as e:
            raise kgmod.ModelUnavailable(f"model endpoint: {e}",
                                         retryable=True) from e
        usage = data.get("usage") or {}
        self.calls.append({"role": self.role,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "approx_tokens": max(1, len(prompt) // 4)})
        return data["choices"][0]["message"].get("content") or ""
    def totals(self):
        return {"calls": len(self.calls),
            "prompt_tokens": sum(c["prompt_tokens"] or 0 for c in self.calls),
            "completion_tokens": sum(c["completion_tokens"] or 0 for c in self.calls),
            "approx_prompt_tokens": sum(c["approx_tokens"] for c in self.calls)}

def parse_json(raw, default=None):
    try:
        return json.loads(str(raw)[str(raw).index("{"):str(raw).rindex("}") + 1])
    except Exception:
        return default

def discover(repo, ask, seed=7):
    rng = random.Random(seed)
    manifest = {}
    for part in PARTITIONS:
        for subset in part:
            for rel in subset:
                path = os.path.join(repo, rel)
                if os.path.exists(path) and rel not in manifest:
                    with open(path, "rb") as fh:
                        manifest[rel] = hashlib.sha256(fh.read()).hexdigest()
    observations, log = [], []
    i = 0
    for part in PARTITIONS:
        for subset in part:
            agent = f"observer-{i}"; task = TASKS[i % len(TASKS)]; i += 1
            items = explore(ask, repo, agent, task, subset) if ask else []
            written = []
            for j, item in enumerate(items[:4], 1):
                text = str(item.get("observation") or "").strip()
                if not text:
                    continue
                obs = {"id": f"obs:{agent}-{j}", "text": text,
                       "author": agent,
                       "entity_id": str(item.get("entity_id") or "module:unknown"),
                       "entity_kind": str(item.get("entity_kind") or "module"),
                       "entity_name": str(item.get("entity_name") or item.get("entity_id") or "unknown"),
                       "files": subset, "task": task}
                observations.append(obs); written.append(obs)
            log.append({"agent": agent, "task": task, "files": subset,
                        "observations": len(written),
                        "cap_saturated": len(items) >= 4})
            print(f"[{agent}] files={subset} obs={len(written)}", flush=True)
    return observations, {"manifest_sha256": manifest, "observers": log}

def fresh_kg(embedder, observations):
    kg = lite.LiteKG(":memory:", embedder)
    kg.set_clock("2026-12-29T12:00:00+00:00")
    for o in observations:
        if o.get("entity_id"):
            kg.add_entity(o["entity_id"], o.get("entity_kind") or "module",
                          o.get("entity_name") or o["entity_id"], "",
                          source=f"agent:{o['author']}")
        kg.observe(o["id"], o["text"], author=o["author"],
                   about=(o["entity_id"],) if o.get("entity_id") else (),
                   provenance={"files": o.get("files"), "task": o.get("task")})
    return kg

def arm_raw(observations, ask):
    prompt = ("You are reviewing maintenance observations from independent "
        "agents. Cluster duplicates/paraphrases and list distinct "
        "actionable candidate issues. Preserve opposing claims separately. "
        "Reply JSON only: {\"candidates\": [{\"title\": \"...\", "
        "\"observation_ids\": [\"...\"], \"rationale\": \"...\"}]}\n\n" +
        json.dumps(observations, indent=1))
    raw = ask(prompt, max_tokens=2000) if ask else "{}"
    data = parse_json(raw, {}) or {}
    return data.get("candidates") or []

def arm_pipeline(observations, embedder, judge, ask):
    kg = fresh_kg(embedder, observations)
    summary = lite.Consolidator(kg, judge, today="2026-12-29",
                                ask=ask).run()
    candidates = []
    for w in kg.db.execute(
            "SELECT * FROM work_items WHERE status IN "
            "('ready','blocked','proposed') ORDER BY id"):
        candidates.append({"title": w["title"],
            "observation_ids": json.loads(w["justified_by_json"] or "[]"),
            "rationale": w["description"] or ""})
    return candidates, {"model_calls": summary["model_calls"]}

def arm_agentic(observations, embedder, ask):
    kg = fresh_kg(embedder, observations)
    workflow = DummyWorkflowSystem()
    # Bounded invocations: batches of 8, repeated until clustered
    # and dispositioned or pass cap. Each pass is one consolidator
    # invocation with its own budget; unfinished work persists.
    result = {"model_calls": 0, "tool_calls": [], "approx_tokens": 0,
              "passes": []}
    for _pass in range(10):
        r = AgenticConsolidator(
            kg, lambda p: ask(p, max_tokens=700),
            workflow_system=workflow, max_unclustered=8,
            max_tool_calls=60, max_model_calls=60).run()
        result["model_calls"] += r["model_calls"]
        result["tool_calls"] += r["tool_calls"]
        result["approx_tokens"] += r["approx_tokens"]
        result["passes"].append({"paused": r.get("paused"),
            "remaining": r.get("remaining_unclustered_in_batch")})
        unclustered = kg.db.execute(
            "SELECT COUNT(*) FROM observations WHERE status='active' "
            "AND cluster_id IS NULL").fetchone()[0]
        undispositioned = [c for c in kg.list_clusters(limit=200)
            if not c["dispatch_decision"] and not c["workflow_id"]]
        if not unclustered:
            break
        if r["model_calls"] == 0:
            break
    candidates = []
    for c in kg.list_clusters(limit=200):
        members = [o["id"] for o in kg.list_observations(cluster_id=c["id"])]
        if c["dispatch_decision"] == "dispatch" or c["workflow_id"]:
            candidates.append({"title": c["representative_text"],
                "observation_ids": members,
                "rationale": c["dispatch_decision_reason"] or ""})
    return candidates, {"model_calls": result["model_calls"],
        "tool_calls": [c["tool"] for c in result["tool_calls"]],
        "passes": result["passes"],
        "approx_tokens": result["approx_tokens"],
        "clusters": len(kg.list_clusters(limit=200)),
        "deferred": [c["representative_text"] for c in
                     kg.list_clusters(limit=200)
                     if c["dispatch_decision"] == "defer"]}

def blind_review(observations, arms, ask, seed=7):
    rng = random.Random(seed)
    anonymized = []
    for arm, candidates in arms.items():
        for idx, cand in enumerate(candidates):
            anonymized.append({"candidate_key": f"{arm}:{idx}",
                               **cand})
    shuffled = anonymized[:]; rng.shuffle(shuffled)
    public = [{k: c[k] for k in ("title", "observation_ids", "rationale")}
              for c in shuffled]
    prompt = (
        "Blind review. First build the gold list of distinct actionable "
        "maintenance issues from the observations (grounded, specific, "
        "plausible benefit; purely stylistic excluded). Then map each "
        "candidate (in given order) to a gold issue index, or "
        "\"duplicate\" of an earlier candidate covering same gold issue, "
        "or \"false\", or \"unverifiable\". Reply JSON only: "
        "{\"gold\": [{\"title\": \"...\", \"observation_ids\": [\"...\"]}], "
        "\"mapping\": [{\"candidate_index\": 0, \"gold_index\": 0, "
        "\"verdict\": \"verified|duplicate|false|unverifiable\"}]}\n\n"
        "Observations:\n" + json.dumps(observations, indent=1) +
        "\n\nCandidates:\n" + json.dumps(public, indent=1))
    raw = ask(prompt, max_tokens=3000) if ask else "{}"
    data = parse_json(raw, {}) or {}
    gold = data.get("gold") or []
    mapping = data.get("mapping") or []
    per_arm = {}
    covered = {arm: set() for arm in arms}
    counts = {arm: {"verified": 0, "duplicate": 0, "false": 0,
                    "unverifiable": 0} for arm in arms}
    for m in mapping:
        try:
            cand = shuffled[int(m["candidate_index"])]
        except Exception:
            continue
        arm = cand["candidate_key"].split(":")[0]
        verdict = m.get("verdict") or "unverifiable"
        if verdict not in counts[arm]:
            verdict = "unverifiable"
        counts[arm][verdict] += 1
        if verdict in ("verified", "duplicate") and \
                isinstance(m.get("gold_index"), int):
            covered[arm].add(m["gold_index"])
    for arm in arms:
        per_arm[arm] = {**counts[arm],
            "distinct_gold_covered": len(covered[arm]),
            "misses": max(0, len(gold) - len(covered[arm])),
            "candidates": len(arms[arm])}
    return {"gold": gold, "per_arm": per_arm,
            "candidate_order": [c["candidate_key"] for c in shuffled]}

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo"); ap.add_argument("--observations")
    ap.add_argument("--out", required=True)
    ap.add_argument("--judge", default="local", choices=["stub", "local"])
    ap.add_argument("--model", default="BAAI/bge-m3")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--only-agentic", action="store_true")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    embedder = kgmod.get_embedder(args.model)
    judge = kgmod.get_judge(args.judge)
    discovery_meta = {}
    asks = {}
    def make_ask(role):
        asks[role] = UsageAsk(role)
        return asks[role]
    if args.judge == "local":
        judge.start()
    try:
        if args.observations:
            with open(args.observations) as fh:
                observations = json.load(fh)
            if isinstance(observations, dict):
                observations = observations.get("observations") or []
        else:
            observations, discovery_meta = discover(
                args.repo, make_ask("observer") if args.judge == "local" else None,
                seed=args.seed)
        with open(os.path.join(args.out, "frozen-observations.json"), "w") as fh:
            json.dump(observations, fh, indent=1)
        arms, arm_meta = {}, {}
        if args.only_agentic:
            agent_ask = make_ask("agentic")
            arms["agentic"], arm_meta["agentic"] = arm_agentic(
                observations, embedder, agent_ask)
            print(json.dumps({"arms": arms, "arm_meta": arm_meta,
                "usage": {r: a.totals() for r, a in asks.items()}},
                indent=1))
            return 0
        raw_ask = make_ask("raw") if args.judge == "local" else None
        arms["raw"] = arm_raw(observations, raw_ask)
        pipe_ask = make_ask("pipeline-proposal") if args.judge == "local" else None
        arms["pipeline"], arm_meta["pipeline"] = arm_pipeline(
            observations, embedder, judge, pipe_ask)
        # Pipeline Consolidator.run() closes the judge it was given;
        # restart the local server for the agentic + review arms.
        if args.judge == "local":
            judge.start()
        agent_ask = make_ask("agentic") if args.judge == "local" else None
        if agent_ask:
            arms["agentic"], arm_meta["agentic"] = arm_agentic(
                observations, embedder, agent_ask)
        else:
            arms["agentic"] = []
            arm_meta["agentic"] = {"note": "stub mode: no agentic model"}
        review_ask = make_ask("blind-reviewer") if args.judge == "local" else None
        review = blind_review(observations, arms, review_ask, seed=args.seed)
    finally:
        if args.judge == "local":
            judge.close()
    usage = {role: ask.totals() for role, ask in asks.items()}
    # Tokens per verified issue, consolidation arms only.
    role_for = {"raw": "raw", "pipeline": "pipeline-proposal",
                "agentic": "agentic"}
    for arm, stats in review["per_arm"].items():
        u = usage.get(role_for.get(arm, ""), {})
        total = (u.get("prompt_tokens") or 0) + (u.get("completion_tokens") or 0)
        stats["consolidation_tokens"] = total or None
        stats["tokens_per_verified_issue"] = (
            round(total / stats["distinct_gold_covered"], 1)
            if total and stats["distinct_gold_covered"] else None)
    report = {"judge": args.judge, "model": args.model,
              "observations": len(observations),
              "discovery": discovery_meta, "arms": arms,
              "arm_meta": arm_meta, "blind_review": review,
              "usage": usage}
    with open(os.path.join(args.out, "taskd-report.json"), "w") as fh:
        json.dump(report, fh, indent=1, default=str)
    print(json.dumps({"observations": len(observations),
        "candidates": {k: len(v) for k, v in arms.items()},
        "gold": len(review["gold"]), "per_arm": review["per_arm"],
        "usage": usage}, indent=1))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
