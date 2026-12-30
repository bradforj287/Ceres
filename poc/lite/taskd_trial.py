#!/usr/bin/env python3
"""Frozen-trial fair comparison for Ceres Lite consolidation.

Original Task D: 8 overlapping independent observers produced 31
frozen observations.  This rerun reuses identical IDs/order/metadata
when --observations points at the frozen file, freezes reference
labels before candidate outputs are shown to the reviewer, and
compares equivalent stages separately:

  raw          one prompt, all observations, no dispatch policy
  pipeline     fixed-sequence baseline, full model-token accounting
  single8      agentic recovery, batching disabled, cap 8/pass
  batch8       batch-capable agent, cap 8/pass
  batch31      batch-capable agent, all 31 in one bounded pass
  batch8-r2    repeat for variance (optional)

Recognition/grouping is scored over every distinct candidate
(including deferred/pending clusters).  Prioritization is scored
separately (dispatched/deferred/pending/suppressed/failed).
A reservation is never counted as a confirmed workflow.
Dummy completions never establish usefulness.

Private inputs stay private: committed evidence carries hashes,
observation IDs, decisions, receipts and token counts, not private
observation text.
"""
from __future__ import annotations
import argparse, hashlib, json, os, random, sys, time, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__)); POC = os.path.dirname(HERE)
sys.path.insert(0, POC); sys.path.insert(0, os.path.join(POC, "scripts"))
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
from lite.agentic import AgenticConsolidator  # noqa: E402
from lite.dummy_workflow import DummyWorkflowSystem  # noqa: E402
from lite.realistic_trial import TASKS, explore  # noqa: E402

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
    """Local-model ask capturing usage/elapsed per call."""
    def __init__(self, role="model", max_tokens=1400):
        self.role = role; self.calls = []; self.max_tokens = max_tokens
    def __call__(self, prompt, max_tokens=None):
        max_tokens = max_tokens or self.max_tokens
        body = json.dumps({"model": "local-model",
            "messages": [{"role": "user", "content": prompt}],
            "reasoning_effort": "low", "temperature": 0,
            "max_tokens": max_tokens}).encode()
        req = urllib.request.Request(
            "http://127.0.0.1:8000/v1/chat/completions", data=body,
            headers={"Content-Type": "application/json"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                data = json.load(r)
        except Exception as e:
            self.calls.append({"role": self.role, "error": str(e),
                "prompt_tokens": None, "completion_tokens": None,
                "max_tokens": max_tokens,
                "elapsed_s": round(time.time() - t0, 3)})
            raise kgmod.ModelUnavailable(f"model endpoint: {e}",
                                         retryable=True) from e
        usage = data.get("usage") or {}
        self.calls.append({"role": self.role,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "max_tokens": max_tokens,
            "elapsed_s": round(time.time() - t0, 3),
            "approx_prompt_tokens": max(1, len(prompt) // 4)})
        return data["choices"][0]["message"].get("content") or ""
    def totals(self):
        return {"calls": len(self.calls),
            "prompt_tokens": sum(c["prompt_tokens"] or 0 for c in self.calls),
            "completion_tokens": sum(c["completion_tokens"] or 0 for c in self.calls),
            "total_tokens": sum((c["prompt_tokens"] or 0) +
                                (c["completion_tokens"] or 0)
                                for c in self.calls),
            "elapsed_s": round(sum(c.get("elapsed_s") or 0
                                   for c in self.calls), 3),
            "retries": sum(1 for c in self.calls if c.get("error")),
            "max_tokens_per_call": self.max_tokens}

def parse_json(raw, default=None):
    try:
        return json.loads(str(raw)[str(raw).index("{"):str(raw).rindex("}") + 1])
    except Exception:
        return default

def discover(repo, ask, seed=7):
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

def _root_observation(kg, oid, frozen_ids):
    seen = set()
    while oid not in frozen_ids and oid not in seen:
        seen.add(oid)
        row = kg.db.execute(
            "SELECT parent_id FROM observations WHERE id=?",
            (oid,)).fetchone()
        if not row or not row[0]:
            break
        oid = row[0]
    return oid

def export_clusters(kg, frozen_ids, arm):
    """Every distinct candidate cluster, incl. deferred/pending."""
    candidates = []
    for c in kg.list_clusters(limit=500):
        members = []
        for o in kg.list_observations(cluster_id=c["id"], limit=500):
            root = _root_observation(kg, o["id"], frozen_ids)
            if root in frozen_ids and root not in members:
                members.append(root)
        if not members:
            continue
        if c["workflow_id"] and c["workflow_state"] in ("open", "not_yet"):
            decision = "dispatched"
        elif c["dispatch_reserved_key"]:
            decision = "reserved_pending"
        elif c["dispatch_decision"] == "defer":
            decision = "deferred"
        elif c["status"] in ("dropped", "completed", "expired"):
            decision = "suppressed"
        elif c["decision_state"] == "awaiting":
            decision = "pending"
        else:
            decision = c["dispatch_decision"] or "pending"
        candidates.append({
            "candidate_id": f"{arm}:{c['id']}",
            "cluster_id": c["id"], "title": c["representative_text"],
            "observation_ids": members, "decision": decision,
            "rationale": c["dispatch_decision_reason"] or "",
            "workflow_id": c["workflow_id"],
            "workflow_state": c["workflow_state"],
            "decision_state": c["decision_state"],
            "status": c["status"],
            "reinforcement": c["reinforcement"],
            "distinct_authors": c["distinct_authors"]})
    return candidates

def arm_raw(observations, ask):
    # Original prompt preserved verbatim for comparability.
    prompt = ("You are reviewing maintenance observations from independent "
        "agents. Cluster duplicates/paraphrases and list distinct "
        "actionable candidate issues. Preserve opposing claims separately. "
        "Reply JSON only: {\"candidates\": [{\"title\": \"...\", "
        "\"observation_ids\": [\"...\"], \"rationale\": \"...\"}]}\n\n" +
        json.dumps(observations, indent=1))
    raw = ask(prompt, max_tokens=2000) if ask else "{}"
    data = parse_json(raw, {}) or {}
    return [{"candidate_id": f"raw:{i}", "title": c.get("title", ""),
             "observation_ids": c.get("observation_ids") or [],
             "decision": "candidate_no_dispatch_policy",
             "rationale": c.get("rationale", "")}
            for i, c in enumerate(data.get("candidates") or [])]

def arm_pipeline(observations, embedder, judge, ask, frozen_ids):
    kg = fresh_kg(embedder, observations)
    if hasattr(judge, "usage"):
        judge.usage = []
    if hasattr(judge, "calls"):
        judge.calls = 0
    summary = lite.Consolidator(kg, judge, today="2026-12-29",
                                ask=ask).run()
    candidates = export_clusters(kg, frozen_ids, "pipeline")
    # Pipeline prioritization = candidate work rows; no dispatch.
    work_by_cluster = {}
    for w in kg.db.execute("SELECT * FROM work_items ORDER BY created_at,id"):
        if w["cluster_id"]:
            work_by_cluster.setdefault(w["cluster_id"], []).append(dict(w))
    for cand in candidates:
        works = work_by_cluster.get(cand["cluster_id"], [])
        ready = [w for w in works if w["status"] in
                 ("ready", "blocked", "proposed")]
        if ready:
            cand["decision"] = "candidate_" + ready[0]["status"]
            cand["rationale"] = ready[0]["description"] or cand["rationale"]
        elif cand["decision"] == "pending":
            cand["decision"] = "recognized_no_candidate"
    judge_usage = getattr(judge, "usage", []) or []
    usage = {
        "calls": summary["model_calls"],
        "judge_splitter_calls": len(judge_usage),
        "proposal_calls": len(ask.calls) if ask else 0,
        "prompt_tokens": sum(u.get("prompt_tokens") or 0 for u in judge_usage) +
            (ask.totals()["prompt_tokens"] if ask else 0),
        "completion_tokens": sum(u.get("completion_tokens") or 0 for u in judge_usage) +
            (ask.totals()["completion_tokens"] if ask else 0),
        "elapsed_s": round(sum(u.get("elapsed_s") or 0 for u in judge_usage) +
            (ask.totals()["elapsed_s"] if ask else 0), 3),
        "retries": sum(1 for u in judge_usage if u.get("error")),
        "token_accounting_complete": bool(judge_usage) or not ask,
    }
    usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    return candidates, {"model_calls": summary["model_calls"],
                        "usage": usage,
                        "clusters": len(candidates)}

def arm_agentic(observations, embedder, ask, frozen_ids, *,
                batching=True, cap=8, arm="batch8"):
    kg = fresh_kg(embedder, observations)
    workflow = DummyWorkflowSystem()
    result = {"model_calls": 0, "tool_calls": [], "passes": [],
              "receipts": [], "approx_tokens": 0}
    previous_outstanding = None
    no_progress = 0
    for pass_index in range(8):
        r = AgenticConsolidator(
            kg, ask, workflow_system=workflow, max_unclustered=cap,
            max_pending=cap, max_tool_calls=30, max_model_calls=30,
            token_budget=400000, batching=batching).run()
        result["model_calls"] += r["model_calls"]
        result["tool_calls"] += [c["tool"] for c in r["tool_calls"]]
        result["receipts"] += r.get("receipts") or []
        result["approx_tokens"] += r["approx_tokens"]
        result["passes"].append({
            "pass": pass_index, "paused": r.get("paused"),
            "model_calls": r["model_calls"],
            "pending_counts": r.get("pending_counts"),
            "scoped_outstanding": r.get("scoped_outstanding"),
            "finish_rejections": r.get("finish_rejections"),
            "recovered_reserved": r.get("recovered_reserved")})
        outstanding = r.get("outstanding") or {}
        if not any(outstanding.values()):
            break
        if r["model_calls"] == 0:
            break
        if outstanding == previous_outstanding:
            no_progress += 1
            if no_progress >= 2:
                result["passes"][-1]["stopped"] = "no_progress_2_passes"
                break
        else:
            no_progress = 0
        previous_outstanding = outstanding
    candidates = export_clusters(kg, frozen_ids, arm)
    return candidates, {
        "model_calls": result["model_calls"],
        "tool_calls": result["tool_calls"],
        "tool_call_counts": {t: result["tool_calls"].count(t)
                             for t in sorted(set(result["tool_calls"]))},
        "passes": result["passes"], "receipts": result["receipts"],
        "approx_tokens": result["approx_tokens"],
        "clusters": len(candidates),
        "outstanding_final": {
            "unclustered": kg.db.execute(
                "SELECT COUNT(*) FROM observations WHERE "
                "status='active' AND cluster_id IS NULL").fetchone()[0],
            "awaiting_judgment": kg.db.execute(
                "SELECT COUNT(*) FROM clusters WHERE "
                "decision_state='awaiting' AND status='open'").fetchone()[0],
            "reserved_dispatch": kg.db.execute(
                "SELECT COUNT(*) FROM clusters WHERE "
                "dispatch_reserved_key IS NOT NULL").fetchone()[0]},
        "workflow_created_count": workflow.created_count}

def freeze_gold(observations, ask, gold_file=None):
    """Reference labels frozen before candidate outputs are reviewed."""
    if gold_file:
        with open(gold_file) as fh:
            data = json.load(fh)
        gold = data.get("gold") or data.get("blind_review", {}).get("gold") or []
        return gold, "frozen prior model-generated reference (model agreement)"
    prompt = (
        "Build the gold list of distinct actionable maintenance issues "
        "from these observations (grounded, specific, plausible benefit; "
        "purely stylistic excluded). Preserve opposing claims separately. "
        "Reply JSON only: {\"gold\": [{\"title\": \"...\", "
        "\"observation_ids\": [\"...\"]}]}\n\n" +
        json.dumps(observations, indent=1))
    raw = ask(prompt, max_tokens=3000) if ask else "{}"
    return (parse_json(raw, {}) or {}).get("gold") or [], \
        "new model-generated reference (model agreement)"

def score_arms(observations, arms, gold, ask, seed=7):
    rng = random.Random(seed)
    by_candidate = {}
    candidate_order = []
    for arm_name, candidates in arms.items():
        shuffled = [{"arm": arm_name, **c} for c in candidates]
        rng.shuffle(shuffled)
        candidate_order += [c["candidate_id"] for c in shuffled]
        public = [{k: c.get(k) for k in
                   ("title", "observation_ids", "rationale", "decision")}
                  for c in shuffled]
        prompt = (
            "Blind mapping against FROZEN reference issues. For each candidate "
            "in order, list every reference index it genuinely covers "
            "(gold_indices), verdict verified|duplicate|false|unverifiable, "
            "and competing_collapsed true if it merges opposing claims. "
            "Duplicate means another candidate in the same anonymous set "
            "already covers the same reference; still list gold_indices. "
            "Reply JSON only: {\"mapping\": [{\"candidate_index\": 0, "
            "\"gold_indices\": [0], \"verdict\": \"verified\", "
            "\"competing_collapsed\": false}]}\n\nReference:\n" +
            json.dumps(gold, indent=1) + "\n\nCandidates:\n" +
            json.dumps(public, indent=1))
        raw = ask(prompt, max_tokens=4000) if ask else "{}"
        mapping_raw = (parse_json(raw, {}) or {}).get("mapping") or []
        for m in mapping_raw:
            try:
                cand = shuffled[int(m["candidate_index"])]
            except Exception:
                continue
            indices = [i for i in (m.get("gold_indices") or [])
                       if isinstance(i, int) and 0 <= i < len(gold)]
            if isinstance(m.get("gold_index"), int):
                indices.append(m["gold_index"])
            by_candidate[cand["candidate_id"]] = {
                "gold_indices": sorted(set(indices)),
                "verdict": m.get("verdict") or "unverifiable",
                "competing_collapsed": bool(m.get("competing_collapsed"))}
    # Deterministic observation-ID overlap cross-check.
    gold_by_obs = {}
    for gi, g in enumerate(gold):
        for oid in g.get("observation_ids") or []:
            gold_by_obs.setdefault(oid, []).append(gi)
    per_arm = {}
    per_issue = []
    for arm, candidates in arms.items():
        covered, dispatched_covered = set(), set()
        decision_counts, verdict_counts = {}, {}
        gold_candidate_count = {}
        false_merges = competing = 0
        for cand in candidates:
            decision_counts[cand["decision"]] = \
                decision_counts.get(cand["decision"], 0) + 1
            mapped = by_candidate.get(cand["candidate_id"], {
                "gold_indices": [], "verdict": "unverifiable",
                "competing_collapsed": False})
            cand["gold_indices"] = mapped["gold_indices"]
            cand["verdict"] = mapped["verdict"]
            cand["competing_collapsed"] = mapped["competing_collapsed"]
            overlap = sorted({gi for oid in cand["observation_ids"]
                              for gi in gold_by_obs.get(oid, [])})
            cand["overlap_gold_indices"] = overlap
            verdict_counts[mapped["verdict"]] = \
                verdict_counts.get(mapped["verdict"], 0) + 1
            if len(mapped["gold_indices"]) > 1 or len(overlap) > 1:
                false_merges += 1
            competing += int(mapped["competing_collapsed"])
            if mapped["verdict"] in ("verified", "duplicate"):
                for gi in mapped["gold_indices"]:
                    covered.add(gi)
                    gold_candidate_count[gi] = \
                        gold_candidate_count.get(gi, 0) + 1
                    if cand["decision"] == "dispatched":
                        dispatched_covered.add(gi)
        duplicates = sum(max(0, n - 1)
                         for n in gold_candidate_count.values())
        per_arm[arm] = {
            "candidates_recognized": len(candidates),
            "distinct_gold_recognized": len(covered),
            "misses": len(gold) - len(covered),
            "missed_gold_indices": sorted(set(range(len(gold))) - covered),
            "duplicate_candidates": duplicates,
            "false_splits": duplicates,
            "false_merges": false_merges,
            "competing_collapsed": competing,
            "verdicts": verdict_counts,
            "decisions": decision_counts,
            "distinct_gold_dispatched": len(dispatched_covered),
            "dispatched_gold_indices": sorted(dispatched_covered)}
    for gi, g in enumerate(gold):
        row = {"gold_index": gi,
               "observation_ids": g.get("observation_ids") or [],
               "methods": {}}
        for arm, candidates in arms.items():
            matched = [c for c in candidates
                       if gi in (c.get("gold_indices") or [])]
            row["methods"][arm] = {
                "recognized": bool(matched),
                "candidate_ids": [c["candidate_id"] for c in matched],
                "decisions": [c["decision"] for c in matched],
                "verdicts": [c.get("verdict") for c in matched],
                "rationale_present": [bool(c.get("rationale"))
                                      for c in matched]}
        per_issue.append(row)
    return {"per_arm": per_arm, "per_issue": per_issue,
            "candidate_order": candidate_order,
            "mapping": by_candidate}

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo"); ap.add_argument("--observations")
    ap.add_argument("--gold-file")
    ap.add_argument("--out", required=True)
    ap.add_argument("--judge", default="local", choices=["stub", "local"])
    ap.add_argument("--model", default="BAAI/bge-m3")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--repeat-batch", action="store_true")
    ap.add_argument("--only-agentic", action="store_true")
    ap.add_argument("--resume-partial")
    ap.add_argument("--arms", help="comma-separated agentic arms")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    embedder = kgmod.get_embedder(args.model)
    judge = kgmod.get_judge(args.judge)
    discovery_meta = {}
    asks = {}
    def make_ask(role, max_tokens=1400):
        asks[role] = UsageAsk(role, max_tokens=max_tokens)
        return asks[role]
    if args.judge == "local":
        judge.start()
    try:
        if args.observations:
            with open(args.observations, "rb") as fh:
                raw_bytes = fh.read()
            observations = json.loads(raw_bytes)
            if isinstance(observations, dict):
                observations = observations.get("observations") or []
            input_sha = hashlib.sha256(raw_bytes).hexdigest()
        else:
            observations, discovery_meta = discover(
                args.repo, make_ask("observer") if args.judge == "local" else None,
                seed=args.seed)
            input_sha = hashlib.sha256(json.dumps(
                observations, sort_keys=True).encode()).hexdigest()
        frozen_ids = {o["id"] for o in observations}
        manifest = {
            "input_sha256": input_sha,
            "observations": len(observations),
            "observation_ids": [o["id"] for o in observations],
            "model": "local-model" if args.judge == "local" else "stub",
            "embedding_model": args.model, "effort": "low",
            "temperature": 0,
            "initial_database_state": "fresh in-memory; clock 2026-12-29T12:00:00+00:00; no clusters/workflows",
            "output_limits": {"raw": 2000, "single8": 700,
                              "batch8": 5000, "batch31": 8000,
                              "pipeline_proposal": 900,
                              "reviewer": 4000},
            "discovery": discovery_meta}
        gold_ask = make_ask("gold-freeze", 3000) if args.judge == "local" and not args.gold_file else None
        gold, gold_provenance = freeze_gold(
            observations, gold_ask, args.gold_file)
        manifest["gold_provenance"] = gold_provenance
        manifest["gold_count"] = len(gold)
        manifest["gold_sha256"] = hashlib.sha256(json.dumps(
            gold, sort_keys=True).encode()).hexdigest()
        arms, arm_meta = {}, {}
        resumed_usage = {}
        if args.resume_partial:
            with open(args.resume_partial) as fh:
                partial = json.load(fh)
            arms = partial.get("arms") or {}
            arm_meta = partial.get("arm_meta") or {}
            resumed_usage = partial.get("usage") or {}
        def checkpoint(stage):
            partial = {"stage": stage, "manifest": manifest, "gold": gold,
                       "arms": arms, "arm_meta": arm_meta,
                       "usage": {**resumed_usage,
                                 **{r: a.totals()
                                    for r, a in asks.items()}}}
            with open(os.path.join(args.out, "taskd-partial.json"), "w") as fh:
                json.dump(partial, fh, indent=1, default=str)
            print("checkpoint", stage, flush=True)
        if not args.only_agentic and not args.resume_partial:
            arms["raw"] = arm_raw(
                observations,
                make_ask("raw", 2000) if args.judge == "local" else None)
            pipe_ask = make_ask("pipeline-proposal", 900) if args.judge == "local" else None
            arms["pipeline"], arm_meta["pipeline"] = arm_pipeline(
                observations, embedder, judge, pipe_ask, frozen_ids)
            checkpoint("raw-pipeline")
            if args.judge == "local":
                judge.start()  # pipeline closes judge it was given
        if args.judge == "local":
            selected = set(args.arms.split(",")) if args.arms else None
            for arm, batching, cap, max_tokens in [
                    ("single8", False, 8, 700),
                    ("batch8", True, 8, 5000),
                    ("batch31", True, 31, 8000)]:
                if selected and arm not in selected:
                    continue
                ask = make_ask(arm, max_tokens)
                arms[arm], arm_meta[arm] = arm_agentic(
                    observations, embedder, ask, frozen_ids,
                    batching=batching, cap=cap, arm=arm)
                print(arm, arm_meta[arm]["model_calls"],
                      ask.totals(), flush=True)
                checkpoint(arm)
            if args.repeat_batch and (not args.arms or "batch8-r2" in args.arms.split(",")):
                ask = make_ask("batch8-r2", 5000)
                arms["batch8-r2"], arm_meta["batch8-r2"] = arm_agentic(
                    observations, embedder, ask, frozen_ids,
                    batching=True, cap=8, arm="batch8-r2")
                checkpoint("batch8-r2")
        checkpoint("pre-review")
        review_ask = make_ask("blind-reviewer", 4000) if args.judge == "local" else None
        scoring = score_arms(observations, arms, gold, review_ask,
                             seed=args.seed)
    finally:
        if args.judge == "local":
            judge.close()
    usage = {**resumed_usage,
             **{role: ask.totals() for role, ask in asks.items()}}
    if "pipeline" in arm_meta:
        usage["pipeline"] = arm_meta["pipeline"]["usage"]
    for arm, stats in scoring["per_arm"].items():
        u = usage.get(arm) or usage.get(
            {"pipeline": "pipeline"}.get(arm, ""), {})
        total = u.get("total_tokens") or 0
        stats["consolidation_tokens"] = total or None
        stats["model_calls"] = u.get("calls")
        stats["elapsed_s"] = u.get("elapsed_s")
        stats["tokens_per_recognized_issue"] = round(
            total / stats["distinct_gold_recognized"], 1) if total and stats["distinct_gold_recognized"] else None
        stats["tokens_per_useful_dispatch"] = round(
            total / stats["distinct_gold_dispatched"], 1) if total and stats["distinct_gold_dispatched"] else None
    report = {"manifest": manifest, "gold": gold, "arms": arms,
              "arm_meta": arm_meta, "scoring": scoring, "usage": usage}
    with open(os.path.join(args.out, "taskd-report.json"), "w") as fh:
        json.dump(report, fh, indent=1, default=str)
    print(json.dumps({"observations": len(observations),
        "gold": len(gold), "per_arm": scoring["per_arm"],
        "usage": usage}, indent=1))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
