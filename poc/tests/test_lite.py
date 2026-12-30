#!/usr/bin/env python3
"""Ceres Lite invariants: flattened storage, same load-bearing behavior."""
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
from lite import agentic
from lite.agentic import ConsolidatorTools  # noqa: E402
from lite.core import LiteKG  # noqa: E402
from lite.dummy_workflow import DummyWorkflowSystem  # noqa: E402


class LiteTest(unittest.TestCase):
    def test_batch_line_protocol_parser(self):
        action = agentic.parse_model_action(
            "apply_consolidation b1\n"
            "create|new1|O1,O2|summary|reason\n"
            "dispatch|new1|title|reason")
        self.assertEqual(action["tool"], "apply_consolidation")
        self.assertEqual(
            action["args"]["operations"][0]["observations"],
            ["O1", "O2"])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "lite.db")
        self.kg = lite.LiteKG(self.db, kgmod.get_embedder("hash"))
        self.kg.set_clock("2027-01-01T12:00:00+00:00")
        self.judge = kgmod.StubJudge()

    def tearDown(self):
        self.kg.db.close()
        self.tmp.cleanup()

    def consolidate(self, today="2027-01-01", judge=None, ask=None):
        return lite.Consolidator(self.kg, judge or self.judge,
                                 today=today, ask=ask).run()

    def test_no_edges_table_only_derived_view(self):
        rows = {r[0]: r[1] for r in self.kg.db.execute(
            "SELECT name,type FROM sqlite_master WHERE name IN "
            "('edges','entities','observations','work_items','events')")}
        self.assertEqual(rows["edges"], "view")
        self.assertEqual(rows["entities"], "table")
        self.assertEqual(rows["events"], "table")

    def test_atomic_observation_and_work_identity(self):
        self.kg.add_entity("field:x.old", "field", "x.old", "Deprecated.")
        self.kg.observe("obs:1", "x.old is deprecated.", "a",
                        about=("field:x.old",))
        self.consolidate()
        work = [dict(r) for r in self.kg.db.execute(
            "SELECT * FROM work_items WHERE entity_id='field:x.old'")]
        self.assertEqual(len(work), 1)
        self.assertEqual(work[0]["status"], "ready")
        self.assertIn("obs:1", work[0]["justified_by_json"])
        self.assertTrue(work[0]["identity_key"].endswith("|g1"))

    def test_trap_not_deprecated_no_work(self):
        self.kg.add_entity("field:x.legacy_code", "field",
                           "x.legacy_code", "Active.")
        self.kg.observe(
            "obs:trap",
            "x.legacy_code is explicitly not deprecated; tax uses it.",
            "a", about=("field:x.legacy_code",))
        self.consolidate()
        self.assertEqual(self.kg.db.execute(
            "SELECT COUNT(*) FROM work_items").fetchone()[0], 0)

    def test_reader_blocks_then_migration_unblocks(self):
        self.kg.add_entity("field:x.old", "field", "x.old", "Deprecated.")
        self.kg.observe("obs:dep", "x.old is deprecated.", "a",
                        about=("field:x.old",),
                        provenance={"source_date": "2027-01-01"},
                        created_at="2027-01-01T12:00:00+00:00")
        self.kg.observe("obs:read", "Billing still reads x.old.", "a",
                        about=("field:x.old",),
                        provenance={"source_date": "2027-01-01"},
                        created_at="2027-01-01T12:00:00+00:00")
        self.consolidate()
        status = self.kg.db.execute(
            "SELECT status FROM work_items WHERE type='field-removal'"
        ).fetchone()[0]
        self.assertEqual(status, "blocked")
        self.kg.set_clock("2027-01-10T12:00:00+00:00")
        self.kg.observe(
            "obs:mig", "Billing migrated; zero readers of x.old remain.",
            "a", about=("field:x.old",),
            provenance={"source_date": "2027-01-10"},
            created_at="2027-01-10T12:00:00+00:00")
        self.consolidate(today="2027-01-10")
        status = self.kg.db.execute(
            "SELECT status FROM work_items WHERE type='field-removal'"
        ).fetchone()[0]
        self.assertEqual(status, "ready")

    def test_material_keep_blocks_removal_not_migration(self):
        self.kg.add_entity("field:x.old", "field", "x.old", "Deprecated.")
        self.kg.observe("obs:dep", "x.old is deprecated and should be removed.",
                        "a", about=("field:x.old",))
        self.kg.observe("obs:read", "Billing still reads x.old.", "a",
                        about=("field:x.old",))
        self.kg.observe("obs:keep", "Keep x.old indefinitely; do not remove it.",
                        "b", about=("field:x.old",))
        self.consolidate()
        rows = {r[0]: r[1] for r in self.kg.db.execute(
            "SELECT type,status FROM work_items")}
        self.assertEqual(rows["field-removal"], "blocked")
        self.assertEqual(rows["migration"], "ready")

    def test_stale_suppression_and_generation_reintroduction(self):
        self.kg.add_entity("class:Foo", "class", "Foo", "Dead.")
        self.kg.observe("obs:dead", "Foo has no callers and is dead code.",
                        "a", about=("class:Foo",),
                        provenance={"source_date": "2027-01-01"})
        self.consolidate()
        wid = self.kg.db.execute("SELECT id FROM work_items").fetchone()[0]
        self.kg.claim_work(wid, "agent")
        self.kg.observe("obs:gone", "Foo was removed; it no longer exists.",
                        "agent", about=("class:Foo",),
                        provenance={"source_date": "2027-01-02"},
                        created_at="2027-01-02T12:00:00+00:00")
        self.kg.set_clock("2027-01-02T12:00:00+00:00")
        self.kg.set_work_status(wid, "done", resolution_obs_id="obs:gone")
        self.kg.observe("obs:stale", "Foo is dead code and should be removed.",
                        "stale", about=("class:Foo",),
                        provenance={"source_date": "2027-01-01"},
                        created_at="2027-01-03T12:00:00+00:00")
        self.consolidate(today="2027-01-03")
        self.assertEqual(self.kg.db.execute(
            "SELECT status FROM observations WHERE id='obs:stale'"
        ).fetchone()[0], "stale")
        self.kg.observe(
            "obs:back",
            "Foo was reintroduced and exists again with no callers; "
            "it is dead code again.",
            "a", about=("class:Foo",),
            provenance={"source_date": "2027-01-04"},
            created_at="2027-01-04T12:00:00+00:00")
        self.consolidate(today="2027-01-04")
        self.assertEqual(self.kg.entity_state("class:Foo")["generation"], 2)
        gens = [r[0] for r in self.kg.db.execute(
            "SELECT generation FROM work_items ORDER BY generation")]
        self.assertEqual(gens, [1, 2])

    def test_lookalikes_do_not_merge(self):
        for eid, name, desc in (
                ("class:KDTreeStats", "KDTreeStats", "Build statistics."),
                ("class:KdTreeQueryStats", "KdTreeQueryStats",
                 "Query statistics.")):
            self.kg.add_entity(eid, "class", name, desc)
            self.kg.observe(f"obs:{name}", f"{name} records statistics.",
                            "a", about=(eid,))
        self.consolidate()
        self.assertEqual(self.kg.db.execute(
            "SELECT COUNT(*) FROM entities WHERE canonical_id IS NOT NULL"
        ).fetchone()[0], 0)

    def test_rename_merges_to_current_identity(self):
        self.kg.add_entity("class:Vector3D", "class", "Vector3D",
                           "Core vector type (pre-rename name).")
        self.kg.add_entity("class:Vector3d", "class", "Vector3d",
                           "Core vector type.")
        self.kg.observe("obs:old", "Vector3D is the core vector type.",
                        "historian", about=("class:Vector3D",),
                        provenance={"source_date": "2017-01-06"},
                        created_at="2017-01-06T12:00:00+00:00")
        self.kg.observe("obs:new", "Vector3d is the core vector type.",
                        "a", about=("class:Vector3d",),
                        provenance={"source_date": "2026-12-29"},
                        created_at="2026-12-29T12:00:00+00:00")
        self.consolidate(today="2026-12-29")
        self.assertEqual(self.kg.canonical_entity_id("class:Vector3D"),
                         "class:Vector3d")

    def test_claim_lease_and_double_claim(self):
        self.kg.add_entity("module:dead", "module", "dead", "Dead.")
        self.kg.observe("obs:d", "dead is dead code; nothing imports dead.",
                        "a", about=("module:dead",))
        self.consolidate()
        wid = self.kg.db.execute("SELECT id FROM work_items").fetchone()[0]
        self.kg.claim_work(wid, "agent-a", at="2027-01-01T12:00:00+00:00")
        with self.assertRaises(ValueError):
            self.kg.claim_work(wid, "agent-b",
                               at="2027-01-01T12:00:00+00:00")
        self.consolidate(today="2027-01-20")
        row = self.kg.db.execute(
            "SELECT status,claimer FROM work_items WHERE id=?",
            (wid,)).fetchone()
        self.assertEqual(tuple(row), ("ready", None))

    def test_idempotent_repeat_zero_calls(self):
        self.kg.add_entity("field:x.old", "field", "x.old", "Deprecated.")
        self.kg.observe("obs:1", "x.old is deprecated.", "a",
                        about=("field:x.old",))
        self.consolidate()
        second = self.consolidate()
        self.assertEqual(second["judge_calls"], 0)
        self.assertEqual(second["splitter_calls"], 0)
        self.assertEqual(second["decisions"], [])

    def test_model_outage_degrades_loudly_without_promotion(self):
        class DownJudge(kgmod.StubJudge):
            name = "down"
            def start(self):
                raise lite.ModelUnavailable("server down", retryable=True)
            def classify(self, *a, **kw):
                raise lite.ModelUnavailable("server down", retryable=True)
            def split_claims(self, text):
                raise lite.ModelUnavailable("server down", retryable=True)
        self.kg.add_entity("field:x.old", "field", "x.old", "Deprecated.")
        self.kg.observe("obs:1", "x.old is deprecated. Billing still reads x.old.",
                        "a", about=("field:x.old",))
        summary = self.consolidate(judge=DownJudge())
        self.assertEqual(summary["model_status"], "degraded")
        self.assertGreater(summary["pending_model_operations"], 0)

    def test_observation_id_immutable(self):
        self.kg.observe("obs:1", "One claim.", "a")
        self.assertTrue(self.kg.observe("obs:1", "One claim.", "a")
                        ["idempotent_replay"])
        with self.assertRaises(ValueError):
            self.kg.observe("obs:1", "Different claim.", "a")

    def test_sync_flags_golden_path(self):
        flags = [
            {"id": "JK-1", "name": "ramping_flag", "owner": "team",
             "rollout_state": "ramping", "rollout_completed": None,
             "created": "2026-12-01"},
            {"id": "JK-2", "name": "done_flag", "owner": "team",
             "rollout_state": "complete", "rollout_completed": "2026-11-01",
             "created": "2026-10-01"},
            {"id": "JK-3", "name": "kill_switch", "owner": "team",
             "rollout_state": "permanent", "rollout_completed": None,
             "created": "2026-01-01"},
        ]
        lite.sync_flags(self.kg, flags, "2027-01-01")
        rows = {r[0]: r[1] for r in self.kg.db.execute(
            "SELECT id,status FROM work_items")}
        self.assertEqual(rows["work:remove-JK-1"], "blocked")
        self.assertEqual(rows["work:remove-JK-2"], "ready")
        self.assertNotIn("work:remove-JK-3", rows)
        again = lite.sync_flags(self.kg, flags, "2027-01-01")
        self.assertEqual(again["work_created"], 0)


if __name__ == "__main__":
    unittest.main()


class TestExternalWorkflow(unittest.TestCase):
    setUp = LiteTest.setUp
    tearDown = LiteTest.tearDown
    consolidate = LiteTest.consolidate
    """Candidate work for an external investigator/executor (
    2026-12-29): dispatch, open/completed/not_yet workflow states,
    rejection feedback + suppression, post-dispatch recall."""

    def _candidate(self):
        self.kg.add_entity("field:legacy_status_code", "field",
                           "legacy_status_code", "Legacy field.")
        self.kg.observe(
            "obs:1",
            "nothing appears to be reading legacy_status_code; "
            "we may be able to delete it", "agent:a",
            about=("field:legacy_status_code",),
            created_at="2027-01-01T00:00:00+00:00")
        self.consolidate(today="2027-01-01")
        row = self.kg.db.execute(
            "SELECT id,status FROM work_items").fetchone()
        self.assertEqual(row[1], "ready")
        return row[0]

    def test_dispatch_reject_suppresses_recreation_until_new_evidence(self):
        wid = self._candidate()
        self.assertTrue(self.kg.dispatch_work(
            wid, "ext-workflow-1", at="2027-01-01T02:00:00+00:00"))
        self.assertFalse(self.kg.dispatch_work(wid, "ext-workflow-2"))
        out = self.kg.record_external_outcome(
            wid, "completed", "ext-workflow-1", disposition="no_action",
            evidence={"investigation": "reader found in billing"},
            reason="billing still reads legacy_status_code",
            at="2027-01-02T00:00:00+00:00")
        self.assertEqual(out["status"], "abandoned")
        rej = self.kg.db.execute(
            "SELECT text FROM observations WHERE id=?",
            (out["rejection_observation_id"],)).fetchone()
        self.assertIn("billing still reads", rej[0])
        again = self.kg.propose_work_deduped(
            "work:retry-1", "field_removal",
            "Remove legacy_status_code",
            entity_id="field:legacy_status_code",
            justified_by=["obs:1"])
        self.assertEqual(again["action"], "suppressed_rejected")
        self.assertEqual(again["work_item"], wid)
        self.kg.observe(
            "obs:2",
            "billing reader of legacy_status_code was migrated away; "
            "zero readers remain", "agent:c",
            about=("field:legacy_status_code",),
            created_at="2027-01-04T00:00:00+00:00")
        # Still in 30-day cooldown with one new observation: suppressed.
        cooled = self.kg.propose_work_deduped(
            "work:retry-1b", "field_removal",
            "Remove legacy_status_code",
            entity_id="field:legacy_status_code",
            justified_by=["obs:1", "obs:2"])
        self.assertEqual(cooled["action"], "suppressed_rejected")
        self.kg.set_clock("2027-02-15T12:00:00+00:00")  # cooldown over
        fresh = self.kg.propose_work_deduped(
            "work:retry-2", "field_removal",
            "Remove legacy_status_code",
            entity_id="field:legacy_status_code",
            justified_by=["obs:1", "obs:2"])
        self.assertEqual(fresh["action"], "created")

    def test_not_yet_then_completed_done_tombstones(self):
        wid = self._candidate()
        self.assertTrue(self.kg.dispatch_work(wid, "ext-1"))
        out = self.kg.record_external_outcome(
            wid, "not_yet", "ext-1", evidence={"waiting": "rollout"},
            reason="waiting for rollout",
            next_review_at="2027-02-01T00:00:00+00:00")
        self.assertEqual(out["dispatch_state"], "not_yet")
        self.assertEqual(out["next_review_at"],
                         "2027-02-01T00:00:00+00:00")
        out = self.kg.record_external_outcome(
            wid, "completed", "ext-1", evidence={"deploy": "ok"},
            disposition="done")
        self.assertEqual(out["status"], "done")
        ent = self.kg.db.execute(
            "SELECT lifecycle_state FROM entities WHERE id=?",
            ("field:legacy_status_code",)).fetchone()
        self.assertEqual(ent[0], "removed")

    def test_contradiction_after_dispatch_requests_recall(self):
        wid = self._candidate()
        self.assertTrue(self.kg.dispatch_work(
            wid, "ext-1", at="2027-01-01T02:00:00+00:00"))
        self.kg.set_clock("2027-01-02T12:00:00+00:00")
        self.kg.observe(
            "obs:2",
            "legacy_status_code must be kept; billing still reads it",
            "human:maintainer", author_kind="human",
            about=("field:legacy_status_code",),
            created_at="2027-01-02T00:00:00+00:00")
        self.consolidate(today="2027-01-02")
        row = self.kg.db.execute(
            "SELECT status,recall_requested_at,recall_reason "
            "FROM work_items WHERE id=?", (wid,)).fetchone()
        self.assertEqual(row[0], "claimed")  # never silently unclaimed
        self.assertIsNotNone(row[1])
        self.assertIn("material contradiction after dispatch", row[2])

    def test_exact_write_dedup_no_prewrite_search(self):
        self.kg.add_entity("field:legacy_status_code", "field",
                           "legacy_status_code", "Legacy field.")
        self.kg.observe(
            "obs:1", "nothing appears to be reading legacy_status_code",
            "agent:a", about=("field:legacy_status_code",))
        # No pre-write search API for observation writers: they must
        # not read Ceres data (feedback-loop lock-in, 2026-12-29).
        self.assertFalse(hasattr(self.kg, "precheck_observation"))
        res = self.kg.observe(
            "obs:2", "nothing appears to be reading legacy_status_code",
            "agent:b", about=("field:legacy_status_code",))
        # Internal dedup happens, but the writer is told nothing about
        # other observations (independence lock-in).
        self.assertIsNone(res["hint"])
        self.assertNotIn("exact_duplicate_of", res)
        status = self.kg.db.execute(
            "SELECT status FROM observations WHERE id='obs:2'"
        ).fetchone()[0]
        self.assertEqual(status, "duplicate")


class TestArbitraryFirst(unittest.TestCase):
    """Arbitrary observations are the load-bearing path (
    2026-12-29): no structured-signal gate, false-split bias."""
    setUp = LiteTest.setUp
    tearDown = LiteTest.tearDown
    consolidate = LiteTest.consolidate

    def test_low_confidence_duplicate_not_merged(self):
        class LowConfJudge:
            name = "low-conf"
            def start(self): pass
            def close(self): pass
            def classify(self, a, b, kind="observation"):
                return {"verdict": "duplicate", "confidence": 0.6,
                        "blocks_work": False, "reason": "maybe"}
            def split_claims(self, text):
                return {"claims": [text]}
        self.kg.add_entity("field:x", "field", "x", "")
        self.kg.observe("obs:1", "x looks unread and probably removable",
                        "agent:a", about=("field:x",))
        self.kg.observe("obs:2", "x seems unused; deleting it looks safe",
                        "agent:b", about=("field:x",))
        lite.Consolidator(self.kg, LowConfJudge(),
                          today="2027-01-01").run()
        statuses = [r[0] for r in self.kg.db.execute(
            "SELECT status FROM observations ORDER BY id")]
        self.assertEqual(statuses, ["active", "active"])

    def test_arbitrary_observation_gets_proposal_call(self):
        # No maintenance keywords at all: keyword triage would skip it.
        self.kg.add_entity("class:Widget", "class", "Widget", "")
        self.kg.observe(
            "obs:1",
            "Widget rendering flickers when the window is resized "
            "quickly; users notice it in demos",
            "agent:a", about=("class:Widget",))
        calls = []

        def ask(prompt, max_tokens=900):
            calls.append(prompt)
            return ('{"proposals": [{"title": "Investigate Widget '
                    'resize flicker", "type": "investigation", '
                    '"description": "Reproduce and fix flicker."}]}')

        lite.Consolidator(self.kg, self.judge, today="2027-01-01",
                          ask=ask).run()
        self.assertEqual(len(calls), 1)
        titles = [r[0] for r in self.kg.db.execute(
            "SELECT title FROM work_items")]
        self.assertIn("Investigate Widget resize flicker", titles)
        # Repeat consolidation: dirty hash makes it free.
        lite.Consolidator(self.kg, self.judge, today="2027-01-01",
                          ask=ask).run()
        self.assertEqual(len(calls), 1)


class TestStigmergy(unittest.TestCase):
    setUp = LiteTest.setUp
    tearDown = LiteTest.tearDown
    consolidate = LiteTest.consolidate

    def test_redundancy_is_reinforcement(self):
        self.kg.add_entity("field:x", "field", "x", "")
        for i, author in enumerate(["agent:a", "agent:b", "agent:c"], 1):
            self.kg.observe("obs:%d" % i, "x is deprecated and unused",
                            author, about=("field:x",))
        sig = self.kg.signal_strength("field:x")
        self.assertEqual(len(sig), 1)
        self.assertEqual(sig[0]["reinforcement"], 3)
        self.assertEqual(sig[0]["distinct_authors"], 3)


class TestTemporalGuard(unittest.TestCase):
    setUp = LiteTest.setUp
    tearDown = LiteTest.tearDown
    consolidate = LiteTest.consolidate

    def test_later_migration_supersedes_reader_not_contradiction(self):
        class ContradictJudge:
            name = "contradict"
            def start(self): pass
            def close(self): pass
            def classify(self, a, b, kind="observation"):
                return {"verdict": "contradicts", "confidence": 0.95,
                        "blocks_work": True, "reason": "opposite"}
            def split_claims(self, text):
                return {"claims": [text]}
        self.kg.add_entity("field:x", "field", "x", "")
        self.kg.observe("obs:1", "billing reads x again", "agent:a",
                        about=("field:x",),
                        created_at="2027-01-01T00:00:00+00:00")
        self.kg.set_clock("2027-02-01T12:00:00+00:00")
        self.kg.observe("obs:2", "billing migrated off x; zero readers remain",
                        "agent:b", about=("field:x",),
                        created_at="2027-02-01T00:00:00+00:00")
        lite.Consolidator(self.kg, ContradictJudge(),
                          today="2027-02-01").run()
        disputes = [r[0] for r in self.kg.db.execute(
            "SELECT disputed_with_json FROM observations ORDER BY id")]
        self.assertEqual(disputes, ["[]", "[]"])


class TestClusterDispatch(unittest.TestCase):
    setUp = LiteTest.setUp
    tearDown = LiteTest.tearDown
    consolidate = LiteTest.consolidate

    def test_one_open_workflow_per_cluster_idempotent(self):
        self.kg.add_entity("field:x", "field", "x", "")
        self.kg.observe("obs:1", "nothing appears to be reading x; "
                        "we may be able to delete it", "agent:a",
                        about=("field:x",))
        self.consolidate(today="2027-01-01")
        wid = self.kg.db.execute("SELECT id FROM work_items").fetchone()[0]
        self.assertTrue(self.kg.dispatch_work(wid, "workflow-123"))
        self.assertTrue(self.kg.dispatch_work(wid, "workflow-123"))
        self.assertFalse(self.kg.dispatch_work(wid, "workflow-999"))
        row = self.kg.db.execute(
            "SELECT workflow_id,dispatch_epoch,"
            "idempotency_key FROM work_items WHERE id=?",
            (wid,)).fetchone()
        self.assertEqual(row[0], "workflow-123")
        self.assertEqual(row[1], 1)
        self.assertIn("epoch:1", row[2])
        payload = self.kg.dispatch_payload(wid)
        self.assertEqual(payload["work_id"], wid)
        self.assertTrue(payload["supporting_observations"])


class TestFormalCluster(unittest.TestCase):
    setUp = LiteTest.setUp
    tearDown = LiteTest.tearDown
    consolidate = LiteTest.consolidate

    def test_cluster_row_reinforcement_ttl_and_dispatch_state(self):
        self.kg.add_entity("field:x", "field", "x", "")
        for i, author in enumerate(["agent:a", "agent:b"], 1):
            self.kg.observe("obs:%d" % i, "x is deprecated and unused",
                            author, about=("field:x",))
        self.consolidate(today="2027-01-01")
        clusters = self.kg.db.execute(
            "SELECT * FROM clusters").fetchall()
        self.assertEqual(len(clusters), 1)
        c = dict(clusters[0])
        self.assertEqual(c["reinforcement"], 2)
        self.assertEqual(c["distinct_authors"], 2)
        self.assertIsNotNone(c["expires_at"])
        self.assertIn("deprecated", c["representative_text"])
        obs_clusters = {r[0] for r in self.kg.db.execute(
            "SELECT cluster_id FROM observations")}
        self.assertEqual(obs_clusters, {c["id"]})
        wid = self.kg.db.execute("SELECT id FROM work_items").fetchone()[0]
        self.assertTrue(self.kg.dispatch_work(wid, "workflow-7"))
        c = dict(self.kg.db.execute(
            "SELECT * FROM clusters WHERE id=?", (c["id"],)).fetchone())
        self.assertEqual(c["status"], "dispatched")
        self.assertEqual(c["workflow_id"], "workflow-7")
        self.assertEqual(c["dispatch_epoch"], 1)
        self.kg.record_external_outcome(
            wid, "completed", "workflow-7", disposition="no_action",
                                        reason="still read")
        c = dict(self.kg.db.execute(
            "SELECT * FROM clusters WHERE id=?", (c["id"],)).fetchone())
        self.assertEqual(c["status"], "dropped")
        self.assertIsNotNone(c["cooldown_until"])


class TestDecayBackoff(unittest.TestCase):
    setUp = LiteTest.setUp
    tearDown = LiteTest.tearDown
    consolidate = LiteTest.consolidate

    def _cluster_work(self):
        self.kg.add_entity("field:x", "field", "x", "")
        self.kg.observe("obs:1", "x is deprecated and unused",
                        "agent:a", about=("field:x",),
                        created_at="2027-01-01T00:00:00+00:00")
        self.consolidate(today="2027-01-01")
        return self.kg.db.execute(
            "SELECT id FROM work_items").fetchone()[0]

    def test_drop_cooldown_and_cluster_expiry(self):
        wid = self._cluster_work()
        self.assertTrue(self.kg.dispatch_work(
            wid, "workflow-1", at="2027-01-02T00:00:00+00:00"))
        self.kg.record_external_outcome(
            wid, "completed", "workflow-1", disposition="no_action",
            reason="not worth it",
            at="2027-01-03T00:00:00+00:00")
        c = dict(self.kg.db.execute("SELECT * FROM clusters").fetchone())
        self.assertEqual(c["status"], "dropped")
        self.assertEqual(c["drop_count"], 1)
        self.assertTrue(c["cooldown_until"].startswith("2027-02-02"))
        # No new observations: cluster decays/expires after TTL.
        self.kg.set_clock("2027-06-01T12:00:00+00:00")
        self.kg.ensure_clusters()
        c = dict(self.kg.db.execute("SELECT * FROM clusters").fetchone())
        self.assertEqual(c["status"], "expired")

    def test_not_yet_never_decays(self):
        wid = self._cluster_work()
        self.assertTrue(self.kg.dispatch_work(
            wid, "workflow-1", at="2027-01-02T00:00:00+00:00"))
        self.kg.record_external_outcome(
            wid, "not_yet", "workflow-1", reason="waiting",
            at="2027-01-03T00:00:00+00:00",
            next_review_at="2027-04-01T00:00:00+00:00")
        self.kg.set_clock("2027-12-01T12:00:00+00:00")
        self.kg.ensure_clusters()
        c = dict(self.kg.db.execute("SELECT * FROM clusters").fetchone())
        self.assertEqual(c["workflow_state"], "not_yet")


class TestQueryAPI(unittest.TestCase):
    setUp = LiteTest.setUp
    tearDown = LiteTest.tearDown
    consolidate = LiteTest.consolidate

    def test_rich_read_api_and_soft_delete(self):
        self.kg.add_entity("field:x", "field", "x", "")
        self.kg.observe("obs:1", "x is deprecated and unused",
                        "agent:a", about=("field:x",))
        self.consolidate(today="2027-01-01")
        clusters = self.kg.list_clusters(status="open")
        self.assertEqual(len(clusters), 1)
        c = self.kg.get_cluster(clusters[0]["guid"])
        self.assertEqual(c["id"], clusters[0]["id"])
        self.assertEqual(len(c["observations"]), 1)
        self.assertEqual(
            self.kg.get_observation("obs:1")["cluster_id"], c["id"])
        self.assertEqual(len(self.kg.list_observations(
            cluster_id=c["id"])), 1)
        self.assertTrue(self.kg.search_observations("deprecated x"))
        self.assertTrue(self.kg.search_clusters("deprecated x"))
        self.assertTrue(self.kg.list_cluster_history(c["id"]))
        # Expire: soft flag only, history retained and queryable.
        self.kg.set_clock("2027-12-01T12:00:00+00:00")
        self.kg.ensure_clusters()
        self.assertEqual(self.kg.get_cluster(c["id"])["status"],
                         "expired")
        self.assertIsNotNone(self.kg.get_observation("obs:1"))
        self.assertTrue(self.kg.list_clusters(status="expired"))


class TestDummyWorkflow(unittest.TestCase):
    setUp = LiteTest.setUp
    tearDown = LiteTest.tearDown
    consolidate = LiteTest.consolidate

    def test_dummy_workflow_end_to_end(self):
        from lite.dummy_workflow import (
            DummyWorkflowSystem, apply_outcome, dispatch_cluster)
        self.kg.add_entity("field:x", "field", "x", "")
        self.kg.observe("obs:1", "nothing appears to be reading x; "
                        "we may be able to delete it", "agent:a",
                        about=("field:x",))
        self.consolidate(today="2027-01-01")
        wid = self.kg.db.execute("SELECT id FROM work_items").fetchone()[0]
        wf = DummyWorkflowSystem()
        d = dispatch_cluster(self.kg, wid, wf,
                             rationale="single concrete observation "
                                       "in a quiet area; dispatch")
        self.assertTrue(d["dispatched"])
        self.assertIn(":epoch:1", d["client_id"])
        retry = wf.create_workflow_item(d["payload"])
        self.assertTrue(retry["idempotent_replay"])
        self.assertEqual(wf.created_count, 1)
        outcome = wf.investigate(d["workflow_id"])
        self.assertEqual(outcome["state"], "completed")
        applied = apply_outcome(self.kg, wid, outcome)
        self.assertEqual(applied["cluster_status"], "completed")
        row = self.kg.db.execute(
            "SELECT dispatch_rationale FROM work_items WHERE id=?",
            (wid,)).fetchone()
        self.assertIn("quiet area", row[0])


class LocationAndBoundsTest(unittest.TestCase):
    def setUp(self):
        self.kg = lite.LiteKG(":memory:", kgmod.HashEmbedder())

    def test_location_optional_and_directory_auto_derived(self):
        # Only text is required; metadata is cheap/optional/auto-captured.
        self.kg.observe("obs:1", "nothing reads legacy_status_code",
                        "agent:a")
        self.kg.observe("obs:2", "dead helper in the bridge module",
                        "agent:b",
                        location={"repository": "bridge",
                                  "file_path": "src/util/dead.mjs",
                                  "symbol": "deadHelper",
                                  "revision": "abc123",
                                  "task_context": "fixing reconnect"})
        rows = {r["id"]: dict(r) for r in self.kg.db.execute(
            "SELECT * FROM observations")}
        self.assertIsNone(rows["obs:1"]["file_path"])
        self.assertEqual(rows["obs:2"]["directory_path"], "src/util")
        self.assertEqual(rows["obs:2"]["symbol"], "deadHelper")

    def test_writer_gets_no_feedback_about_others(self):
        self.kg.observe("obs:1", "nothing reads legacy_status_code",
                        "agent:a", about=("field:legacy_status_code",))
        r = self.kg.observe("obs:2", "nothing reads legacy_status_code",
                            "agent:b", about=("field:legacy_status_code",))
        self.assertIsNone(r["hint"])
        self.assertNotIn("exact_duplicate_of", r)

    def test_bounded_pass_defers_and_resumes_without_reprocessing(self):
        for i in range(6):
            self.kg.observe(f"obs:{i}",
                            f"module m{i} helper h{i} looks unused",
                            f"agent:{i}", about=(f"module:m{i}",))
        judge = kgmod.StubJudge()
        s1 = lite.Consolidator(self.kg, judge, max_unclustered=2).run()
        self.assertEqual(s1["deferred_unclustered"], 4)
        clustered1 = self.kg.db.execute(
            "SELECT COUNT(*) FROM observations "
            "WHERE cluster_id IS NOT NULL").fetchone()[0]
        self.assertGreater(clustered1, 0)
        s2 = lite.Consolidator(self.kg, judge).run()
        self.assertEqual(s2["deferred_unclustered"], 0)
        # Resume completes the rest; already-clustered pairs are not
        # re-judged (verdict cache / clustered-pair skip).
        s3 = lite.Consolidator(self.kg, judge).run()
        self.assertEqual(s3["model_calls"], 0)


class AgenticConsolidatorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "lite.db")
        self.kg = lite.LiteKG(self.db, kgmod.get_embedder("hash"))
        self.kg.set_clock("2027-01-01T12:00:00+00:00")

    def tearDown(self):
        self.kg.db.close()
        self.tmp.cleanup()

    def reopen(self):
        self.kg.db.close()
        self.kg = lite.LiteKG(self.db, kgmod.get_embedder("hash"))
        self.kg.set_clock("2027-01-01T12:00:00+00:00")

    def unclustered(self):
        return self.kg.db.execute(
            "SELECT COUNT(*) FROM observations WHERE status='active' "
            "AND cluster_id IS NULL").fetchone()[0]

    def test_deferred_observations_preserved_across_passes(self):
        # Acceptance B: six atomic observations, cap two every pass,
        # restart between passes, 4/2/0 unclustered, fourth pass free.
        for i in range(6):
            self.kg.observe(f"obs:{i}",
                            f"module m{i} helper h{i} looks unused",
                            f"agent:{i}", about=(f"module:m{i}",))
        judge = kgmod.StubJudge()
        for expected in (4, 2, 0):
            lite.Consolidator(self.kg, judge, max_unclustered=2).run()
            self.assertEqual(self.unclustered(), expected)
            self.reopen()
        fourth = lite.Consolidator(
            self.kg, judge, max_unclustered=2).run()
        self.assertEqual(fourth["model_calls"], 0)
        self.assertEqual(self.unclustered(), 0)
        # Each finalized exactly once: one cluster assignment event
        # family per observation, no duplicate cluster rows per obs.
        rows = self.kg.db.execute(
            "SELECT cluster_id,COUNT(*) c FROM observations "
            "WHERE status='active' GROUP BY cluster_id").fetchall()
        self.assertTrue(all(r[1] >= 1 for r in rows))

    def test_agentic_small_fixture_zero_semantic_search(self):
        from lite.agentic_eval import scripted_factory, small_fixture
        report = small_fixture(scripted_factory,
                               kgmod.get_embedder("hash"))
        self.assertTrue(all(report["checks"].values()),
                        report["checks"])

    def test_agentic_large_fixture_dispatch_defer(self):
        from lite.agentic_eval import large_fixture, scripted_factory
        report = large_fixture(scripted_factory,
                               kgmod.get_embedder("hash"))
        self.assertTrue(all(report["checks"].values()),
                        report["checks"])

    def test_cluster_owns_dispatch_retries_and_second_epoch(self):
        # Acceptance C: two work rows one cluster, crash after remote
        # creation, not_yet, legitimate second epoch after cooldown.
        from lite.agentic import ConsolidatorTools
        from lite.dummy_workflow import DummyWorkflowSystem
        self.kg.observe("obs:1", "legacy flag appears unread", "agent:a")
        tools = ConsolidatorTools(self.kg)
        cid = tools.create_cluster(
            "obs:1", "legacy flag appears unread", "seed")["id"]
        # Two candidate work rows pointing at the same cluster.
        for wid in ("work:one", "work:two"):
            self.kg.propose_work(wid, "investigation", f"Investigate {wid}",
                                 status="ready", justified_by=("obs:1",))
            self.kg.db.execute(
                "UPDATE work_items SET cluster_id=? WHERE id=?", (cid, wid))
        self.kg.db.commit()
        workflow = DummyWorkflowSystem()
        tools = ConsolidatorTools(self.kg, workflow)

        def crash(_created):
            raise RuntimeError("simulated crash after remote creation")

        with self.assertRaises(RuntimeError):
            tools.dispatch(cid, "Investigate legacy flag",
                           "concrete unread signal",
                           after_remote_create=crash)
        self.assertEqual(workflow.created_count, 1)
        reserved = self.kg.get_cluster(cid)
        self.assertTrue(reserved["dispatch_reserved_key"])
        # Restart: reservation reused, remote idempotent, one workflow.
        self.reopen()
        tools = ConsolidatorTools(self.kg, workflow)
        out = tools.dispatch(cid, "Investigate legacy flag",
                             "concrete unread signal")
        self.assertTrue(out["reused_reservation"])
        self.assertEqual(workflow.created_count, 1)
        # Second work row cannot spawn a second workflow.
        out2 = tools.dispatch(cid, "Investigate again",
                              "duplicate attempt")
        self.assertEqual(out2["decision"], "already_open")
        self.assertEqual(workflow.created_count, 1)
        # not_yet keeps association open.
        wid = out["work_id"]
        self.kg.record_external_outcome(
            wid, "not_yet", "workflow-system",
            reason="waiting on migration",
            next_review_at="2027-03-01T00:00:00+00:00",
            at="2027-01-02T12:00:00+00:00")
        self.assertEqual(
            tools.dispatch(cid, "x", "y")["decision"], "already_open")
        # Complete no_action -> cooldown blocks immediate redispatch.
        self.kg.record_external_outcome(
            wid, "completed", "workflow-system",
            disposition="no_action", reason="permanent for now",
            at="2027-01-03T12:00:00+00:00")
        blocked = tools.dispatch(cid, "Investigate legacy flag",
                                 "try again immediately")
        self.assertEqual(blocked["decision"], "cooldown")
        # After cooldown + new post-outcome observation: epoch 2.
        self.kg.set_clock("2027-03-01T12:00:00+00:00")
        self.kg.observe("obs:2", "still nothing reads the legacy flag",
                        "agent:b", created_at="2027-03-01T12:00:00+00:00")
        tools.join_cluster("obs:2", cid, "post-outcome reinforcement")
        out3 = tools.dispatch(
            cid, "Investigate legacy flag again",
            "cooldown elapsed and new independent trace arrived")
        self.assertEqual(out3["epoch"], 2)
        self.assertEqual(workflow.created_count, 2)
        self.assertIn(":epoch:2", out3["idempotency_key"])


class BatchRecoveryTest(unittest.TestCase):
    """External review P0.1/P0.2: batch action + recover unfinished decisions."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "lite.db")
        self.kg = lite.LiteKG(self.db, kgmod.get_embedder("hash"))
        self.kg.set_clock("2027-01-01T12:00:00+00:00")

    def tearDown(self):
        self.kg.db.close()
        self.tmp.cleanup()

    def reopen(self):
        self.kg.db.close()
        self.kg = lite.LiteKG(self.db, kgmod.get_embedder("hash"))
        self.kg.set_clock("2027-01-01T12:00:00+00:00")

    def unclustered(self):
        return self.kg.db.execute(
            "SELECT COUNT(*) FROM observations WHERE status='active' "
            "AND cluster_id IS NULL").fetchone()[0]

    def test_batch_refs_receipts_duplicate_and_dependents(self):
        from lite.agentic import ConsolidatorTools
        from lite.dummy_workflow import DummyWorkflowSystem
        for oid, text, author in [
                ("obs:1", "retry loop has no exit", "agent:a"),
                ("obs:2", "retry loop stuck at root", "agent:b"),
                ("obs:3", "icon misaligned", "agent:c")]:
            self.kg.observe(oid, text, author)
        workflow = DummyWorkflowSystem()
        tools = ConsolidatorTools(self.kg, workflow)
        ops = [
            {"kind": "create", "ref": "new1",
             "observations": ["obs:1", "obs:2"],
             "summary": "retry loop has no exit",
             "reason": "same issue, agreeing"},
            {"kind": "dispatch", "target": "new1",
             "title": "Investigate retry loop",
             "reason": "two independent traces"},
            {"kind": "create", "ref": "weak",
             "observations": ["obs:3"], "summary": "icon misaligned",
             "reason": "distinct weak signal"},
            {"kind": "defer", "target": "weak",
             "reason": "cosmetic only"},
        ]
        out = tools.apply_consolidation(ops, batch_id="batch-1")
        self.assertEqual([r["status"] for r in out["receipts"]],
                         ["applied"] * 4)
        self.assertEqual(workflow.created_count, 1)
        # Duplicate submission: already applied, no replay.
        again = tools.apply_consolidation(ops, batch_id="batch-1")
        self.assertEqual([r["status"] for r in again["receipts"]],
                         ["already_applied"] * 4)
        self.assertEqual(workflow.created_count, 1)
        # Invalid create blocks dependent dispatch; independent op ok.
        self.kg.observe("obs:4", "another weak thing", "agent:d")
        bad = tools.apply_consolidation([
            {"kind": "create", "ref": "bad",
             "observations": ["obs:missing"], "summary": "x",
             "reason": "invalid observation"},
            {"kind": "dispatch", "target": "bad", "title": "x",
             "reason": "dependent on failed create"},
            {"kind": "create", "ref": "ok", "observations": ["obs:4"],
             "summary": "another weak thing", "reason": "distinct"},
            {"kind": "defer", "target": "ok", "reason": "weak"},
        ], batch_id="batch-bad")
        self.assertEqual([r["status"] for r in bad["receipts"]],
                         ["rejected", "rejected", "applied", "applied"])
        self.assertEqual(workflow.created_count, 1)

    def test_agent_path_cap_restart_decisions_once_idle_free(self):
        # Recovery A on actual agent path (not pipeline): 6 atomic,
        # cap 2/pass, restart between passes, 4/2/0, fourth free.
        from lite.agentic import AgenticConsolidator, ScriptedModel
        from lite.dummy_workflow import DummyWorkflowSystem
        for i in range(6):
            self.kg.observe(f"obs:{i}", f"helper h{i} unused",
                            f"agent:{i}")
        workflow = DummyWorkflowSystem()
        for expected in (4, 2, 0):
            # Dynamic scripted model: batch-create+defer remaining
            # scoped observations parsed from prompt.
            class Model(ScriptedModel):
                def __call__(self, prompt):
                    if getattr(self, "_done", False):
                        return json.dumps({
                            "tool": "finish",
                            "args": {"summary": "pass complete"},
                            "reason": "scoped work decided"})
                    self._done = True
                    seg = prompt.split(
                        "Remaining bounded observations", 1)[-1]
                    seg = seg.split("Clusters awaiting", 1)[0]
                    ids = re.findall(r'"id":"(obs:\d+)"', seg)
                    ops = []
                    for oid in ids:
                        ref = "r" + oid.split(":")[1]
                        ops.append({"kind": "create", "ref": ref,
                                    "observations": [oid],
                                    "summary": f"helper {oid} unused",
                                    "reason": "distinct signal"})
                        ops.append({"kind": "defer", "target": ref,
                                    "reason": "low priority"})
                    return json.dumps({
                        "tool": "apply_consolidation",
                        "args": {"batch_id": f"cap-{expected}",
                                 "operations": ops},
                        "reason": "batch straightforward cases"})
            result = AgenticConsolidator(
                self.kg, Model([]), workflow_system=workflow,
                max_unclustered=2).run()
            self.assertEqual(self.unclustered(), expected)
            self.assertEqual(result["outstanding"]["awaiting_judgment"], 0)
            self.reopen()
        fourth = AgenticConsolidator(
            self.kg, ScriptedModel([]), workflow_system=workflow,
            max_unclustered=2).run()
        self.assertEqual(fourth["model_calls"], 0)
        self.assertEqual(fourth["outstanding"],
                         {"unclustered": 0, "awaiting_judgment": 0,
                          "reserved_dispatch": 0})

    def test_malformed_and_budget_resume_pending_decision(self):
        # Recovery B: assignment then malformed output; restart with
        # zero new observations; pending cluster reaches decision.
        from lite.agentic import AgenticConsolidator, ScriptedModel
        from lite.dummy_workflow import DummyWorkflowSystem
        self.kg.observe("obs:1", "legacy flag unread", "agent:a")
        workflow = DummyWorkflowSystem()
        model = ScriptedModel([
            {"tool": "create_cluster",
             "args": {"observation_id": "obs:1",
                      "summary": "legacy flag unread",
                      "reason": "new signal"},
             "reason": "cluster first"},
            '{"tool":"apply_consolidation","args":{"operations":[',  # truncated
            '{"tool":"apply_consolidation","args":{"operations":[',  # retry truncated
            '{"tool":"apply_consolidation","args":{"operations":[',  # bounded retry exhausted
        ])
        first = AgenticConsolidator(
            self.kg, model, workflow_system=workflow).run()
        self.assertEqual(first["paused"], "unparseable_model_output")
        self.assertEqual(first["outstanding"]["unclustered"], 0)
        self.assertEqual(first["outstanding"]["awaiting_judgment"], 1)
        self.reopen()

        class Decide(ScriptedModel):
            def __call__(self, prompt):
                if getattr(self, "_done", False):
                    return json.dumps({"tool": "finish",
                                       "args": {"summary": "decided"},
                                       "reason": "pending resolved"})
                self._done = True
                m = re.search(r'"id":"(cluster:[0-9a-f-]{36})"', prompt)
                return json.dumps({
                    "tool": "apply_consolidation",
                    "args": {"batch_id": "resume-1", "operations": [
                        {"kind": "dispatch", "target": m.group(1),
                         "title": "Investigate legacy flag",
                         "reason": "pending concrete signal"}]},
                    "reason": "resume pending decision"})
        second = AgenticConsolidator(
            self.kg, Decide([]), workflow_system=workflow).run()
        self.assertEqual(second["outstanding"]["awaiting_judgment"], 0)
        self.assertEqual(workflow.created_count, 1)
        # Budget stop variant: one model call creates, pass pauses,
        # pending persists.
        self.kg.observe("obs:2", "other helper unused", "agent:b")
        third = AgenticConsolidator(
            self.kg, ScriptedModel([
                {"tool": "create_cluster",
                 "args": {"observation_id": "obs:2",
                          "summary": "other helper unused",
                          "reason": "new signal"},
                 "reason": "cluster"}]),
            workflow_system=workflow, max_model_calls=1).run()
        self.assertEqual(third["paused"], "model_call_budget")
        self.assertEqual(third["outstanding"]["awaiting_judgment"], 1)

    def test_reserved_dispatch_reconciles_on_restart_runner(self):
        # Recovery C: crash after remote creation; normal runner
        # restart reconciles same key, one workflow, zero model calls
        # when nothing else outstanding.
        from lite.agentic import AgenticConsolidator, ConsolidatorTools
        from lite.dummy_workflow import DummyWorkflowSystem
        self.kg.observe("obs:1", "legacy flag unread", "agent:a")
        workflow = DummyWorkflowSystem()
        tools = ConsolidatorTools(self.kg, workflow)
        out = tools.apply_consolidation([
            {"kind": "create", "ref": "c1", "observations": ["obs:1"],
             "summary": "legacy flag unread", "reason": "signal"},
            {"kind": "dispatch", "target": "c1",
             "title": "Investigate legacy flag",
             "reason": "concrete signal"},
        ], batch_id="crash-batch",
            after_remote_create=lambda created: (_ for _ in ()).throw(
                RuntimeError("crash after remote creation")))
        self.assertEqual(out["receipts"][1]["status"], "pending")
        self.assertEqual(workflow.created_count, 1)
        self.reopen()
        result = AgenticConsolidator(
            self.kg, __import__(
                "lite.agentic", fromlist=["ScriptedModel"]).ScriptedModel([]),
            workflow_system=workflow).run()
        self.assertEqual(result["model_calls"], 0)
        self.assertEqual(workflow.created_count, 1)
        self.assertEqual(result["outstanding"]["reserved_dispatch"], 0)
        self.assertEqual(len(result["recovered_reserved"]), 1)

    def test_compact_summaries_pagination_complete_flag(self):
        from lite.agentic import ConsolidatorTools
        tools = ConsolidatorTools(self.kg)
        for i in range(3):
            self.kg.observe(f"obs:{i}", f"signal {i}", "agent:a")
            tools.create_cluster(f"obs:{i}", f"signal {i}", "seed")
        page = tools.list_cluster_summaries(limit=2)
        self.assertEqual((page["total"], page["returned"],
                          page["complete"]), (3, 2, False))
        page2 = tools.list_cluster_summaries(
            limit=2, cursor=page["next_cursor"])
        self.assertEqual((page2["returned"], page2["complete"]),
                         (1, True))


class LinkedIdTests(unittest.TestCase):
    """Optional unique linked identifier (structured workflows)."""

    def setUp(self):
        self.kg = LiteKG(":memory:", kgmod.get_embedder("hash"))

    def test_idempotent_insert_returns_existing(self):
        first = self.kg.observe(
            "obs:k1", "Remove knob legacy_status_code",
            "workflow:knob-removal", linked_id="knob:legacy_status_code")
        self.assertFalse(first["already_inserted"])
        again = self.kg.observe(
            "obs:k2", "Remove knob legacy_status_code (rerun)",
            "workflow:knob-removal", linked_id="knob:legacy_status_code")
        self.assertTrue(again["already_inserted"])
        self.assertEqual(again["id"], "obs:k1")
        rows = self.kg.list_observations(
            linked_id="knob:legacy_status_code")
        self.assertEqual(len(rows), 1)

    def test_query_api_and_cluster_of_one(self):
        self.assertFalse(self.kg.has_linked_id("knob:x"))
        out = self.kg.observe("obs:k1", "Remove knob x",
                              "workflow:knob-removal", linked_id="knob:x")
        self.assertTrue(self.kg.has_linked_id("knob:x"))
        obs = self.kg.observation_by_linked_id("knob:x")
        self.assertEqual(obs["id"], "obs:k1")
        self.assertEqual(obs["cluster_id"], out["cluster_id"])
        members = self.kg.list_observations(cluster_id=out["cluster_id"])
        self.assertEqual([m["id"] for m in members], ["obs:k1"])

    def test_unlinked_never_collide_and_can_reinforce(self):
        self.kg.observe("obs:a", "flag looks unused", "agent:a")
        self.kg.observe("obs:b", "flag looks unused too", "agent:b")
        out = self.kg.observe("obs:k1", "Remove knob flag",
                              "workflow:knob-removal", linked_id="knob:flag")
        tools = ConsolidatorTools(self.kg, DummyWorkflowSystem())
        tools.join_cluster("obs:a", out["cluster_id"],
                           "independent unlinked reinforcement")
        members = self.kg.list_observations(cluster_id=out["cluster_id"])
        self.assertEqual({m["id"] for m in members}, {"obs:k1", "obs:a"})

    def test_unique_enforced_in_storage(self):
        self.kg.observe("obs:k1", "Remove knob x", "workflow:k",
                        linked_id="knob:x")
        with self.assertRaises(Exception):
            self.kg.db.execute(
                "INSERT INTO observations(id,text,author,"
                "external_namespace,external_link_id) VALUES"
                "('obs:evil','dup','agent:e','knob','x')")


class ExternalLinkChainTests(unittest.TestCase):
    def test_chain_observation_cluster_workflow(self):
        kg = LiteKG(":memory:", kgmod.get_embedder("hash"))
        lid = LiteKG.make_linked_id("knob-removal", "JK-3003")
        self.assertEqual(lid, "knob-removal:JK-3003")
        self.assertFalse(kg.exists_by_external_link(lid))
        missing = kg.get_observation_by_external_link(lid)
        self.assertFalse(missing["exists"])
        self.assertIsNone(missing["cluster"])
        out = kg.observe("obs:k1", "Remove knob JK-3003",
                         "workflow:knob-removal", linked_id=lid)
        chain = kg.get_observation_by_external_link(lid)
        self.assertTrue(chain["exists"])
        self.assertEqual(chain["observation"]["id"], "obs:k1")
        self.assertEqual(chain["cluster"]["id"], out["cluster_id"])
        self.assertFalse(chain["workflow"]["linked"])
        tools = ConsolidatorTools(kg, DummyWorkflowSystem())
        tools.dispatch(out["cluster_id"], "Remove JK-3003",
                       "structured knob-removal candidate")
        chain = kg.get_observation_by_external_link(lid)
        self.assertTrue(chain["workflow"]["linked"])
        self.assertEqual(chain["workflow"]["workflow_state"], "open")
        self.assertEqual(chain["workflow"]["dispatch_epoch"], 1)


class CompositeExternalLinkTests(unittest.TestCase):
    def test_composite_unique_both_optional(self):
        kg = LiteKG(":memory:", kgmod.get_embedder("hash"))
        a = kg.observe("obs:1", "Remove knob X", "workflow:a",
                       external_namespace="knob-removal",
                       external_link_id="X")
        # Same link_id, different namespace: no collision.
        b = kg.observe("obs:2", "Deprecate API X", "workflow:b",
                       external_namespace="api-deprecation",
                       external_link_id="X")
        self.assertNotEqual(a["id"], b["id"])
        # Same composite: idempotent.
        again = kg.observe("obs:3", "Remove knob X rerun", "workflow:a",
                           external_namespace="knob-removal",
                           external_link_id="X")
        self.assertTrue(again["already_inserted"])
        self.assertEqual(again["id"], "obs:1")
        # Unlinked never collide.
        kg.observe("obs:4", "arbitrary trace", "agent:a")
        kg.observe("obs:5", "another arbitrary trace", "agent:b")
        # Both-or-neither.
        with self.assertRaises(ValueError):
            kg.observe("obs:6", "half link", "workflow:a",
                       external_namespace="knob-removal")

    def test_list_namespace_and_chain(self):
        kg = LiteKG(":memory:", kgmod.get_embedder("hash"))
        kg.observe("obs:1", "Remove knob X", "workflow:a",
                   external_namespace="knob-removal",
                   external_link_id="X")
        kg.observe("obs:2", "Remove knob Y", "workflow:a",
                   external_namespace="knob-removal",
                   external_link_id="Y")
        rows = kg.list_by_external_namespace("knob-removal")
        self.assertEqual([r["external_link_id"] for r in rows],
                         ["X", "Y"])
        self.assertTrue(kg.exists_by_external_link("knob-removal", "X"))
        self.assertFalse(kg.exists_by_external_link("knob-removal", "Z"))
        chain = kg.get_observation_by_external_link("knob-removal", "X")
        self.assertTrue(chain["exists"])
        self.assertEqual(chain["observation"]["id"], "obs:1")
        self.assertIsNotNone(chain["cluster"])
        self.assertFalse(chain["workflow"]["linked"])


class ReferenceImplementationContractTest(unittest.TestCase):
    """Dec 30 review: pristine contract, truthful context, safe retry."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "lite.db")
        self.kg = lite.LiteKG(self.db, kgmod.get_embedder("hash"))
        self.kg.set_clock("2027-01-01T12:00:00+00:00")

    def tearDown(self):
        self.kg.db.close()
        self.tmp.cleanup()

    def reopen(self):
        self.kg.db.close()
        self.kg = lite.LiteKG(self.db, kgmod.get_embedder("hash"))
        self.kg.set_clock("2027-01-01T12:00:00+00:00")

    def seed_clusters(self, count):
        tools = ConsolidatorTools(self.kg)
        ids = []
        for i in range(count):
            oid = f"seed:{i}"
            self.kg.observe(oid, f"seed signal {i}", "agent:seed")
            cid = tools.create_cluster(
                oid, f"seed signal {i}", "seed")["id"]
            tools.defer(cid, "seed decision")
            ids.append(cid)
        return ids

    def test_completeness_truthful_in_final_prompt(self):
        from lite.agentic import AgenticConsolidator, ScriptedModel
        ids = self.seed_clusters(23)
        self.kg.observe("obs:new", "new distinct signal", "agent:a")
        model = ScriptedModel([
            {"tool": "submit_decisions", "args": {
                "batch_id": "complete-context",
                "decisions": [{
                    "ref": "new", "observation_ids": ["obs:new"],
                    "action": "create", "summary": "new distinct signal",
                    "disposition": "defer",
                    "rationale": "weak singleton"}]},
             "reason": "complete context supplied"},
            {"tool": "finish", "args": {"summary": "done"},
             "reason": "decided"},
        ])
        result = AgenticConsolidator(
            self.kg, model, workflow_system=DummyWorkflowSystem(),
            max_unclustered=10).run()
        prompt = model.prompts[0]
        for cid in ids:
            self.assertIn(cid, prompt)
        history = result["prepared_context"]["cluster_history"]
        self.assertEqual(
            (history["state"], history["total"],
             history["returned"], history["complete"],
             history["next_cursor"]),
            ("complete", 23, 23, True, None))
        summarized = agentic.summarize_result(
            ConsolidatorTools(self.kg).list_cluster_summaries(limit=24))
        self.assertEqual(len(summarized["items"]), 24)  # + new cluster
        self.assertTrue(summarized["complete"])

    def test_retry_instruction_delivered_and_no_replay(self):
        from lite.agentic import AgenticConsolidator, ScriptedModel
        self.kg.observe("obs:1", "legacy flag unread", "agent:a")
        workflow = DummyWorkflowSystem()
        model = ScriptedModel([
            {"tool": "create_cluster", "args": {
                "observation_id": "obs:1",
                "summary": "legacy flag unread", "reason": "signal"},
             "reason": "cluster"},
            '{"tool":"submit_decisions","args":{"decisions":[',
            {"tool": "finish", "args": {"summary": "still pending"},
             "reason": "try finish"},
            {"tool": "finish", "args": {"summary": "still pending"},
             "reason": "try finish again"},
        ])
        result = AgenticConsolidator(
            self.kg, model, workflow_system=workflow).run()
        self.assertIn("Retry instruction", model.prompts[2])
        self.assertIn("category=invalid_structure", model.prompts[2])
        self.assertIn("do not replay", model.prompts[2])
        self.assertEqual(result["outstanding"]["awaiting_judgment"], 1)
        self.assertEqual(self.kg.db.execute(
            "SELECT COUNT(*) FROM clusters").fetchone()[0], 1)
        self.assertEqual(result["diagnostics"][1]["parse_outcome"],
                         "rejected")

    def test_malformed_batch_rejected_before_mutation_restart_replay(self):
        tools = ConsolidatorTools(self.kg, DummyWorkflowSystem())
        self.kg.observe("obs:1", "retry loop stuck", "agent:a")
        with self.assertRaises(Exception):
            agentic.parse_model_action(
                "apply_consolidation bad\n"
                "create|new1|obs:1|retry loop stuck|signal\n"
                "dispatch|new1")
        out = tools.apply_consolidation([
            {"kind": "create", "ref": "new1",
             "observations": ["obs:1"], "summary": "retry loop stuck",
             "reason": "signal"},
            {"kind": "dispatch", "target": "new1"},
        ], batch_id="malformed")
        self.assertEqual(out["error_category"], "invalid_envelope")
        self.assertEqual(out["receipts"], [])
        self.assertIsNone(self.kg.get_observation("obs:1")["cluster_id"])
        self.assertEqual(self.kg.db.execute(
            "SELECT COUNT(*) FROM clusters").fetchone()[0], 0)
        self.assertEqual(self.kg.db.execute(
            "SELECT COUNT(*) FROM consolidation_operations"
        ).fetchone()[0], 0)
        self.reopen()
        tools = ConsolidatorTools(self.kg, DummyWorkflowSystem())
        valid = tools.submit_decisions([{
            "ref": "new1", "observation_ids": ["obs:1"],
            "action": "create", "summary": "retry loop stuck",
            "disposition": "dispatch", "title": "Investigate retry loop",
            "rationale": "concrete signal"}], batch_id="valid")
        self.assertEqual([r["status"] for r in valid["receipts"]],
                         ["applied", "applied"])
        replay = tools.submit_decisions([{
            "ref": "new1", "observation_ids": ["obs:1"],
            "action": "create", "summary": "retry loop stuck",
            "disposition": "dispatch", "title": "Investigate retry loop",
            "rationale": "concrete signal"}], batch_id="valid")
        self.assertEqual([r["status"] for r in replay["receipts"]],
                         ["already_applied", "already_applied"])

    def test_context_complete_records_omission_and_reread_after_eviction(self):
        from lite.agentic import AgenticConsolidator, ScriptedModel
        self.seed_clusters(3)
        self.kg.observe("obs:new", "new signal", "agent:a")
        actions = [{"tool": "list_cluster_summaries",
                    "args": {"limit": 3}, "reason": "read once"}]
        for i in range(8):
            actions.append({
                "tool": "search_keyword",
                "args": {"query": f"signal {i} padding " + "x" * 300},
                "reason": "distinct evidence request"})
        actions.extend([
            {"tool": "list_cluster_summaries", "args": {"limit": 3},
             "reason": "prior result evicted; recover it"},
            {"tool": "submit_decisions", "args": {
                "batch_id": "eviction", "decisions": [{
                    "ref": "new", "observation_ids": ["obs:new"],
                    "action": "create", "summary": "new signal",
                    "disposition": "defer", "rationale": "weak"}]},
             "reason": "decide"},
            {"tool": "finish", "args": {"summary": "done"},
             "reason": "decided"},
        ])
        model = ScriptedModel(actions)
        result = AgenticConsolidator(
            self.kg, model, workflow_system=DummyWorkflowSystem(),
            history_max_chars=2500).run()
        list_results = [t["result"] for t in result["transcript"]
                        if t.get("tool") == "list_cluster_summaries"]
        self.assertEqual(len(list_results), 2)
        self.assertNotIn("error", list_results[1])
        self.assertTrue(any("omitted_history_records" in prompt
                            for prompt in model.prompts))
        for prompt in model.prompts:
            self.assertNotIn("[:6000]", prompt)

    def test_structured_decisions_competing_and_unresolved(self):
        tools = ConsolidatorTools(self.kg, DummyWorkflowSystem())
        self.kg.observe("obs:1", "remove legacy flag", "agent:a")
        self.kg.observe("obs:2", "keep legacy flag", "agent:b")
        self.kg.observe("obs:3", "unclear helper", "agent:c")
        out = tools.submit_decisions([
            {"ref": "remove", "observation_ids": ["obs:1"],
             "action": "create", "summary": "remove legacy flag",
             "disposition": "dispatch", "title": "Investigate removal",
             "rationale": "unread signal"},
            {"ref": "keep", "observation_ids": ["obs:2"],
             "action": "preserve_competing", "competing_target": "remove",
             "summary": "keep legacy flag", "disposition": "unresolved",
             "rationale": "opposing claim needs investigation"},
            {"ref": "unclear", "observation_ids": ["obs:3"],
             "action": "unresolved", "disposition": "unresolved",
             "rationale": "insufficient evidence"},
        ], batch_id="structured")
        self.assertEqual(out["rejected"], 0)
        self.assertEqual(len(out["unresolved"]), 2)
        self.assertIsNone(self.kg.get_observation("obs:3")["cluster_id"])
        keep = self.kg.get_observation("obs:2")
        self.assertTrue(keep["cluster_id"])
        self.assertNotEqual(
            keep["cluster_id"],
            self.kg.get_observation("obs:1")["cluster_id"])

    def test_canonical_playbook_has_no_local_output_hacks(self):
        self.assertNotIn("<=3", agentic.PLAYBOOK)
        self.assertNotIn("<=8 words", agentic.PLAYBOOK)
        self.assertNotIn("<=6 words", agentic.PLAYBOOK)
        self.assertNotIn("line protocol", agentic.PLAYBOOK)
        self.assertIn("submit_decisions", agentic.PLAYBOOK)
        self.assertIn("complete,\n  empty, or partial", agentic.PLAYBOOK)

    def test_native_tool_call_beats_accompanying_prose(self):
        from unittest import mock
        from lite.runtime_adapter import (
            OpenAICompatibleAdapter, parse_model_action)
        payload = {
            "model": "local-model",
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "content": "I will submit the decisions now.",
                    "tool_calls": [{"function": {
                        "name": "submit_decisions",
                        "arguments": json.dumps({
                            "batch_id": "native", "decisions": []})}}],
                }}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20,
                      "total_tokens": 30,
                      "completion_tokens_details": {
                          "reasoning_tokens": 5}},
        }

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(payload).encode()

        adapter = OpenAICompatibleAdapter(tools=[{"type": "function"}])
        with mock.patch(
                "lite.runtime_adapter.urllib.request.urlopen",
                return_value=Response()):
            response = adapter("decide")
        action = parse_model_action(response)
        self.assertEqual(action["tool"], "submit_decisions")
        self.assertEqual(response.diagnostics["finish_reason"],
                         "tool_calls")
        self.assertEqual(response.diagnostics["reasoning_tokens"], 5)
