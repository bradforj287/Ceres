#!/usr/bin/env python3
"""Comprehensive test suite for the knowledge-graph PoC.

One command:  python3 poc/tests/test_suite.py
Uses hash embedder + stub judge/miner (deterministic, no a local model, no
model downloads). The a local model end-to-end integration test is
poc/scripts/run-all.py on a local machine. demo.py remains alongside.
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
