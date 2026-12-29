#!/usr/bin/env python3
"""End-to-end demo + judge scoring.

Golden path: flags sync in (structured, deterministic).
Fuzzy path: observations accumulate; mining sweep dedupes/links/judges
and generates additional maintenance work items.

Stages:
  A  seed phase A (sync flags x2 for idempotence, entities, observations)
     -> snapshot "before"
  S1 sweep at 2026-12-24 (judge: a local model by default)
  B  billing migrates, migration work completes; fast-forward 2027-01-15
  S2 sweep (preconditions flip blocked->ready)
     claim + complete the field-removal work with a resolution observation
  S3 sweep (idempotence: expect zero new decisions)
     -> snapshot "after", graph.html, results.json, scorecard vs ground truth
"""
import argparse
import json
import os
import statistics
import time

from kg import KG, StubJudge, Sweep, get_embedder, get_judge, sync_flags
from seed import TODAY_A, TODAY_B, seed_phase_a, seed_phase_b
from ui import render_graph_html

HERE = os.path.dirname(os.path.abspath(__file__))


def pair_key(a, b):
    return tuple(sorted((a, b)))


def score(kg, gt, sweep_summaries):
    # G4: ground truth labels bundled parents; judging now happens
    # between atomic children. Map judged pairs back to family roots
    # (a root pair can carry several child verdicts: one sub-claim
    # duplicates, another contradicts).
    parent_of = {r[0]: r[1] for r in kg.db.execute(
        "SELECT id,parent_id FROM observations "
        "WHERE parent_id IS NOT NULL")}

    def root(oid):
        return parent_of.get(oid, oid)

    judged = {}
    for r in kg.db.execute(
            "SELECT kind,a_id,b_id,verdict,latency_s FROM judge_cache"):
        if r["kind"] == "observation":
            key = (r["kind"],) + pair_key(root(r["a_id"]),
                                          root(r["b_id"]))
            if key[1] == key[2]:
                continue  # sibling claims within one bundle
            judged.setdefault(key, set()).add(r["verdict"])
        else:
            judged[(r["kind"],) + pair_key(r["a_id"], r["b_id"])] = \
                {r["verdict"]}
    lat = [r[0] for r in kg.db.execute(
        "SELECT latency_s FROM judge_cache WHERE latency_s>0")]

    def pr(cls, gt_pairs):
        gt_set = {pair_key(a, b) for a, b in gt_pairs}
        pred = {k[1:] for k, v in judged.items()
                if k[0] == "observation" and cls in v}
        tp = len(gt_set & pred)
        return {
            "tp": tp, "fp": len(pred - gt_set), "fn": len(gt_set - pred),
            "precision": round(tp / len(pred), 3) if pred else None,
            "recall": round(tp / len(gt_set), 3) if gt_set else None,
            "missed": sorted(gt_set - pred), "false_alarms": sorted(pred - gt_set),
        }

    # Candidate-generation recall: were true duplicate pairs in each other's
    # embedding shortlists (sweep 1)?
    shortlists = {}
    for src, dsts in sweep_summaries[0]["shortlists"].items():
        shortlists.setdefault(root(src), set()).update(
            root(d) for d in dsts)
    cand_hits = 0
    for a, b in gt["duplicate_pairs"]:
        if b in shortlists.get(a, []) or a in shortlists.get(b, []):
            cand_hits += 1
    ent_pred = {k[1:] for k, v in judged.items()
                if k[0] == "entity" and v & {"duplicate", "same_as"}}
    ent_gt = {pair_key(a, b) for a, b in gt["entity_duplicate_pairs"]}

    # Confusion over ground-truth-labeled observation pairs.
    confusion = {}
    for cls, pairs in (("duplicate", gt["duplicate_pairs"]),
                       ("contradicts", gt["contradicts_pairs"])):
        for a, b in pairs:
            vs = judged.get(("observation",) + pair_key(a, b))
            v = cls if vs and cls in vs else (
                sorted(vs)[0] if vs else "not-judged")
            confusion[f"{cls}->{v}"] = confusion.get(f"{cls}->{v}", 0) + 1

    return {
        "duplicate": pr("duplicate", gt["duplicate_pairs"]),
        "contradicts": pr("contradicts", gt["contradicts_pairs"]),
        "entity_duplicate": {"tp": len(ent_gt & ent_pred),
                           "fp": len(ent_pred - ent_gt),
                           "fn": len(ent_gt - ent_pred),
                           "missed": sorted(ent_gt - ent_pred),
                           "false_alarms": sorted(ent_pred - ent_gt)},
        "candidate_recall_duplicates": f"{cand_hits}/{len(gt['duplicate_pairs'])}",
        "confusion_on_labeled_pairs": confusion,
        "judge_pairs_total": len(judged),
        "judge_latency_s_median": round(statistics.median(lat), 2) if lat else None,
        "judge_latency_s_mean": round(statistics.mean(lat), 2) if lat else None,
    }


def work_status(kg, wid):
    r = kg.db.execute("SELECT status FROM work_items WHERE id=?", (wid,)).fetchone()
    return r[0] if r else None


def feature_checks(embedder):
    """Deterministic checks for the two adopted features, in an isolated
    DB so they pass identically under any demo judge: temporal validity
    (contradiction -> blocked work -> resolution -> as_of views) and
    hybrid search (identifier case). Stub judge for determinism; the
    demo's real embedder for search rankings."""
    import tempfile
    checks = []
    def check(name, ok, detail=""):
        checks.append({"check": name, "pass": bool(ok), "detail": str(detail)})
        assert ok, f"feature check failed: {name} {detail}"

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd); os.remove(path)
    kg = KG(path, embedder)
    # --- temporal validity: checkout_v2 remove-vs-keep ---
    kg.add_entity("knob:JK-9001", "knob", "checkout_v2",
                  "Checkout v2 rollout flag.", source="agent")
    kg.observe("obs:co-remove",
               "checkout_v2 rollout is complete and stable; remove the "
               "checkout_v2 flag and its old code path now.",
               "flag-bot", about=["knob:JK-9001"], created_at="2026-12-12")
    kg.observe("obs:co-keep",
               "checkout_v2 rollout is complete and stable; keep the "
               "checkout_v2 flag indefinitely as an emergency fallback, "
               "do not remove it.",
               "payments-bot", about=["knob:JK-9001"], created_at="2026-12-18")
    kg.propose_work("work:remove-JK-9001", "flag-removal",
                    "Remove knob checkout_v2 (JK-9001)", entity_id="knob:JK-9001",
                    created_by="seed", status="ready",
                    justified_by=("obs:co-remove",))
    Sweep(kg, StubJudge(), today="2026-12-19", run_id="feature-sweep").run()
    live = kg.db.execute("SELECT valid_from,valid_until FROM edges WHERE "
                         "type='contradicts'").fetchall()
    # G4: both seed claims are bundles; the shared factual sub-claim
    # duplicate-merges and remove-vs-keep edges at claim level.
    check("contradiction flagged with valid_from", len(live) >= 1 and
          all(r["valid_from"] == "2026-12-19" and r["valid_until"] is None
              for r in live),
          [dict(r) for r in live])
    check("work blocked on contradiction",
          work_status(kg, "work:remove-JK-9001") == "blocked",
          work_status(kg, "work:remove-JK-9001"))
    asof15 = [o["id"] for o in kg.observations_about("knob:JK-9001", as_of="2026-12-15")]
    asof20 = [o["id"] for o in kg.observations_about("knob:JK-9001", as_of="2026-12-20")]
    check("as_of 2026-12-15 sees only remove claim", asof15 == ["obs:co-remove"], asof15)
    check("as_of 2026-12-20 sees both claim families",
          set(kg.observation_family("obs:co-remove")[1:]) <= set(asof20)
          and any(i.startswith("obs:co-keep#") for i in asof20), asof20)
    res = kg.resolve_contradiction("obs:co-keep", "obs:co-remove",
                                   resolved_by="human:maintainer", at="2026-12-21")
    loser = kg.db.execute("SELECT status,valid_until FROM observations "
                          "WHERE id='obs:co-remove'").fetchone()
    check("loser family: normative claim invalidated, factual sibling "
          "survives, nothing deleted",
          loser["status"] == "split" and res["invalidated"]
          and all(i.startswith("obs:co-remove#")
                  for i in res["invalidated"])
          and any(kg.db.execute(
              "SELECT status FROM observations WHERE id=?", (i,)
              ).fetchone()[0] == "active"
              for i in kg.observation_family("obs:co-remove")[1:]
              if i not in res["invalidated"]),
          {"parent": dict(loser), "invalidated": res["invalidated"]})
    check("work justified by loser abandoned with reason",
          work_status(kg, "work:remove-JK-9001") == "abandoned" and
          res["work_abandoned"] == ["work:remove-JK-9001"], res)
    asof22 = [o["id"] for o in kg.observations_about("knob:JK-9001", as_of="2026-12-22")]
    check("as_of after resolution sees winner, not losing claim",
          any(i.startswith("obs:co-keep#") for i in asof22)
          and not (set(res["invalidated"]) & set(asof22)), asof22)
    check("as_of during dispute still reconstructable",
          [o["id"] for o in kg.observations_about("knob:JK-9001", as_of="2026-12-20")]
          == asof20)

    # --- hybrid search: identifier case ---
    kg.add_entity("field:orders.legacy_status_code", "field",
                  "orders.legacy_status_code", "Deprecated status column.",
                  source="agent")
    kg.add_entity("field:orders.legacy_region_code", "field",
                  "orders.legacy_region_code", "Deprecated region column.",
                  source="agent")
    kg.observe("obs:exact",
               "legacy_status_code is deprecated; reporting still reads it "
               "for the nightly export.",
               "data-bot", about=["field:orders.legacy_status_code"],
               created_at="2026-12-10")
    kg.observe("obs:paraphrase",
               "The old status column on orders should be dropped once the "
               "nightly reporting job moves to the new enum.",
               "cleanup-bot", about=["field:orders.legacy_status_code"],
               created_at="2026-12-11")
    kg.observe("obs:lookalike",
               "legacy_region_code is deprecated; reporting still reads it "
               "for the nightly export.",
               "data-bot", about=["field:orders.legacy_region_code"],
               created_at="2026-12-10")
    kg.observe("obs:unrelated",
               "The cafeteria now serves oat milk lattes.",
               "web-bot", created_at="2026-12-10")
    results = kg.search("legacy_status_code", k=5, kinds=("observation",))
    ids = [r["id"] for r in results]
    by_id = {r["id"]: r for r in results}
    check("hybrid: exact identifier ranks first", ids[0] == "obs:exact", ids)
    check("hybrid: exact is BM25 rank 1", by_id["obs:exact"]["bm25_rank"] == 1,
          by_id["obs:exact"])
    check("hybrid: lookalike has no BM25 match (identifier-exact)",
          by_id.get("obs:lookalike", {}).get("bm25_rank") is None, by_id.get("obs:lookalike"))
    check("hybrid: paraphrase without identifier surfaces",
          "obs:paraphrase" in ids, ids)
    check("hybrid: lookalike demoted below exact",
          ids.index("obs:lookalike") > ids.index("obs:exact"), ids)
    kg.db.close(); os.remove(path)
    return {"checks": checks, "hybrid_search_legacy_status_code": results,
            "resolution": res}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge", default="local", choices=["local", "stub"])
    ap.add_argument("--model", default="BAAI/bge-m3")
    ap.add_argument("--db", default=os.path.join(HERE, "kg.db"))
    ap.add_argument("--floor", type=float, default=None)
    ap.add_argument("--top-k", type=int, default=6)
    a = ap.parse_args()

    if os.path.exists(a.db):
        os.remove(a.db)
    kg = KG(a.db, get_embedder(a.model))
    judge = get_judge(a.judge)
    report = {"judge": judge.name, "embedding_model": kg.embedder.name}

    # --- Stage A: golden path sync + fuzzy observations -------------------
    t0 = time.time()
    report["seed_a"] = seed_phase_a(kg)
    before = kg.snapshot()
    json.dump(before, open(os.path.join(HERE, "snapshot-before.json"), "w"), indent=2)
    report["stats_before"] = kg.stats()
    report["field_work_before_sweep"] = work_status(
        kg, "work:remove-UserProfile.legacy_user_id")

    # --- Sweep 1: mine the observation ore --------------------------------
    s1 = Sweep(kg, judge, top_k=a.top_k, floor=a.floor, today=TODAY_A,
               run_id="sweep-1").run()
    report["sweep1"] = {k: v for k, v in s1.items() if k != "shortlists"}
    report["after_sweep1"] = {
        "field_work": work_status(kg, "work:remove-UserProfile.legacy_user_id"),
        "permanent_knob_work": work_status(kg, "work:remove-JK-1002"),
        "wait30_knob_work": work_status(kg, "work:remove-JK-1003"),
        "migration_blocked_knob_work": work_status(kg, "work:remove-JK-1005"),
    }

    report["hybrid_search_legacy_user_id"] = kg.search("legacy_user_id", k=5)
    # Resolve the keep-for-audit contradiction (winner: removal claim) so
    # contradiction-blocked work can proceed once its other precondition
    # clears. No-op if the judge did not flag the pair.
    try:
        report["contradiction_resolution"] = kg.resolve_contradiction(
            "obs:field-1", "obs:field-3", resolved_by="human:maintainer",
            at="2027-01-12")
    except ValueError as e:
        report["contradiction_resolution"] = {"skipped": str(e)}

    # --- Stage B: condition clears, time passes ---------------------------
    seed_phase_b(kg)
    s2 = Sweep(kg, judge, top_k=a.top_k, floor=a.floor, today=TODAY_B,
               run_id="sweep-2").run()
    report["sweep2"] = {k: v for k, v in s2.items() if k != "shortlists"}
    report["after_sweep2"] = {
        "field_work": work_status(kg, "work:remove-UserProfile.legacy_user_id"),
        "wait30_knob_work": work_status(kg, "work:remove-JK-1003"),
        "migration_blocked_knob_work": work_status(kg, "work:remove-JK-1005"),
    }

    # --- Claim + complete the derived field-removal work ------------------
    wid = "work:remove-UserProfile.legacy_user_id"
    if work_status(kg, wid) == "ready":
        kg.set_work_status(wid, "claimed", claimer="cleanup-bot")
        kg.observe("obs:field-6",
                   "Removed UserProfile.legacy_user_id from the schema and dropped "
                   "the column; deployed without errors.",
                   "cleanup-bot", about=["field:UserProfile.legacy_user_id"],
                   created_at=TODAY_B, provenance={"seed": "phase-b-resolution"})
        kg.set_work_status(wid, "done", resolution_obs_id="obs:field-6")
        kg.add_edge("observation", "obs:field-6", "work_item", wid,
                    "affects", "cleanup-bot", 1.0,
                    {"effect": "completed", "reason": "field removed"})
    report["field_work_final"] = work_status(kg, wid)

    # --- Sweep 3: idempotence ---------------------------------------------
    s3 = Sweep(kg, judge, top_k=a.top_k, floor=a.floor, today=TODAY_B,
               run_id="sweep-3").run()
    report["sweep3_decisions"] = s3["decisions"]
    report["sweep3_judge_calls"] = s3["judge_calls"]

    after = kg.snapshot()
    json.dump(after, open(os.path.join(HERE, "snapshot-after.json"), "w"), indent=2)
    open(os.path.join(HERE, "graph.html"), "w").write(render_graph_html(before, after))
    report["stats_after"] = kg.stats()

    report["feature_checks"] = feature_checks(kg.embedder)
    gt = json.load(open(os.path.join(HERE, "ground_truth.json")))
    report["scorecard"] = score(kg, gt, [s1, s2, s3])
    report["total_seconds"] = round(time.time() - t0, 2)
    json.dump(report, open(os.path.join(HERE, "results.json"), "w"),
              indent=2, default=str)
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
