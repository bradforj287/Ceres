#!/usr/bin/env python3
"""Comprehensive test suite for the knowledge-graph PoC.

One command:  python3 poc/tests/test_suite.py
Uses hash embedder + stub judge/miner (deterministic, no local model, no
model downloads). The local model end-to-end integration test is
poc/scripts/run-all.py on the local machine. demo.py remains alongside.
"""
import json
import os
import sys
import tempfile
import unittest

POC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, POC)
import kg as kgmod  # noqa: E402
import miner  # noqa: E402

FLAGS = [
    {"id": "JK-1", "name": "old_flow", "owner": "a", "rollout_state": "complete",
     "rollout_completed": "2026-09-01", "created": "2026-01-01"},
    {"id": "JK-2", "name": "kill_switch", "owner": "a",
     "rollout_state": "permanent", "rollout_completed": None,
     "created": "2026-01-01"},
    {"id": "JK-3", "name": "recent", "owner": "a", "rollout_state": "complete",
     "rollout_completed": "2026-12-10", "created": "2026-01-01"},
    {"id": "JK-4", "name": "ramping", "owner": "a", "rollout_state": "ramping",
     "rollout_completed": None, "created": "2026-01-01"},
]
TODAY = "2026-12-24"


class KGTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.kg = kgmod.KG(os.path.join(self.tmp, "t.db"),
                           kgmod.get_embedder("hash"))

    def work(self, wid):
        r = self.kg.db.execute(
            "SELECT * FROM work_items WHERE id=?", (wid,)).fetchone()
        return dict(r) if r else None


class TestStructuredSync(KGTest):
    def test_sync_states_and_idempotence(self):
        r1 = kgmod.sync_flags(self.kg, FLAGS, TODAY)
        self.assertEqual((r1["entities_created"], r1["work_created"]), (4, 3))
        self.assertEqual(self.work("work:remove-JK-1")["status"], "ready")
        self.assertIsNone(self.work("work:remove-JK-2"))  # permanent: none
        self.assertEqual(self.work("work:remove-JK-3")["status"], "blocked")
        pre = json.loads(self.work("work:remove-JK-3")["preconditions"])
        self.assertEqual(pre[0]["date"], "2027-01-09")  # +30 days
        self.assertEqual(self.work("work:remove-JK-4")["status"], "blocked")
        r2 = kgmod.sync_flags(self.kg, FLAGS, TODAY)
        self.assertEqual((r2["entities_created"], r2["work_created"]), (0, 0))


class TestIntake(KGTest):
    def test_word_cap_rejects(self):
        with self.assertRaises(Exception):
            self.kg.observe("obs:big", "word " * 501, author="a")

    def test_observe_about_and_query(self):
        self.kg.add_entity("field:x", "field", "x", "a field")
        self.kg.observe("obs:1", "field x is deprecated", author="a",
                        about=("field:x",))
        q = self.kg.query_entity("field:x")
        self.assertEqual(len(q["observations"]), 1)


class TestSweep(KGTest):
    def seed_field(self):
        self.kg.add_entity("field:orders.legacy_status_code", "field",
                           "orders.legacy_status_code", "status code column")
        self.kg.add_entity("service:reporting", "service", "reporting",
                           "nightly export service")
        self.kg.observe(
            "obs:a", "orders legacy_status_code deprecated removable once "
                     "reporting moves off it", author="a",
            about=("field:orders.legacy_status_code", "service:reporting"))
        self.kg.observe(
            "obs:b", "orders legacy_status_code deprecated removable once "
                     "reporting moves off it entirely", author="b",
            about=("field:orders.legacy_status_code",))

    def test_derivation_blocked_then_ready(self):
        self.seed_field()
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        w = self.work("work:remove-orders.legacy_status_code")
        self.assertIsNotNone(w)
        self.assertEqual(w["status"], "blocked")
        self.kg.observe("obs:c", "reporting migrated off legacy_status_code, "
                                 "zero readers remain", author="c",
                        about=("service:reporting",))
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(
            self.work("work:remove-orders.legacy_status_code")["status"],
            "ready")

    def test_sweep_idempotent(self):
        self.seed_field()
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        s2 = kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(s2["decisions"], [])


class TestTemporal(KGTest):
    def test_contradiction_resolution_and_as_of(self):
        self.kg.add_entity("knob:JK-9", "knob", "flag9", "a flag")
        self.kg.observe("obs:remove", "JK-9 is dead code, remove it",
                        author="a", about=("knob:JK-9",),
                        created_at="2026-12-12T00:00:00+00:00")
        self.kg.observe("obs:keep", "JK-9 is a permanent kill switch, "
                                    "keep it, do not remove",
                        author="b", about=("knob:JK-9",),
                        created_at="2026-12-18T00:00:00+00:00")
        self.kg.add_edge("observation", "obs:remove", "observation",
                         "obs:keep", "contradicts", "test",
                         valid_from="2026-12-19")
        res = self.kg.resolve_contradiction("obs:keep", "obs:remove",
                                            at="2026-12-20T00:00:00+00:00")
        self.assertEqual(res["loser"], "obs:remove")
        then = self.kg.query_entity("knob:JK-9", as_of="2026-12-15")
        self.assertEqual([o["id"] for o in then["observations"]],
                         ["obs:remove"])
        now = self.kg.query_entity("knob:JK-9", as_of="2026-12-21")
        self.assertEqual([o["id"] for o in now["observations"]], ["obs:keep"])


class TestHybridSearch(KGTest):
    def test_identifier_exact_first_paraphrase_surfaces(self):
        self.kg.observe("obs:exact", "legacy_status_code is deprecated",
                        author="a")
        self.kg.observe("obs:lookalike", "legacy_region_code is active",
                        author="a")
        self.kg.observe("obs:para", "the old status column should be dropped",
                        author="a")
        hits = self.kg.search("legacy_status_code", k=3,
                              kinds=("observation",))
        self.assertEqual(hits[0]["id"], "obs:exact")
        self.assertEqual(hits[0]["bm25_rank"], 1)
        look = [h for h in hits if h["id"] == "obs:lookalike"][0]
        self.assertIsNone(look["bm25_rank"])


class TestMiner(KGTest):
    def test_triage_and_mine_proposes_blocked_work(self):
        self.kg.add_entity("field:orders.legacy_status_code", "field",
                           "orders.legacy_status_code", "status column")
        self.kg.add_entity("service:checkout", "service", "checkout",
                           "checkout service")
        self.kg.observe("obs:a", "legacy_status_code is deprecated and "
                                 "still read by reporting", author="a",
                        about=("field:orders.legacy_status_code",))
        self.kg.observe("obs:b", "checkout service is healthy", author="a",
                        about=("service:checkout",))
        tri = {r["entity"]: r["worth_mining"] for r in miner.triage(self.kg)}
        self.assertTrue(tri["field:orders.legacy_status_code"])
        self.assertFalse(tri["service:checkout"])
        props = miner.mine(self.kg, miner.StubMiner())
        self.assertEqual(len(props), 1)
        w = self.work(props[0]["work_item"])
        self.assertEqual(w["status"], "blocked")  # never ready from fuzzy
        just = self.kg.db.execute(
            "SELECT src_id FROM edges WHERE type='justifies' AND dst_id=?",
            (w["id"],)).fetchall()
        self.assertEqual([r[0] for r in just], ["obs:a"])
        # Idempotent: re-mining creates nothing new.
        props2 = miner.mine(self.kg, miner.StubMiner())
        self.assertTrue(all(p.get("skipped") for p in props2))


class TestLifecycle(KGTest):
    def test_claim_complete_abandon(self):
        kgmod.sync_flags(self.kg, FLAGS, TODAY)
        self.kg.set_work_status("work:remove-JK-1", "claimed", claimer="bot")
        self.kg.observe("obs:done", "removed JK-1 flag and dead branch",
                        author="bot")
        self.kg.set_work_status("work:remove-JK-1", "done",
                                resolution_obs_id="obs:done")
        self.assertEqual(self.work("work:remove-JK-1")["status"], "done")


class TestWorkDedup(KGTest):
    def test_exact_key_collision_merges_into_structured(self):
        kgmod.sync_flags(self.kg, FLAGS, TODAY)
        self.kg.observe("obs:evidence", "JK-1 old_flow rollout complete, "
                                        "flag is dead code", author="miner",
                        about=("knob:JK-1",))
        # Soft identity: vague type, own-words title, same canonical entity.
        res = self.kg.propose_work_deduped(
            "work:mined-remove-old-flow", "cleanup",
            "Remove old_flow flag JK-1", entity_id="knob:JK-1",
            created_by="miner:stub", justified_by=("obs:evidence",),
            judge=kgmod.StubJudge())
        self.assertEqual(res["action"], "merged_exact")
        self.assertEqual(res["work_item"], "work:remove-JK-1")
        self.assertIsNone(self.work("work:mined-remove-old-flow"))
        just = [r[0] for r in self.kg.db.execute(
            "SELECT src_id FROM edges WHERE type='justifies' "
            "AND dst_id='work:remove-JK-1'")]
        self.assertEqual(just, ["obs:evidence"])  # evidence attached

    def test_exact_key_resolves_entity_alias(self):
        self.kg.add_entity("field:legacy_user_id", "field",
                           "legacy_user_id", "old id column")
        self.kg.add_entity("field:legacyUserId", "field", "legacyUserId",
                           "old id column, camelCase alias")
        self.kg.db.execute("UPDATE entities SET canonical_id="
                           "'field:legacy_user_id' "
                           "WHERE id='field:legacyUserId'")
        self.kg.db.commit()
        self.kg.propose_work("work:remove-legacy", "field-removal",
                             "Remove legacy_user_id",
                             entity_id="field:legacy_user_id",
                             created_by="sweep:rule-R1", status="blocked")
        res = self.kg.propose_work_deduped(
            "work:mined-drop-legacy", "cleanup", "Drop legacyUserId field",
            entity_id="field:legacyUserId", created_by="miner:stub")
        self.assertEqual(res["action"], "merged_exact")
        self.assertEqual(res["work_item"], "work:remove-legacy")

    def test_fuzzy_merge_and_overlapping_distinct_kept(self):
        self.kg.add_entity("service:billing", "service", "billing",
                           "billing service")
        self.kg.propose_work(
            "work:dedupe-format", "cleanup",
            "Deduplicate format_currency into shared implementation",
            entity_id="service:billing", created_by="miner:stub",
            status="proposed",
            description="format_currency copied in billing and checkout")
        dup = self.kg.propose_work_deduped(
            "work:mined-format2", "cleanup",
            "Deduplicate format_currency into a shared implementation",
            entity_id=None, created_by="miner:stub",
            description="format_currency copied in billing and checkout",
            judge=kgmod.StubJudge())
        self.assertEqual(dup["action"], "merged_fuzzy")
        self.assertEqual(dup["work_item"], "work:dedupe-format")
        # Overlapping but distinct: migration that unblocks a removal.
        self.kg.add_entity("field:legacy_user_id", "field",
                           "legacy_user_id", "old id")
        self.kg.propose_work("work:remove-legacy", "field-removal",
                             "Remove legacy_user_id field",
                             entity_id="field:legacy_user_id",
                             created_by="sweep:rule-R1", status="blocked")
        mig = self.kg.propose_work_deduped(
            "work:migrate-invoice", "migration",
            "Migrate invoice_for from legacy_user_id to account_id",
            entity_id="field:legacy_user_id", created_by="miner:stub",
            judge=kgmod.StubJudge())
        self.assertEqual(mig["action"], "created")
        self.assertIsNotNone(self.work("work:migrate-invoice"))
        self.assertEqual(self.work("work:remove-legacy")["status"],
                         "blocked")

    def test_sweep_lane_canonical_selection_and_resurface(self):
        self.kg.add_entity("knob:JK-7", "knob", "flag7", "a flag")
        # Mined item first, structured item second: structured must win
        # canonical selection in the sweep lane regardless of age.
        self.kg.propose_work("work:mined-remove-jk7", "flag-removal",
                             "Remove JK-7 flag", entity_id="knob:JK-7",
                             created_by="miner:stub", status="proposed")
        self.kg.propose_work("work:remove-JK-7", "flag-removal",
                             "Remove knob flag7 (JK-7)",
                             entity_id="knob:JK-7",
                             created_by="structured-sync:flag-registry",
                             status="ready")
        summary = kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(len(summary["work_merged"]), 1)
        loser = self.work("work:mined-remove-jk7")
        self.assertEqual(loser["status"], "duplicate")
        self.assertEqual(loser["canonical_id"], "work:remove-JK-7")
        # Default views hide the duplicate.
        q = self.kg.query_entity("knob:JK-7")
        self.assertEqual([w["id"] for w in q["work_items"]],
                         ["work:remove-JK-7"])
        # Abandoning the canonical resurfaces the duplicate.
        self.kg.set_work_status("work:remove-JK-7", "abandoned")
        loser = self.work("work:mined-remove-jk7")
        self.assertEqual(loser["status"], "proposed")
        self.assertIsNone(loser["canonical_id"])


class TestPermanentPolicy(KGTest):
    def test_abandon_on_permanent_blocked_by_live_contradiction(self):
        # JK-2001 regression: permanent claim disputed by a remove
        # claim; removal work must stay blocked, not be abandoned.
        self.kg.add_entity("knob:JK-2001", "knob", "checkout_v2",
                           "checkout flag", source="structured-sync:x")
        self.kg.propose_work("work:remove-JK-2001", "flag-removal",
                             "Remove knob checkout_v2 (JK-2001)",
                             entity_id="knob:JK-2001",
                             created_by="structured-sync:flag-registry",
                             status="ready")
        self.kg.observe("obs:keep", "JK-2001 is a permanent emergency "
                                    "kill switch, do not remove",
                        author="explorer-a", about=("knob:JK-2001",))
        self.kg.observe("obs:remove", "JK-2001 has no operational "
                                      "purpose and should be removed",
                        author="explorer-b", about=("knob:JK-2001",))
        self.kg.add_edge("observation", "obs:keep", "observation",
                         "obs:remove", "contradicts", "test",
                         valid_from=TODAY)
        summary = kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        w = self.work("work:remove-JK-2001")
        self.assertEqual(w["status"], "blocked")  # not abandoned, not ready
        self.assertEqual(summary["abandoned"], [])
        self.assertEqual(len(summary["abandon_deferred"]), 1)
        # After resolution in favor of permanence, abandon may fire.
        self.kg.resolve_contradiction("obs:keep", "obs:remove")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(self.work("work:remove-JK-2001")["status"],
                         "abandoned")


class TestObservationDedup(KGTest):
    def test_sweep_merges_duplicate_observations(self):
        self.kg.add_entity("field:x", "field", "x", "a field")
        self.kg.observe("obs:old", "field x deprecated still read by "
                                   "reporting service nightly export",
                        author="a", about=("field:x",),
                        created_at="2026-12-01T00:00:00+00:00")
        self.kg.observe("obs:new", "field x deprecated still read by "
                                   "reporting service nightly export job",
                        author="b", about=("field:x",),
                        created_at="2026-12-02T00:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        rows = {r["id"]: dict(r) for r in self.kg.db.execute(
            "SELECT id,status,canonical_id FROM observations")}
        # Earlier observation is canonical; later merges into it.
        self.assertEqual(rows["obs:old"]["status"], "active")
        self.assertEqual(rows["obs:new"]["status"], "duplicate")
        self.assertEqual(rows["obs:new"]["canonical_id"], "obs:old")
        edge = self.kg.db.execute(
            "SELECT type FROM edges WHERE src_id='obs:new' "
            "AND dst_id='obs:old'").fetchone()
        self.assertEqual(edge[0], "duplicates")

    def test_unlinked_observation_intake_and_hint(self):
        r1 = self.kg.observe("obs:u1", "checkout latency spiked after "
                                       "the deploy yesterday", author="a")
        self.assertIsNone(r1["hint"])
        r2 = self.kg.observe("obs:u2", "checkout latency spiked after "
                                       "the deploy yesterday evening",
                             author="b")
        # Write accepted regardless; hint surfaces the near-duplicate.
        self.assertIsNotNone(r2["hint"])
        self.assertEqual(r2["hint"]["possible_duplicate_of"], "obs:u1")
        hits = self.kg.search("checkout latency", k=2,
                              kinds=("observation",))
        self.assertEqual({h["id"] for h in hits}, {"obs:u1", "obs:u2"})


class TestEntityDedup(KGTest):
    def test_sweep_entity_duplicate_merge_and_alias_resolution(self):
        self.kg.add_entity("field:legacy_user_id", "field",
                           "legacy_user_id", "old user id column")
        self.kg.add_entity("schema-field:legacyUserId", "field",
                           "legacyUserId", "old user id column")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        canon = self.kg.canonical_entity_id("schema-field:legacyUserId")
        self.assertIn(canon, ("field:legacy_user_id",
                              "schema-field:legacyUserId"))
        edge = self.kg.db.execute(
            "SELECT type FROM edges WHERE type='duplicates' "
            "AND src_kind='entity' AND dst_kind='entity'").fetchone()
        self.assertIsNotNone(edge)

    def test_structured_entities_never_merge(self):
        self.kg.add_entity("knob:JK-1", "knob", "same_name",
                           "identical description",
                           source="structured-sync:flag-registry")
        self.kg.add_entity("knob:JK-2", "knob", "same_name",
                           "identical description",
                           source="structured-sync:flag-registry")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertIsNone(self.kg.db.execute(
            "SELECT 1 FROM edges WHERE type='duplicates' "
            "AND src_kind='entity'").fetchone())


class TestPreconditionTransitions(KGTest):
    def test_not_before_and_depends_on_flip_ready(self):
        kgmod.sync_flags(self.kg, FLAGS, TODAY)
        self.assertEqual(self.work("work:remove-JK-3")["status"], "blocked")
        # Clock advances past rollout+30d.
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today="2027-01-10").run()
        self.assertEqual(self.work("work:remove-JK-3")["status"], "ready")
        # depends_on: blocked until dependency done.
        self.kg.propose_work("work:dep", "migration", "Migrate readers",
                             created_by="miner:stub", status="ready")
        self.kg.propose_work(
            "work:main", "cleanup", "Drop the column",
            created_by="miner:stub", status="blocked",
            preconditions=[{"kind": "depends_on", "work_item": "work:dep"}])
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(self.work("work:main")["status"], "blocked")
        self.kg.set_work_status("work:dep", "done")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(self.work("work:main")["status"], "ready")


class TestJudgeFailurePaths(KGTest):
    def test_parse_failure_is_unrelated_and_counted(self):
        class GarbageJudge(kgmod.LocalModelJudge):
            def __init__(self):
                self.parse_failures = 0
                self.calls = 0

            def start(self):
                pass

            def close(self):
                pass

            def _ask(self, prompt):
                return "I cannot decide, sorry!"

        judge = GarbageJudge()
        v = judge.classify("remove x", "keep x", kind="observation")
        self.assertEqual(v["verdict"], "unrelated")
        self.assertTrue(v["parse_failure"])
        self.assertEqual(judge.parse_failures, 1)

    def test_verdict_cache_avoids_second_judge_call(self):
        self.kg.observe("obs:a", "field x deprecated still read by "
                                 "reporting nightly", author="a")
        self.kg.observe("obs:b", "field x deprecated still read by "
                                 "reporting nightly export", author="b")
        judge = kgmod.StubJudge()
        kgmod.Sweep(self.kg, judge, today=TODAY).run()
        calls1 = judge.calls
        self.assertGreater(calls1, 0)
        kgmod.Sweep(self.kg, judge, today=TODAY).run()
        self.assertEqual(judge.calls, calls1)  # all verdicts cached


class TestSyncStateChanges(KGTest):
    def test_rollout_completes_between_syncs(self):
        kgmod.sync_flags(self.kg, FLAGS, TODAY)
        self.assertEqual(self.work("work:remove-JK-4")["status"], "blocked")
        updated = [dict(f) for f in FLAGS]
        updated[3].update(rollout_state="complete",
                          rollout_completed="2026-11-01")
        r = kgmod.sync_flags(self.kg, updated, TODAY)
        # G1 fixed 2026-12-28: sync propagates state changes to
        # existing work. Rollout completed 2026-11-01, +30d passed by
        # TODAY, so the ramping-era blocked work flips ready.
        self.assertEqual(r["work_created"], 0)
        self.assertEqual(r["work_updated"], 1)
        self.assertEqual(self.work("work:remove-JK-4")["status"], "ready")


class TestResolutionPaths(KGTest):
    def test_resolve_textual_dispute_without_edge(self):
        # Judge missed the edge; human resolution still works and
        # invalidates the loser (2026-12-28 local model attempt 2).
        self.kg.observe("obs:a", "remove the flag", author="a")
        self.kg.observe("obs:b", "keep the flag", author="b")
        r = self.kg.resolve_contradiction("obs:a", "obs:b")
        self.assertEqual(r["loser"], "obs:b")
        with self.assertRaises(ValueError):
            self.kg.resolve_contradiction("obs:a", "obs:b")  # inactive
        with self.assertRaises(ValueError):
            self.kg.resolve_contradiction("obs:a", "obs:missing")

    def test_winner_work_unblocked_loser_work_abandoned(self):
        self.kg.add_entity("knob:JK-9", "knob", "flag9", "a flag")
        self.kg.observe("obs:remove", "JK-9 dead code remove it",
                        author="a", about=("knob:JK-9",))
        self.kg.observe("obs:keep", "JK-9 permanent kill switch keep it",
                        author="b", about=("knob:JK-9",))
        self.kg.add_edge("observation", "obs:remove", "observation",
                         "obs:keep", "contradicts", "test",
                         valid_from=TODAY)
        self.kg.propose_work("work:remove-jk9", "flag-removal",
                             "Remove JK-9", entity_id="knob:JK-9",
                             created_by="miner:stub", status="blocked",
                             preconditions=[{
                                 "kind": "contradiction",
                                 "observation": "obs:remove",
                                 "with": "obs:keep"}],
                             justified_by=("obs:remove",))
        res = self.kg.resolve_contradiction("obs:keep", "obs:remove")
        self.assertEqual(res["work_abandoned"], ["work:remove-jk9"])
        self.assertEqual(self.work("work:remove-jk9")["status"],
                         "abandoned")


class TestSearchAndCaps(KGTest):
    def test_search_excludes_duplicate_work(self):
        self.kg.propose_work("work:a", "cleanup", "Remove dead export",
                             created_by="miner:stub", status="ready")
        self.kg.propose_work("work:b", "cleanup", "Remove dead export",
                             created_by="miner:stub", status="duplicate")
        hits = self.kg.search("dead export", k=5, kinds=("work_item",))
        self.assertEqual([h["id"] for h in hits], ["work:a"])

    def test_word_cap_entity_and_work(self):
        with self.assertRaises(Exception):
            self.kg.add_entity("field:big", "field", "big",
                               "word " * 501)
        with self.assertRaises(Exception):
            self.kg.propose_work("work:big", "cleanup", "word " * 501)


class TestEdgeVocabulary(KGTest):
    """6 core edges + free-form descriptive edges (2026-12-25)."""

    def test_descriptive_edge_write_read_search_snapshot(self):
        self.kg.add_entity("field:legacy_status_code", "field",
                           "legacy_status_code", "old status column")
        self.kg.add_entity("team:payments", "team", "payments", "")
        self.kg.add_entity("table:orders", "table", "orders", "")
        self.assertTrue(self.kg.assert_edge(
            "entity", "field:legacy_status_code", "entity", "team:payments",
            "owned_by", "agent:explorer"))
        self.assertTrue(self.kg.assert_edge(
            "entity", "field:legacy_status_code", "entity", "table:orders",
            "part-of", "agent:explorer"))  # normalized to part_of
        owned = self.kg.list_edges(type_="owned_by")
        self.assertEqual(len(owned), 1)
        self.assertEqual(owned[0]["dst_id"], "team:payments")
        self.assertEqual(owned[0]["asserted_by"], "agent:explorer")
        self.assertEqual(len(self.kg.list_edges(type_="part_of")), 1)
        hits = self.kg.search("owned_by payments", k=5, kinds=("edge",))
        self.assertTrue(any(h["kind"] == "edge"
                            and "owned_by" in h["text"] for h in hits))
        snap_types = {e["type"] for e in self.kg.snapshot()["edges"]}
        self.assertTrue({"owned_by", "part_of"} <= snap_types)
        self.assertNotIn("owned_by", kgmod.CORE_EDGES)
        self.assertEqual(len(kgmod.CORE_EDGES), 6)

    def test_core_edge_endpoint_validation(self):
        # Core types with wrong endpoint kinds are rejected (no spoofing
        # behavioral edges from descriptive writes).
        for src, dst, t in (("entity", "entity", "contradicts"),
                            ("work_item", "observation", "justifies"),
                            ("entity", "work_item", "about"),
                            ("observation", "entity", "depends_on"),
                            ("entity", "observation", "duplicates"),
                            ("work_item", "observation", "affects"),
                            ("observation", "observation", "Contradicts "),
                            ):
            # last one is actually valid kinds; handle separately below
            if t.strip().lower() == "contradicts" and src == "observation":
                continue
            with self.assertRaises(ValueError, msg=f"{src}->{dst} {t}"):
                self.kg.assert_edge(src, "x", dst, "y", t, "agent")
        # Case/separator variants normalize onto core and validate.
        self.assertTrue(self.kg.assert_edge(
            "observation", "obs:a", "observation", "obs:b",
            "Contradicts", "agent"))
        self.assertEqual(len(self.kg.list_edges(type_="contradicts")), 1)

    def test_descriptive_edge_has_no_behavioral_effect(self):
        # A free-form "blocks" / "disagrees_with" edge must not block
        # work, abandon work, or merge anything: only core types drive
        # behavior. (Neutral observation text so no core rule fires.)
        self.kg.add_entity("knob:JK-9", "knob", "checkout_v2", "flag")
        self.kg.observe("obs:a", "JK-9 checkout_v2 rollout metrics look "
                        "stable this week", author="a", about=["knob:JK-9"])
        self.kg.observe("obs:b", "JK-9 checkout_v2 error budget is "
                        "healthy this week", author="b", about=["knob:JK-9"])
        self.kg.propose_work("work:remove-JK-9", "flag-removal",
                             "Remove JK-9", entity_id="knob:JK-9",
                             created_by="structured-sync:flag-registry",
                             status="ready", justified_by=("obs:b",))
        self.kg.assert_edge("observation", "obs:a", "observation",
                            "obs:b", "disagrees_with", "agent")
        self.kg.assert_edge("observation", "obs:a", "work_item",
                            "work:remove-JK-9", "blocks", "agent")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        w = self.work("work:remove-JK-9")
        self.assertEqual(w["status"], "ready")  # not blocked/abandoned
        self.assertEqual(json.loads(w["preconditions"] or "[]"), [])
        self.assertEqual(self.kg.list_edges(type_="depends_on"), [])
        self.assertEqual(self.kg.list_edges(type_="affects"), [])
        self.assertEqual(self.kg.list_edges(type_="contradicts"), [])

    def test_legacy_edge_type_migration(self):
        import sqlite3
        path = os.path.join(self.tmp, "old.db")
        db = sqlite3.connect(path)
        db.execute(
            "CREATE TABLE edges(id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "src_kind TEXT,src_id TEXT,dst_kind TEXT,dst_id TEXT,type TEXT,"
            "asserted_by TEXT,confidence REAL,evidence TEXT,created_at TEXT,"
            "valid_from TEXT,valid_until TEXT,"
            "UNIQUE(src_kind,src_id,dst_kind,dst_id,type))")
        rows = [
            ("entity", "field:legacyUserId", "entity",
             "field:legacy_user_id", "same_as", "sweep:old", 0.9, "{}",
             "2026-12-24", "2026-12-24", None),
            ("observation", "obs:keep", "work_item", "work:rm",
             "resolved_by", "human", 1.0, '{"reason": "permanent"}',
             "2026-12-24", "2026-12-24", None),
            ("observation", "obs:done", "work_item", "work:wait",
             "unblocks", "sweep:preconditions", 1.0, "{}",
             "2026-12-24", "2026-12-24", None),
            ("observation", "obs:keep", "observation", "obs:rm",
             "contradicts", "sweep:old", 0.8, '{"similarity": 0.84}',
             "2026-12-24", "2026-12-24", "2026-12-25"),
            ("observation", "obs:keep", "observation", "obs:rm",
             "supersedes", "human", 1.0, "{}", "2026-12-25",
             "2026-12-25", None),
        ]
        db.executemany("INSERT INTO edges(src_kind,src_id,dst_kind,dst_id,"
                       "type,asserted_by,confidence,evidence,created_at,"
                       "valid_from,valid_until) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       rows)
        db.commit(); db.close()
        kg = kgmod.KG(path, kgmod.get_embedder("hash"))
        types = {r[0] for r in kg.db.execute("SELECT type FROM edges")}
        self.assertTrue(types <= set(kgmod.CORE_EDGES), types)
        self.assertEqual(len(kg.list_edges(type_="duplicates")), 1)
        affects = {(e["dst_id"],
                    json.loads(e["evidence"])["effect"])
                   for e in kg.list_edges(type_="affects")}
        self.assertEqual(affects, {("work:rm", "abandoned"),
                                   ("work:wait", "unblocked")})
        contra = kg.list_edges(type_="contradicts")
        self.assertEqual(len(contra), 1)
        res = json.loads(contra[0]["evidence"])["resolution"]
        self.assertEqual((res["winner"], res["loser"]),
                         ("obs:keep", "obs:rm"))
        # Idempotent: reopening does not re-convert or duplicate.
        kg2 = kgmod.KG(path, kgmod.get_embedder("hash"))
        self.assertEqual(len(kg2.list_edges()), 4)


class TestSimFindings20261225(KGTest):
    """Regressions from the 2026-12-25 full local model simulation."""

    def test_not_deprecated_derives_no_removal_work(self):
        self.kg.add_entity("field:orders.legacy_region_code", "field",
                           "orders.legacy_region_code", "tax region")
        self.kg.observe(
            "obs:trap", "legacy_region_code is explicitly not "
                        "deprecated despite its name; tax reporting "
                        "depends on it",
            author="explorer-a",
            about=("field:orders.legacy_region_code",))
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(self.kg.db.execute(
            "SELECT COUNT(*) FROM work_items").fetchone()[0], 0)

    def test_abandon_deferred_by_textual_removal_claim(self):
        # Bundled observations -> judge says related, no contradicts
        # edge; abandon-on-permanent must still defer.
        self.kg.add_entity("knob:JK-2001", "knob", "new_checkout_flow",
                           "checkout flag", source="structured-sync:x")
        self.kg.propose_work("work:remove-JK-2001", "flag-removal",
                             "Remove knob new_checkout_flow (JK-2001)",
                             entity_id="knob:JK-2001",
                             created_by="structured-sync:flag-registry",
                             status="ready")
        self.kg.observe("obs:a", "JK-2001 rollout complete, but "
                                 "documented as a permanent emergency "
                                 "kill switch that must not be removed",
                        author="explorer-a", about=("knob:JK-2001",))
        self.kg.observe("obs:b", "Contradiction: JK-2001 permanent "
                                 "kill switch vs docs saying it should "
                                 "be removed as routine cleanup",
                        author="explorer-b", about=("knob:JK-2001",))
        summary = kgmod.Sweep(self.kg, kgmod.StubJudge(),
                              today=TODAY).run()
        self.assertEqual(summary["abandoned"], [])
        self.assertEqual(len(summary["abandon_deferred"]), 1)
        self.assertEqual(self.work("work:remove-JK-2001")["status"],
                         "blocked")
        # Second sweep: precondition evaluation must not crash on the
        # textual-dispute precondition, nor flip the work ready.
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(self.work("work:remove-JK-2001")["status"],
                         "blocked")

    def test_local_model_triage_empty_answer_defaults_to_mine(self):
        triage = miner.LocalModelTriage(lambda prompt, max_tokens=0: None)
        verdict = triage({"id": "knob:X", "name": "x"},
                         [{"text": "something"}])
        self.assertTrue(verdict["worth_mining"])
        triage_no = miner.LocalModelTriage(
            lambda prompt, max_tokens=0: "No.")
        self.assertFalse(triage_no({"id": "knob:X", "name": "x"},
                                   [{"text": "something"}])
                         ["worth_mining"])


class TestLongitudinal20261228(KGTest):
    """Regressions from the 90-day longitudinal simulation
    (poc/longitudinal_sim.py; baseline 11/24, see TESTCODEBASE.md)."""

    def seed_field(self):
        self.kg.add_entity("field:user_profile.legacy_user_id", "field",
                           "user_profile.legacy_user_id", "old id")
        self.kg.add_entity("service:billing", "service", "billing", "")
        self.kg.observe(
            "obs:discover",
            "legacy_user_id is deprecated; billing still reads it, "
            "removal must wait until billing has migrated",
            author="a",
            about=("field:user_profile.legacy_user_id", "service:billing"),
            created_at="2027-01-02T12:00:00+00:00")

    def test_claim_guards_and_lease_expiry(self):
        kgmod.sync_flags(self.kg, FLAGS, TODAY)
        with self.assertRaises(ValueError):
            self.kg.claim_work("work:remove-JK-3", "agent-x")  # blocked
        self.kg.claim_work("work:remove-JK-1", "agent-a",
                           at="2027-01-01T12:00:00+00:00",
                           lease_days=14)
        with self.assertRaises(ValueError):
            self.kg.claim_work("work:remove-JK-1", "agent-b")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today="2027-01-20").run()
        w = self.work("work:remove-JK-1")
        self.assertEqual((w["status"], w["claimer"]), ("ready", None))

    def test_sync_permanent_abandons_existing_work(self):
        kgmod.sync_flags(self.kg, FLAGS, TODAY)
        self.assertEqual(self.work("work:remove-JK-1")["status"], "ready")
        updated = [dict(f) for f in FLAGS]
        updated[0].update(rollout_state="permanent",
                          rollout_completed=None)
        r = kgmod.sync_flags(self.kg, updated, TODAY)
        self.assertEqual(r["work_abandoned"], 1)
        self.assertEqual(self.work("work:remove-JK-1")["status"],
                         "abandoned")

    def test_stale_suppressed_reintroduction_fresh_work(self):
        self.seed_field()
        kgmod.Sweep(self.kg, kgmod.StubJudge()).run()
        wid = "work:remove-user_profile.legacy_user_id"
        self.assertEqual(self.work(wid)["status"], "blocked")
        self.kg.observe(
            "obs:migrated",
            "billing migrated off legacy_user_id; zero readers remain",
            author="a", about=("field:user_profile.legacy_user_id",
                               "service:billing"),
            created_at="2027-01-16T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today="2027-01-16").run()
        self.assertEqual(self.work(wid)["status"], "ready")
        self.kg.claim_work(wid, "agent-a",
                           at="2027-01-17T12:00:00+00:00")
        self.kg.observe("obs:resolution",
                        "Removed legacy_user_id; deprecated field no "
                        "longer exists", author="agent-a",
                        about=("field:user_profile.legacy_user_id",),
                        created_at="2027-01-21T12:00:00+00:00")
        self.kg.set_clock("2027-01-21T12:00:00+00:00")
        self.kg.set_work_status(wid, "done", claimer="agent-a",
                                resolution_obs_id="obs:resolution")
        st = self.kg.entity_state("field:user_profile.legacy_user_id")
        self.assertEqual(st["state"], "removed")
        # Stale doc (source predates removal): suppressed, no work.
        self.kg.observe(
            "obs:stale", "legacy_user_id is deprecated, remove it once "
            "billing migrates", author="c",
            provenance={"source_date": "2027-01-01"},
            about=("field:user_profile.legacy_user_id",),
            created_at="2027-01-31T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today="2027-01-31").run()
        miner.triage(self.kg)
        props = miner.mine(self.kg, miner.StubMiner(),
                           judge=kgmod.StubJudge())
        open_work = [w for w in self.kg.db.execute(
            "SELECT id FROM work_items WHERE status IN "
            "('proposed','ready','blocked','claimed')")]
        self.assertEqual(open_work, [])
        stale = self.kg.db.execute(
            "SELECT status FROM observations WHERE id='obs:stale'"
        ).fetchone()[0]
        self.assertEqual(stale, "stale")
        # Genuine reintroduction: fresh generation-2 work.
        self.kg.observe(
            "obs:reintro",
            "legacy_user_id was reintroduced; billing reads again, "
            "deprecated again, remove after billing migrates",
            author="a", provenance={"source_date": "2027-03-02"},
            about=("field:user_profile.legacy_user_id", "service:billing"),
            created_at="2027-03-02T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today="2027-03-02").run()
        st = self.kg.entity_state("field:user_profile.legacy_user_id")
        self.assertEqual((st["state"], st["generation"]), ("present", 2))
        fresh = self.work(wid + "-g2")
        self.assertIsNotNone(fresh)
        self.assertEqual(fresh["status"], "blocked")
        self.assertEqual(self.work(wid)["status"], "done")

    def test_unlinked_observation_linked_by_identifier(self):
        self.seed_field()
        self.kg.observe("obs:unlinked",
                        "legacy_user_id remains deprecated and billing "
                        "still reads it", author="c",
                        created_at="2027-01-09T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today="2027-01-09").run()
        edges = self.kg.list_edges(type_="about", src_id="obs:unlinked")
        self.assertEqual([e["dst_id"] for e in edges],
                         ["field:user_profile.legacy_user_id"])

    def test_trap_field_not_mined(self):
        self.kg.add_entity("field:orders.legacy_region_code", "field",
                           "orders.legacy_region_code", "tax region")
        self.kg.observe(
            "obs:trap", "legacy_region_code is explicitly not "
            "deprecated; tax reporting depends on it", author="a",
            about=("field:orders.legacy_region_code",))
        tri = {r["entity"]: r["worth_mining"]
               for r in miner.triage(self.kg)}
        self.assertFalse(tri["field:orders.legacy_region_code"])
        self.assertEqual(miner.mine(self.kg, miner.StubMiner()), [])

    def test_dirty_tracking_zero_calls_when_unchanged(self):
        self.seed_field()
        calls = {"triage": 0, "miner": 0}
        base_triage = miner.heuristic_triage

        def counting_triage(entity, obs):
            calls["triage"] += 1
            return base_triage(entity, obs)
        miner.triage(self.kg, counting_triage)
        miner.mine(self.kg, miner.StubMiner())
        first = dict(calls)
        miner.triage(self.kg, counting_triage)
        props = miner.mine(self.kg, miner.StubMiner())
        self.assertEqual(calls["triage"], first["triage"])
        self.assertTrue(all(p.get("skipped") for p in props))

    def test_alias_union_view(self):
        self.kg.add_entity("field:legacy_user_id", "field",
                           "legacy_user_id", "old id")
        self.kg.add_entity("field:legacyUserId", "field",
                           "legacyUserId", "alias")
        self.kg.db.execute("UPDATE entities SET canonical_id="
                           "'field:legacy_user_id' "
                           "WHERE id='field:legacyUserId'")
        self.kg.db.commit()
        self.kg.observe("obs:alias", "legacyUserId is deprecated",
                        author="a", about=("field:legacyUserId",))
        q = self.kg.query_entity("field:legacy_user_id")
        self.assertEqual([o["id"] for o in q["observations"]],
                         ["obs:alias"])

    def test_embedding_model_mixing_refused(self):
        self.kg.observe("obs:a", "something", author="a")
        other = kgmod.HashEmbedder()
        other.name = "some-other-model"
        with self.assertRaises(ValueError):
            kgmod.KG(os.path.join(self.tmp, "t.db"), other)

    def test_judge_parse_failure_not_cached(self):
        class GarbageJudge(kgmod.StubJudge):
            name = "garbage"

            def classify(self, a, b, kind="observation"):
                self.calls += 1
                return {"verdict": "unrelated", "confidence": 0.0,
                        "reason": "parse failure", "raw": "???",
                        "latency_s": 0.0, "parse_failure": True}
        self.kg.observe("obs:a", "field x deprecated still read by "
                        "reporting nightly", author="a")
        self.kg.observe("obs:b", "field x deprecated still read by "
                        "reporting nightly export", author="b")
        judge = GarbageJudge()
        kgmod.Sweep(self.kg, judge, today=TODAY).run()
        calls1 = judge.calls
        kgmod.Sweep(self.kg, judge, today=TODAY).run()
        self.assertGreater(judge.calls, calls1)  # retried once
        calls2 = judge.calls
        kgmod.Sweep(self.kg, judge, today=TODAY).run()
        # Bounded: after 2 attempts the pair cools down instead of
        # burning a judge call every sweep forever.
        self.assertEqual(judge.calls, calls2)

    def test_temporal_supersession_not_contradiction(self):
        class ContradictsJudge(kgmod.StubJudge):
            # Contradicts across the migration boundary only; sibling
            # claims from one bundle (G4 children) are related.
            name = "contradicts-migration"

            def classify(self, a, b, kind="observation"):
                self.calls += 1
                mig = lambda t: ("migrated off" in t
                                 or "zero readers" in t)
                verdict = ("contradicts" if mig(a) != mig(b)
                           else "related")
                return {"verdict": verdict, "confidence": 0.9,
                        "reason": "x", "raw": "{}", "latency_s": 0.0,
                        "parse_failure": False}
        self.seed_field()
        self.kg.observe(
            "obs:migrated2",
            "billing migrated off legacy_user_id; zero readers remain",
            author="a", about=("field:user_profile.legacy_user_id",),
            created_at="2027-01-16T12:00:00+00:00")
        kgmod.Sweep(self.kg, ContradictsJudge(), floor=0.0,
                    today="2027-01-16").run()
        # G4: the bundled discovery split; its children are the
        # claims temporal supersession closes.
        fam = self.kg.observation_family("obs:discover")
        statuses = {r[0]: r[1] for r in self.kg.db.execute(
            "SELECT id,status FROM observations WHERE id IN (%s)"
            % ",".join("?" * len(fam)), fam)}
        self.assertEqual(statuses["obs:discover"], "split")
        self.assertTrue(all(s == "superseded" for i, s in
                            statuses.items() if i != "obs:discover"),
                        statuses)
        live = self.kg.db.execute(
            "SELECT COUNT(*) FROM edges WHERE type='contradicts' "
            "AND valid_until IS NULL").fetchone()[0]
        self.assertEqual(live, 0)



class TestClaimSplitting20261229(KGTest):
    """G4: bundled observations split into atomic child claims at
    sweep time; dedup/contradiction/resolution work at claim level.
    Longitudinal evidence: poc/longitudinal_sim.py days 2-9
    (baseline 28/33 pre-fix, 33/33 after, stub inner loop)."""

    FIELD = "field:orders.legacy_discount_code"
    REPORTING = "service:reporting"

    def seed(self):
        self.kg.add_entity(self.FIELD, "field",
                           "orders.legacy_discount_code",
                           "Deprecated discount code column on orders, "
                           "superseded by discount_id; monthly finance "
                           "exports still read it.")
        self.kg.add_entity(self.REPORTING, "service", "reporting",
                           "Reporting service, monthly finance exports.")

    def bundle_a(self):
        self.kg.observe(
            "obs:a",
            "orders.legacy_discount_code is deprecated, superseded by "
            "discount_id. Reporting still reads legacy_discount_code "
            "for monthly finance exports. legacy_discount_code should "
            "be removed once reporting migrates to discount_id.",
            author="explorer-a",
            provenance={"evidence": "schema.py",
                        "source_date": "2027-01-03"},
            about=(self.FIELD, self.REPORTING),
            created_at="2027-01-03T12:00:00+00:00")

    def test_bundle_split_children_inherit(self):
        self.seed(); self.bundle_a()
        s = kgmod.Sweep(self.kg, kgmod.StubJudge(),
                        today="2027-01-03").run()
        self.assertEqual(s["splitter_calls"], 1)
        fam = self.kg.observation_family("obs:a")
        self.assertEqual(len(fam), 4)  # parent + 3 atomic claims
        parent = self.kg.db.execute(
            "SELECT status,split_state,valid_until FROM observations "
            "WHERE id='obs:a'").fetchone()
        self.assertEqual(tuple(parent)[:2], ("split", "split"))
        self.assertIsNotNone(parent[2])
        for cid in fam[1:]:
            row = self.kg.db.execute(
                "SELECT status,created_at,provenance,split_state "
                "FROM observations WHERE id=?", (cid,)).fetchone()
            self.assertEqual(row[0], "active")
            # Claim date inherited, not split date.
            self.assertEqual(row[1], "2027-01-03T12:00:00+00:00")
            self.assertEqual(json.loads(row[2])["split_from"], "obs:a")
            self.assertEqual(row[3], "atomic")
            about = {r[0] for r in self.kg.db.execute(
                "SELECT dst_id FROM edges WHERE src_id=? AND "
                "type='about'", (cid,))}
            self.assertEqual(about, {self.FIELD, self.REPORTING})
            self.assertEqual(self.kg.db.execute(
                "SELECT COUNT(*) FROM edges WHERE src_id=? AND "
                "dst_id='obs:a' AND type='split_from'",
                (cid,)).fetchone()[0], 1)
        w = self.work("work:remove-orders.legacy_discount_code")
        self.assertEqual(w["status"], "blocked")

    def test_atomic_not_split_and_sweep_idempotent(self):
        self.seed()
        self.kg.observe("obs:atomic",
                        "legacy_discount_code values are stored as "
                        "integers.", author="a", about=(self.FIELD,))
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(self.kg.observation_family("obs:atomic"),
                         ["obs:atomic"])
        s2 = kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual(s2["splitter_calls"], 0)
        self.assertEqual(s2["decisions"], [])

    def test_twin_bundles_partial_merge(self):
        self.seed(); self.bundle_a()
        kgmod.Sweep(self.kg, kgmod.StubJudge()).run()
        self.kg.observe(
            "obs:b",
            "orders.legacy_discount_code is deprecated, superseded by "
            "discount_id. Reporting still reads legacy_discount_code "
            "for monthly finance exports. Checkout caches "
            "legacy_discount_code nightly for coupon validation.",
            author="explorer-b", about=(self.FIELD,),
            created_at="2027-01-04T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today="2027-01-04").run()
        fam_a = self.kg.observation_family("obs:a")
        rows_b = [dict(r) for r in self.kg.db.execute(
            "SELECT id,text,status,canonical_id FROM observations "
            "WHERE parent_id='obs:b'")]
        merged = [r for r in rows_b if r["status"] == "duplicate"
                  and r["canonical_id"] in fam_a]
        unique = [r for r in rows_b if r["status"] == "active"
                  and "caches" in r["text"]]
        self.assertEqual(len(merged), 2)
        self.assertEqual(len(unique), 1)

    def test_cross_entity_claims_never_merge(self):
        # Templated wording, different fields: entity links partition
        # dedup, both fields derive their own removal work.
        self.seed()
        self.kg.add_entity("field:user_profile.legacy_user_id", "field",
                           "user_profile.legacy_user_id",
                           "Deprecated user id column.")
        self.kg.observe(
            "obs:x", "orders.legacy_discount_code is deprecated, "
            "superseded by discount_id.", author="a",
            about=(self.FIELD,))
        self.kg.observe(
            "obs:y", "user_profile.legacy_user_id is deprecated, "
            "superseded by account_id.", author="b",
            about=("field:user_profile.legacy_user_id",))
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        for oid in ("obs:x", "obs:y"):
            st = self.kg.db.execute(
                "SELECT status FROM observations WHERE id=?",
                (oid,)).fetchone()[0]
            self.assertEqual(st, "active", oid)
        self.assertIsNotNone(
            self.work("work:remove-orders.legacy_discount_code"))
        self.assertIsNotNone(
            self.work("work:remove-user_profile.legacy_user_id"))

    def test_family_resolution_preserves_factual_sibling(self):
        self.seed(); self.bundle_a()
        kgmod.Sweep(self.kg, kgmod.StubJudge()).run()
        self.kg.observe(
            "obs:keep",
            "legacy_discount_code must be kept indefinitely for tax "
            "audit joins. legacy_discount_code should not be removed. "
            "Reporting exports legacy_discount_code totals every month.",
            author="explorer-c", about=(self.FIELD,),
            created_at="2027-01-07T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today="2027-01-07").run()
        contra = self.kg.db.execute(
            "SELECT COUNT(*) FROM edges WHERE type='contradicts' "
            "AND valid_until IS NULL AND (src_id LIKE 'obs:keep%' "
            "OR dst_id LIKE 'obs:keep%')").fetchone()[0]
        self.assertGreaterEqual(contra, 1)
        res = self.kg.resolve_contradiction(
            "obs:a", "obs:keep", resolved_by="human",
            at="2027-01-10T12:00:00+00:00")
        rows = {r[0]: r[1] for r in self.kg.db.execute(
            "SELECT id,status FROM observations "
            "WHERE parent_id='obs:keep'")}
        texts = {r[0]: r[1] for r in self.kg.db.execute(
            "SELECT id,text FROM observations WHERE parent_id='obs:keep'")}
        for cid, st in rows.items():
            if "exports" in texts[cid]:
                self.assertEqual(st, "active", cid)  # factual sibling
            else:
                self.assertEqual(st, "invalidated", cid)
        self.assertTrue(res["invalidated"])

    def test_splitter_hallucination_rejected_bounded(self):
        class InventingJudge(kgmod.StubJudge):
            name = "inventing-splitter"

            def split_claims(self, text):
                self.splitter_calls += 1
                return {"claims": ["legacy_discount_code is deprecated.",
                                   "secret_field_xyz must be removed."],
                        "raw": "", "latency_s": 0.0,
                        "parse_failure": False}
        self.seed(); self.bundle_a()
        for _ in range(2):
            kgmod.Sweep(self.kg, InventingJudge(),
                        today="2027-01-03").run()
        self.assertEqual(self.kg.observation_family("obs:a"), ["obs:a"])
        st = self.kg.db.execute(
            "SELECT status,split_state,split_attempts FROM "
            "observations WHERE id='obs:a'").fetchone()
        self.assertEqual(tuple(st), ("active", "atomic", 2))
        # Third sweep pays no splitter call: bounded, loud, done.
        s3 = kgmod.Sweep(self.kg, InventingJudge(),
                         today="2027-01-03").run()
        self.assertEqual(s3["splitter_calls"], 0)

    def test_validate_claims_grounding(self):
        parent = "legacy_discount_code is deprecated. Reporting reads it."
        self.assertIsNone(kgmod.validate_claims(
            parent, ["other_field_abc is deprecated."]))
        self.assertIsNone(kgmod.validate_claims(parent, []))
        self.assertIsNone(kgmod.validate_claims(
            parent, ["claim one here."] * 9))
        ok = kgmod.validate_claims(
            parent, ["legacy_discount_code is deprecated.",
                     "Reporting reads legacy_discount_code."])
        self.assertEqual(len(ok), 2)


class TestFuzzyLinking20261229(KGTest):
    """G2 fuzzy lane: identifier-free claims link by embedding
    shortlist + judge; decoys stay unlinked."""

    def test_fuzzy_link_and_decoy(self):
        self.kg.add_entity(
            "field:orders.legacy_discount_code", "field",
            "orders.legacy_discount_code",
            "Deprecated discount code column on orders, superseded by "
            "discount_id; monthly finance exports still read it.")
        self.kg.observe(
            "obs:fuzzy",
            "The deprecated discount code column on orders is still "
            "read by monthly finance exports.", author="c", about=())
        self.kg.observe("obs:decoy", "The cafeteria menu rotates "
                        "every week.", author="c", about=())
        kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        linked = [r[0] for r in self.kg.db.execute(
            "SELECT dst_id FROM edges WHERE src_id='obs:fuzzy' "
            "AND type='about'")]
        self.assertEqual(linked, ["field:orders.legacy_discount_code"])
        ev = json.loads(self.kg.db.execute(
            "SELECT evidence FROM edges WHERE src_id='obs:fuzzy' "
            "AND type='about'").fetchone()[0])
        self.assertEqual(ev["how"], "fuzzy judge link")
        self.assertEqual(self.kg.db.execute(
            "SELECT COUNT(*) FROM edges WHERE src_id='obs:decoy' "
            "AND type='about'").fetchone()[0], 0)
        # Repeat sweep: cached verdicts, zero judge/splitter calls.
        s2 = kgmod.Sweep(self.kg, kgmod.StubJudge(), today=TODAY).run()
        self.assertEqual((s2["judge_calls"], s2["splitter_calls"]),
                         (0, 0))


class TestLocalModelG4Findings20261229(KGTest):
    """local model longitudinal attempt 1 (29/33, 194 calls) findings:
    sibling claims judged against each other (day-60 bundle's own
    children "contradicted", blocking fresh work days 75/80);
    normative keep claim duplicate-merged into a factual claim
    (day 12); historical search crowded out split parents (day 30);
    shortlist floor 0.35 paid 158 judge calls for 26 actionable
    verdicts (floor now 0.6, calibrated on that run's sims)."""

    FIELD = "field:user_profile.legacy_user_id"

    def seed(self):
        self.kg.add_entity(self.FIELD, "field",
                           "user_profile.legacy_user_id",
                           "Deprecated user id column, superseded by "
                           "account_id; billing reads it.")

    def test_siblings_never_judged_against_each_other(self):
        self.seed()
        self.kg.observe(
            "obs:bundle",
            "user_profile.legacy_user_id was reintroduced for partner "
            "sync. The field is deprecated again and must be removed "
            "after billing migrates back to account_id.",
            author="explorer", about=(self.FIELD,),
            created_at="2027-03-02T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(),
                    today="2027-03-02").run()
        fam = self.kg.observation_family("obs:bundle")
        self.assertGreater(len(fam), 2)  # split happened
        judged = {(r[0], r[1]) for r in self.kg.db.execute(
            "SELECT a_id,b_id FROM judge_cache "
            "WHERE kind='observation'")}
        for a, b in judged:
            self.assertFalse(a in fam and b in fam,
                             f"sibling pair judged: {a} vs {b}")
        contra = self.kg.db.execute(
            "SELECT COUNT(*) FROM edges WHERE type='contradicts' "
            "AND src_id LIKE 'obs:bundle%' "
            "AND dst_id LIKE 'obs:bundle%'").fetchone()[0]
        self.assertEqual(contra, 0)

    def test_normative_claim_never_duplicate_merged_into_factual(self):
        self.seed()
        self.kg.observe(
            "obs:fact",
            "billing audit still reads legacy_user_id for finance "
            "joins every month", author="a", about=(self.FIELD,),
            created_at="2027-01-01T12:00:00+00:00")
        self.kg.observe(
            "obs:keep",
            "do not remove legacy_user_id, billing audit still reads "
            "legacy_user_id for finance joins", author="b",
            about=(self.FIELD,),
            created_at="2027-01-02T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(),
                    today="2027-01-02").run()
        status = self.kg.db.execute(
            "SELECT status FROM observations WHERE id='obs:keep'"
        ).fetchone()[0]
        self.assertNotEqual(status, "duplicate")

    def test_reader_claim_naming_field_links_and_blocks(self):
        # local model full sim 2026-12-29: reader claim linked only to
        # the service; field-removal work derived ready while
        # billing still read the field.
        self.seed()
        self.kg.add_entity("service:billing-service", "service",
                           "billing-service", "Billing service.")
        self.kg.observe(
            "obs:deprecated",
            "USER_PROFILE.legacy_user_id is deprecated and "
            "superseded by account_id.", author="a",
            about=(self.FIELD,),
            created_at="2027-01-01T12:00:00+00:00")
        self.kg.observe(
            "obs:reader",
            "billing invoice_for still reads profile legacy_user_id "
            "for invoice lookups.", author="a",
            about=("service:billing-service",),
            created_at="2027-01-01T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(),
                    today="2027-01-01").run()
        about = {r[0] for r in self.kg.db.execute(
            "SELECT dst_id FROM edges WHERE src_id='obs:reader' "
            "AND type='about'")}
        self.assertIn(self.FIELD, about)
        w = self.work("work:remove-user_profile.legacy_user_id")
        self.assertIsNotNone(w)
        self.assertEqual(w["status"], "blocked")

    def test_historical_search_returns_split_parent(self):
        self.seed()
        self.kg.observe(
            "obs:bundle",
            "user_profile.legacy_user_id is deprecated, superseded "
            "by account_id. Billing still reads legacy_user_id for "
            "invoice lookups.", author="explorer",
            about=(self.FIELD,),
            created_at="2027-01-02T12:00:00+00:00")
        kgmod.Sweep(self.kg, kgmod.StubJudge(),
                    today="2027-01-02").run()
        hist = [h["id"] for h in self.kg.search(
            "legacy_user_id deprecated", k=10,
            kinds=("observation",), include_historical=True)]
        self.assertIn("obs:bundle", hist)
        self.assertFalse(any("#" in h for h in hist),
                         f"split children in historical search: {hist}")


class TestModelOutageG6(KGTest):
    """G6: model unavailable must defer, never corrupt or silently
    skip. Transport failure is not a verdict and not a parse
    failure; pending state survives to a recovery sweep."""

    def seed(self):
        self.kg.add_entity("field:legacy_code", "field", "legacy_code",
                           "legacy code column")
        self.kg.observe(
            "obs:bundle",
            "legacy_code is deprecated and removable. Reporting still "
            "reads legacy_code for exports.",
            author="explorer", about=("field:legacy_code",),
            created_at="2027-01-02T12:00:00+00:00")
        self.kg.observe(
            "obs:dup", "legacy_code column is deprecated; it can be removed.",
            author="explorer", about=("field:legacy_code",),
            created_at="2027-01-02T13:00:00+00:00")

    def obs_row(self, oid):
        return dict(self.kg.db.execute(
            "SELECT * FROM observations WHERE id=?", (oid,)).fetchone())

    def test_startup_outage_degrades_and_preserves_pending(self):
        self.seed()
        class DownJudge(kgmod.StubJudge):
            def start(self):
                raise kgmod.ModelUnavailable("server down", retryable=True)
        r = kgmod.Sweep(self.kg, DownJudge()).run()
        self.assertEqual(r["model_status"], "degraded")
        self.assertGreater(r["pending_model_operations"], 0)
        # nothing split, nothing marked atomic, no cache poisoning
        self.assertIsNone(self.obs_row("obs:bundle")["split_state"])
        self.assertEqual(self.kg.db.execute(
            "SELECT COUNT(*) FROM judge_cache").fetchone()[0], 0)
        # recovery sweep completes the deferred work
        r2 = kgmod.Sweep(self.kg, kgmod.StubJudge(),
                         today="2027-01-03").run()
        self.assertEqual(r2["model_status"], "ok")
        self.assertEqual(self.obs_row("obs:bundle")["split_state"], "split")

    def test_mid_sweep_death_no_cache_poisoning_then_recovery(self):
        self.seed()
        class DyingJudge(kgmod.StubJudge):
            def classify(self, a, b, kind="observation"):
                raise kgmod.ModelUnavailable("died", retryable=True)
        r = kgmod.Sweep(self.kg, DyingJudge()).run()
        self.assertEqual(r["model_status"], "degraded")
        # transport failures never enter the verdict cache (the old
        # code cached them as parse failures -> 30-day cooldown)
        self.assertEqual(self.kg.db.execute(
            "SELECT COUNT(*) FROM judge_cache").fetchone()[0], 0)
        r2 = kgmod.Sweep(self.kg, kgmod.StubJudge(),
                         today="2027-01-03").run()
        self.assertEqual(r2["model_status"], "ok")

    def test_splitter_outage_leaves_split_state_null(self):
        self.seed()
        class SplitDown(kgmod.StubJudge):
            def split_claims(self, text):
                raise kgmod.ModelUnavailable("down", retryable=True)
        kgmod.Sweep(self.kg, SplitDown()).run()
        row = self.obs_row("obs:bundle")
        self.assertIsNone(row["split_state"])
        self.assertEqual(row["split_attempts"], 0)
        kgmod.Sweep(self.kg, kgmod.StubJudge()).run()
        self.assertEqual(self.obs_row("obs:bundle")["split_state"], "split")

    def test_exact_duplicate_costs_no_judge_call(self):
        self.kg.add_entity("field:x", "field", "x", "x field")
        self.kg.observe("obs:1", "field x is deprecated",
                        author="a", about=("field:x",))
        self.kg.observe("obs:2", "Field x is deprecated.",
                        author="b", about=("field:x",))
        judge = kgmod.StubJudge()
        r = kgmod.Sweep(self.kg, judge).run()
        self.assertEqual(judge.calls, 0)
        self.assertGreaterEqual(r["deterministic_verdicts"], 1)

    def test_obviously_atomic_skips_splitter_bundle_does_not(self):
        self.assertTrue(kgmod.obviously_atomic("field x is deprecated"))
        self.assertFalse(kgmod.obviously_atomic(
            "field x is deprecated and reporting still reads it"))
        self.assertFalse(kgmod.obviously_atomic(
            "field x is deprecated. Reporting still reads it."))

    def test_triage_outage_defers_and_retries(self):
        # Signal-free entity: model triage is actually consulted.
        # (Signal-bearing entities use the deterministic lane and a
        # model outage must not block them; see external-trial tests.)
        self.kg.add_entity("field:x", "field", "x", "x field")
        self.kg.observe("obs:1", "field x behaves oddly on Tuesdays",
                        author="a", about=("field:x",))
        def down(e, obs):
            raise kgmod.ModelUnavailable("down", retryable=True)
        r = miner.triage(self.kg, down)
        self.assertEqual(r[0]["action"], "deferred_model_unavailable")
        attrs = json.loads(self.kg.db.execute(
            "SELECT attrs FROM entities WHERE id='field:x'"
        ).fetchone()[0] or "{}")
        self.assertNotIn("triage_obs_hash", attrs)
        r2 = miner.triage(self.kg, miner.heuristic_triage)
        self.assertNotEqual(r2[0].get("action"), "deferred_model_unavailable")

    def test_miner_outage_does_not_save_dirty_hash(self):
        self.kg.add_entity("field:x", "field", "x", "x field")
        self.kg.observe("obs:1", "field x is deprecated and removable",
                        author="a", about=("field:x",))
        miner.triage(self.kg, miner.heuristic_triage)
        class DownMiner:
            def propose(self, e, obs):
                raise kgmod.ModelUnavailable("down", retryable=True)
        r = miner.mine(self.kg, DownMiner())
        self.assertEqual(r[0]["action"], "deferred_model_unavailable")
        attrs = json.loads(self.kg.db.execute(
            "SELECT attrs FROM entities WHERE id='field:x'"
        ).fetchone()[0] or "{}")
        self.assertNotIn("mined_hash", attrs)
        # recovery: stub miner now actually mines it
        r2 = miner.mine(self.kg, miner.StubMiner())
        self.assertTrue(any(x.get("action") in ("created", "merged")
                            for x in r2), r2)

    def test_miner_output_failure_bounded_and_loud(self):
        self.kg.add_entity("field:x", "field", "x", "x field")
        self.kg.observe("obs:1", "field x is deprecated and removable",
                        author="a", about=("field:x",))
        miner.triage(self.kg, miner.heuristic_triage)
        class GarbageMiner:
            def propose(self, e, obs):
                raise kgmod.ModelUnavailable(
                    "unparseable", output_failure=True)
        r1 = miner.mine(self.kg, GarbageMiner())
        self.assertEqual(r1[0]["action"], "deferred_output_failure")
        r2 = miner.mine(self.kg, GarbageMiner())
        self.assertEqual(r2[0]["action"],
                         "deferred_output_failure_giving_up")

    def test_work_dedup_judge_outage_defers_creation(self):
        self.kg.add_entity("field:x", "field", "x", "x field")
        self.kg.add_entity("field:y", "field", "y", "y field")
        self.kg.propose_work("work:remove-x", "remove_field",
                             "Remove deprecated legacy_code column",
                             entity_id="field:x")
        class DownJudge(kgmod.StubJudge):
            def classify(self, a, b, kind="observation"):
                raise kgmod.ModelUnavailable("down", retryable=True)
        res = self.kg.propose_work_deduped(
            "work:remove-x-2", "migration",
            "Deprecated legacy_code column cleanup",
            entity_id="field:x", judge=DownJudge())
        self.assertEqual(res["action"], "deferred_model_unavailable")
        self.assertIsNone(self.work("work:remove-x-2"))



class TestExternalTrial20261229(KGTest):
    """Regressions from the first non-planted codebase trial
    (java-raytracer, local model explorers/judge/miner)."""

    def test_distinct_classes_templated_descriptions_never_merge(self):
        for cls in ("DataPointBuffer", "Plane3d", "PointLight"):
            self.kg.add_entity(f"class:{cls}", "class", cls,
                               f"Java class {cls}.")
            self.kg.observe(f"obs:{cls}", f"{cls} has no callers",
                            author="a", about=(f"class:{cls}",))
        kgmod.Sweep(self.kg, kgmod.StubJudge(), floor=0.0).run()
        merged = self.kg.db.execute(
            "SELECT COUNT(*) FROM entities WHERE canonical_id IS NOT NULL"
        ).fetchone()[0]
        self.assertEqual(merged, 0)

    def test_rename_canonical_is_current_identity(self):
        self.kg.add_entity("class:Vector3d", "class", "Vector3d",
                           "Immutable 3D vector class.")
        self.kg.add_entity("class:Vector3D", "class", "Vector3D",
                           "Core 3D vector type (pre-rename name).")
        self.kg.observe("obs:new", "Vector3d is the core vector type",
                        author="a", about=("class:Vector3d",),
                        created_at="2026-12-29T12:00:00+00:00")
        self.kg.observe("obs:old", "Vector3D is the core vector type",
                        author="b", about=("class:Vector3D",),
                        created_at="2017-01-06T12:00:00+00:00")
        class DupJudge(kgmod.StubJudge):
            def classify(self, a, b, kind="observation"):
                if kind == "entity":
                    self.calls += 1
                    return {"verdict": "duplicate", "confidence": 0.95,
                            "reason": "rename", "raw": "{}",
                            "latency_s": 0.0, "parse_failure": False}
                return super().classify(a, b, kind=kind)

        kgmod.Sweep(self.kg, DupJudge(), floor=0.0,
                    entity_floor=0.0).run()
        self.assertEqual(self.kg.canonical_entity_id("class:Vector3D"),
                         "class:Vector3d")
        self.assertEqual(self.kg.canonical_entity_id("class:Vector3d"),
                         "class:Vector3d")

    def test_alias_lifecycle_state_resolves_canonical(self):
        self.kg.add_entity("class:Foo", "class", "Foo", "thing")
        self.kg.add_entity("class:FooImpl", "class", "FooImpl",
                           "thing implementation")
        self.kg.db.execute(
            "UPDATE entities SET canonical_id='class:Foo' "
            "WHERE id='class:FooImpl'")
        self.kg.db.commit()
        self.kg.mark_entity_removed("class:FooImpl")
        self.assertEqual(self.kg.entity_state("class:FooImpl")["state"],
                         "removed")
        self.assertEqual(self.kg.entity_state("class:Foo")["state"],
                         "removed")

    def test_observation_id_reuse_idempotent_or_rejected(self):
        self.kg.add_entity("class:Foo", "class", "Foo", "thing")
        self.kg.observe("obs:1", "Foo is dead code", author="a",
                        about=("class:Foo",))
        replay = self.kg.observe("obs:1", "Foo is dead code", author="a",
                                 about=("class:Foo",))
        self.assertTrue(replay["idempotent_replay"])
        with self.assertRaises(ValueError):
            self.kg.observe("obs:1", "Foo is live code", author="a",
                            about=("class:Foo",))
        row = self.kg.db.execute(
            "SELECT text,status FROM observations WHERE id='obs:1'"
        ).fetchone()
        self.assertEqual((row[0], row[1]), ("Foo is dead code", "active"))

    def test_reintroduced_class_work_not_absorbed_by_old_epoch(self):
        self.kg.add_entity("class:RayCastArguments", "class",
                           "RayCastArguments", "unused holder")
        self.kg.observe("obs:dead", "RayCastArguments has no callers",
                        author="a", about=("class:RayCastArguments",))
        first = self.kg.propose_work_deduped(
            "work:remove-raycast", "cleanup",
            "Remove dead RayCastArguments class",
            entity_id="class:RayCastArguments")
        self.assertEqual(first["action"], "created")
        self.kg.set_work_status("work:remove-raycast", "blocked")
        # Removal completes via a separate removal item, then the
        # class is reintroduced as generation 2.
        self.kg.propose_work("work:remove-raycast-done", "entity-removal",
                             "Remove RayCastArguments",
                             entity_id="class:RayCastArguments",
                             status="ready")
        self.kg.observe("obs:removed", "RayCastArguments was removed",
                        author="a", about=("class:RayCastArguments",))
        self.kg.set_work_status("work:remove-raycast-done", "done",
                                resolution_obs_id="obs:removed")
        self.kg.mark_entity_reintroduced("class:RayCastArguments")
        second = self.kg.propose_work_deduped(
            "work:remove-raycast-g2", "cleanup",
            "Remove reintroduced RayCastArguments class",
            entity_id="class:RayCastArguments")
        self.assertEqual(second["action"], "created", second)
        self.assertEqual(self.work("work:remove-raycast-g2")["generation"], 2)

    def test_miner_dirty_hash_ignores_work_status_flips(self):
        self.kg.add_entity("class:Foo", "class", "Foo", "thing")
        self.kg.observe("obs:1", "Foo is dead code and unused",
                        author="a", about=("class:Foo",))
        miner.triage(self.kg, miner.heuristic_triage)
        calls = []

        class CountingMiner(miner.StubMiner):
            def propose(self, entity, observations):
                calls.append(entity["id"])
                return super().propose(entity, observations)

        miner.mine(self.kg, CountingMiner())
        # Sweep flips proposed -> ready; that must not re-mine.
        self.kg.db.execute(
            "UPDATE work_items SET status='ready' WHERE status='proposed'")
        self.kg.db.commit()
        miner.mine(self.kg, CountingMiner())
        self.assertEqual(calls, ["class:Foo"])

    def test_signal_first_triage_skips_model(self):
        self.kg.add_entity("class:Foo", "class", "Foo", "thing")
        self.kg.observe("obs:1", "Foo.clamp always returns 1, incorrect",
                        author="a", about=("class:Foo",))

        def down(e, obs):
            raise kgmod.ModelUnavailable("down", retryable=True)

        r = miner.triage(self.kg, down)
        self.assertTrue(r[0]["worth_mining"])
        self.assertEqual(r[0]["classifier"], "signal-first")

    def test_splitter_pronoun_fragment_rejected(self):
        parent = ("RayCastArguments was reintroduced and exists again "
                  "with no callers; it is dead code again and should "
                  "be removed.")
        claims = ["RayCastArguments was reintroduced",
                  "it is dead code again", "it should be removed"]
        self.assertIsNone(kgmod.validate_claims(parent, claims))

    def test_judge_cache_key_includes_prompt_version(self):
        h1 = kgmod._pair_hash("observation", "a", "b", "x", "y", "judge")
        old = kgmod.PROMPT_VERSION
        try:
            kgmod.PROMPT_VERSION = old + "-next"
            h2 = kgmod._pair_hash("observation", "a", "b", "x", "y", "judge")
        finally:
            kgmod.PROMPT_VERSION = old
        self.assertNotEqual(h1, h2)

    def test_nonmaterial_contradiction_does_not_block_shared_remedy(self):
        self.kg.add_entity("method:RayTracer.fresnel", "method",
                           "RayTracer.fresnel", "Fresnel coefficients")
        self.kg.observe(
            "obs:clamp-a",
            "RayTracer.fresnel calls clamp(-1, 1, I.dot(N)) with "
            "reversed arguments, so cosi is always -1",
            author="a", about=("method:RayTracer.fresnel",))
        self.kg.observe(
            "obs:clamp-b",
            "RayTracer.fresnel calls clamp(-1, 1, I.dot(N)) with "
            "reversed arguments, so cosi is always 1",
            author="b", about=("method:RayTracer.fresnel",))
        self.kg.propose_work(
            "work:fix-clamp", "cleanup", "Fix clamp argument order",
            entity_id="method:RayTracer.fresnel", status="ready",
            justified_by=("obs:clamp-a", "obs:clamp-b"))

        class MaterialityJudge(kgmod.StubJudge):
            def classify(self, a, b, kind="observation"):
                if kind == "observation" and "clamp" in a and "clamp" in b:
                    self.calls += 1
                    return {"verdict": "contradicts", "confidence": 0.8,
                            "blocks_work": False,
                            "reason": "same defect, derived value disputed",
                            "raw": "{}", "latency_s": 0.0,
                            "parse_failure": False}
                return super().classify(a, b, kind=kind)

        kgmod.Sweep(self.kg, MaterialityJudge(), floor=0.0).run()
        edges = self.kg.list_edges(type_="contradicts")
        self.assertEqual(len(edges), 1)
        self.assertFalse(json.loads(edges[0]["evidence"])["blocks_work"])
        self.assertEqual(self.work("work:fix-clamp")["status"], "ready")

    def test_material_contradiction_still_blocks_work(self):
        self.kg.add_entity("class:PointLight", "class", "PointLight",
                           "unused point light")
        self.kg.observe("obs:remove", "PointLight should be removed",
                        author="a", about=("class:PointLight",))
        self.kg.observe("obs:keep", "PointLight should be kept",
                        author="b", about=("class:PointLight",))
        self.kg.propose_work(
            "work:remove-pointlight", "entity-removal",
            "Remove PointLight", entity_id="class:PointLight",
            status="ready", justified_by=("obs:remove",))

        class MaterialJudge(kgmod.StubJudge):
            def classify(self, a, b, kind="observation"):
                if kind == "observation" and "PointLight" in a:
                    self.calls += 1
                    return {"verdict": "contradicts", "confidence": 0.99,
                            "blocks_work": True,
                            "reason": "opposite recommendations",
                            "raw": "{}", "latency_s": 0.0,
                            "parse_failure": False}
                return super().classify(a, b, kind=kind)

        kgmod.Sweep(self.kg, MaterialJudge(), floor=0.0).run()
        self.assertEqual(
            self.work("work:remove-pointlight")["status"], "blocked")

    def test_miner_contradiction_reason_not_keyword_condition(self):
        self.kg.add_entity("method:RayTracer.fresnel", "method",
                           "RayTracer.fresnel", "Fresnel coefficients")
        self.kg.observe(
            "obs:clamp",
            "RayTracer.fresnel clamp arguments are incorrect",
            author="a", about=("method:RayTracer.fresnel",))
        miner.triage(self.kg, miner.heuristic_triage)

        class DisputeMiner(miner.StubMiner):
            def propose(self, entity, observations):
                return [{"type": "cleanup",
                         "title": "Fix RayTracer.fresnel clamp order",
                         "description": "Same remedy; cosi detail disputed.",
                         "blocked_reason": "observations contradict "
                                           "each other on cosi"}]

        miner.mine(self.kg, DisputeMiner())
        row = self.kg.db.execute(
            "SELECT status,preconditions FROM work_items").fetchone()
        self.assertEqual(row["status"], "proposed")
        self.assertEqual(json.loads(row["preconditions"]), [])

    def test_explicit_current_rename_beats_observation_volume(self):
        self.kg.add_entity(
            "method:Vector3d.getCoordiateByName", "method",
            "Vector3d.getCoordiateByName", "Coordinate lookup")
        self.kg.add_entity(
            "method:Vector3d.getCoordinateByName", "method",
            "Vector3d.getCoordinateByName",
            "Coordinate lookup by name after rename")
        for i in range(3):
            self.kg.observe(
                f"obs:old-{i}",
                "Vector3d.getCoordiateByName is called in hot paths",
                author="a",
                about=("method:Vector3d.getCoordiateByName",),
                created_at="2026-12-29T12:00:00+00:00")
        self.kg.observe(
            "obs:new",
            "Vector3d.getCoordinateByName is the renamed lookup",
            author="b", about=("method:Vector3d.getCoordinateByName",),
            created_at="2026-12-29T12:00:00+00:00")

        class DupJudge(kgmod.StubJudge):
            def classify(self, a, b, kind="observation"):
                if kind == "entity":
                    self.calls += 1
                    return {"verdict": "duplicate", "confidence": 0.95,
                            "reason": "rename", "raw": "{}",
                            "latency_s": 0.0, "parse_failure": False}
                return super().classify(a, b, kind=kind)

        kgmod.Sweep(self.kg, DupJudge(), floor=0.0,
                    entity_floor=0.0).run()
        self.assertEqual(
            self.kg.canonical_entity_id(
                "method:Vector3d.getCoordiateByName"),
            "method:Vector3d.getCoordinateByName")

    def test_qualified_unqualified_entity_alias_merges(self):
        self.kg.add_entity("field:legacy_status_code", "field",
                           "legacy_status_code", "deprecated status")
        self.kg.add_entity("field:orders.legacy_status_code", "field",
                           "orders.legacy_status_code",
                           "deprecated orders status")
        self.kg.observe("obs:a", "legacy_status_code is deprecated",
                        author="a", about=("field:legacy_status_code",))
        self.kg.observe("obs:b", "orders.legacy_status_code is deprecated",
                        author="b",
                        about=("field:orders.legacy_status_code",))

        class DupJudge(kgmod.StubJudge):
            def classify(self, a, b, kind="observation"):
                if kind == "entity":
                    self.calls += 1
                    return {"verdict": "duplicate", "confidence": 0.9,
                            "reason": "qualified alias", "raw": "{}",
                            "latency_s": 0.0, "parse_failure": False}
                return super().classify(a, b, kind=kind)

        kgmod.Sweep(self.kg, DupJudge(), floor=0.0,
                    entity_floor=0.0).run()
        self.assertEqual(
            self.kg.canonical_entity_id("field:legacy_status_code"),
            self.kg.canonical_entity_id(
                "field:orders.legacy_status_code"))

    def test_differently_qualified_entities_do_not_merge(self):
        a = {"name": "orders.status", "description": "order status"}
        b = {"name": "users.status", "description": "user status"}
        self.assertFalse(kgmod._entity_alias_plausible(a, b))

    def test_removal_contradiction_does_not_block_migration(self):
        self.kg.add_entity("field:orders.legacy_status_code", "field",
                           "orders.legacy_status_code", "deprecated")
        self.kg.observe("obs:remove",
                        "orders.legacy_status_code should be removed",
                        author="a",
                        about=("field:orders.legacy_status_code",))
        self.kg.observe("obs:keep",
                        "orders.legacy_status_code must be kept",
                        author="b",
                        about=("field:orders.legacy_status_code",))
        self.kg.propose_work(
            "work:remove-field", "field-removal", "Remove field",
            entity_id="field:orders.legacy_status_code", status="ready",
            justified_by=("obs:remove", "obs:keep"))
        self.kg.propose_work(
            "work:migrate-reader", "migration", "Migrate reader",
            entity_id="field:orders.legacy_status_code", status="ready",
            justified_by=("obs:remove", "obs:keep"))

        class MaterialJudge(kgmod.StubJudge):
            def classify(self, a, b, kind="observation"):
                if kind == "observation":
                    self.calls += 1
                    return {"verdict": "contradicts", "confidence": 0.99,
                            "blocks_work": True,
                            "reason": "opposite recommendations",
                            "raw": "{}", "latency_s": 0.0,
                            "parse_failure": False}
                return super().classify(a, b, kind=kind)

        kgmod.Sweep(self.kg, MaterialJudge(), floor=0.0).run()
        self.assertEqual(self.work("work:remove-field")["status"],
                         "blocked")
        self.assertEqual(self.work("work:migrate-reader")["status"],
                         "ready")


if __name__ == "__main__":
    unittest.main(verbosity=2)
