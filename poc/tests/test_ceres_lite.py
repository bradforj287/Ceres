#!/usr/bin/env python3
"""Behavior tests for the Ceres Lite reference implementation.

These tests cover the retained architecture only: write-only
observation intake, agent-selected clustering/dispatch, durable
receipts and recovery, ordinary opposing claims, decay/cooldowns, external
identity, and the generic workflow boundary.  Historical full-Ceres
and fixed-pipeline behavior is accounted for in
docs/COVERAGE-MAP.md, not recreated here.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import lite  # noqa: E402
from lite import (  # noqa: E402
    AgenticConsolidator,
    ConsolidatorTools,
    DummyWorkflowSystem,
    HashEmbedder,
    LiteStore,
    ModelOutputError,
    OpenAICompatibleAdapter,
    ScriptedModel,
    apply_outcome,
    dispatch_cluster,
    get_embedder,
    parse_model_action,
)
from lite.agentic_eval import large_fixture, scripted_factory, small_fixture  # noqa: E402
from lite.contract import PLAYBOOK, TOOL_SPECS, summarize_result  # noqa: E402


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "lite.db")
        self.store = LiteStore(self.db_path, get_embedder("hash"))
        self.store.set_clock("2027-01-01T12:00:00+00:00")
        self.workflow = DummyWorkflowSystem()
        self.tools = ConsolidatorTools(self.store, self.workflow)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def reopen(self, clock="2027-01-01T12:00:00+00:00"):
        self.store.close()
        self.store = LiteStore(self.db_path, get_embedder("hash"))
        self.store.set_clock(clock)
        self.tools = ConsolidatorTools(self.store, self.workflow)

    def observe(self, oid, text, author="agent:a", **kwargs):
        return self.store.observe(oid, text, author, **kwargs)

    def make_cluster(self, oid="obs:1",
                     text="legacy_status_code appears unread",
                     author="agent:a", summary=None):
        self.observe(oid, text, author)
        return self.tools._create_cluster(
            oid, summary or text, "test signal")["id"]

    def dispatch_cluster(self, cluster_id, title="Investigate signal",
                         rationale="concrete signal"):
        return self.tools._dispatch(cluster_id, title, rationale)


class SchemaAndIntakeTest(StoreTestCase):
    def test_schema_has_no_graph_or_candidate_work_tables(self):
        rows = {r[0]: r[1] for r in self.store.db.execute(
            "SELECT name,type FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' AND type IN ('table','view')")}
        self.assertEqual(
            {name for name, kind in rows.items() if kind == "table"},
            {"observations", "clusters", "dispatches",
             "consolidation_operations", "events"})
        self.assertNotIn("entities", rows)
        self.assertNotIn("edges", rows)
        self.assertNotIn("work_items", rows)
        self.assertNotIn("cluster_competition", rows)

    def test_index_catalog_and_routine_query_plans(self):
        indexes = {
            row[0]: row[1] for row in self.store.db.execute(
                "SELECT name,sql FROM sqlite_master "
                "WHERE type='index' AND name NOT LIKE 'sqlite_%'")}
        self.assertEqual(set(indexes), {
            "active_external_identity",
            "idx_clusters_active_updated",
            "idx_clusters_decision",
            "idx_observations_active_created",
            "idx_observations_cluster",
            "idx_observations_external_history",
            "idx_observations_unclustered"})
        self.assertNotIn("idx_dispatches_cluster", indexes)
        self.assertIn("WHERE status!='expired'",
                      indexes["idx_clusters_active_updated"])
        self.assertIn("WHERE status='active'",
                      indexes["idx_observations_active_created"])
        self.assertIn(
            "external_namespace IS NOT NULL",
            indexes["idx_observations_external_history"])

        # Many retired rows, few active: ordering/totals remain the
        # active set even before a sweep records elapsed expiry.
        for i in range(200):
            cid = f"cluster:retired-{i}"
            self.store.db.execute(
                "INSERT INTO clusters(id,guid,representative_text,"
                "status,decision_state,expires_at,expired_at,"
                "created_at,updated_at) VALUES(?,?,?,'expired',"
                "'expired','2027-04-01T12:00:00+00:00',"
                "'2027-04-01T12:00:00+00:00',"
                "'2027-01-01T12:00:00+00:00',"
                "'2027-01-01T12:00:00+00:00')",
                (cid, f"guid-{i}", f"retired {i}"))
            self.store.db.execute(
                "INSERT INTO observations(id,text,author,status,"
                "cluster_id,external_namespace,external_link_id,"
                "created_at,confirmed_at,expired_at) VALUES(?,?,?,"
                "'expired',?,'flag-removal',?,"
                "'2027-01-01T12:00:00+00:00',"
                "'2027-01-01T12:00:00+00:00',"
                "'2027-04-01T12:00:00+00:00')",
                (f"obs:retired-{i}", f"retired {i}", "agent:a", cid,
                 f"flag-{i}"))
        self.store.db.commit()
        active_ids = []
        for i in range(3):
            self.observe(f"obs:active-{i}", f"active {i}", "agent:a")
            active_ids.append(self.tools._create_cluster(
                f"obs:active-{i}", f"active {i}", "signal")["id"])
        for i, cid in enumerate(active_ids):
            self.store.db.execute(
                "UPDATE clusters SET updated_at=? WHERE id=?",
                (f"2027-02-0{i + 1}T12:00:00+00:00", cid))
        self.store.db.commit()
        summaries = self.tools.list_cluster_summaries(limit=2)
        self.assertEqual(summaries["total"], 3)
        self.assertEqual(
            [item["id"] for item in summaries["items"]],
            list(reversed(active_ids))[:2])
        self.assertEqual(
            [o["id"] for o in self.store.list_observations(limit=10)],
            ["obs:active-0", "obs:active-1", "obs:active-2"])
        # Elapsed expiry is effective before any sweep records it.
        self.observe("obs:pending", "pending unswept", "agent:a")
        self.store.set_clock("2027-04-02T12:00:00+00:00")
        self.assertEqual(self.store.db.execute(
            "SELECT status FROM observations WHERE id='obs:pending'"
        ).fetchone()[0], "active")
        self.assertEqual(self.store.list_observations(limit=10), [])
        self.assertEqual(
            self.tools.list_cluster_summaries(limit=10)["total"], 0)
        self.assertEqual(self.store.expire_due(),
                         {"clusters": 3, "observations": 1})
        self.assertEqual(self.store.expire_due(),
                         {"clusters": 0, "observations": 0})
        self.store.set_clock("2027-01-01T12:00:00+00:00")
        plans = {
            "clusters": "SELECT * FROM clusters "
                        "WHERE status!='expired' "
                        "ORDER BY updated_at DESC,id",
            "observations": "SELECT * FROM observations "
                            "INDEXED BY "
                            "idx_observations_active_created "
                            "WHERE status='active' "
                            "ORDER BY created_at,id",
            "pending": "SELECT * FROM observations "
                       "WHERE status='active' AND cluster_id IS NULL "
                       "ORDER BY created_at,id",
            "keyed": "SELECT * FROM observations "
                     "WHERE external_namespace='flag-removal' "
                     "AND external_link_id='flag-199' "
                     "ORDER BY created_at,id",
            "dispatch": "SELECT * FROM dispatches "
                        "WHERE cluster_id='cluster:active' "
                        "ORDER BY epoch",
        }
        expected = {
            "clusters": "idx_clusters_active_updated",
            "observations": "idx_observations_active_created",
            "pending": "idx_observations_unclustered",
            "keyed": "idx_observations_external_history",
            "dispatch": "sqlite_autoindex_dispatches_",
        }
        for name, query in plans.items():
            plan = " ".join(
                row[3] for row in self.store.db.execute(
                    "EXPLAIN QUERY PLAN " + query))
            self.assertIn(expected[name], plan, (name, plan))
            self.assertNotIn("USE TEMP B-TREE", plan, (name, plan))

    def test_observation_id_immutable_and_replay_idempotent(self):
        self.observe("obs:1", "One claim.", "agent:a")
        replay = self.observe("obs:1", "One claim.", "agent:a")
        self.assertTrue(replay["idempotent_replay"])
        with self.assertRaises(ValueError):
            self.observe("obs:1", "Different claim.", "agent:a")
        with self.assertRaises(ValueError):
            self.observe("obs:1", "One claim.", "agent:b")

    def test_word_cap_rejects_instead_of_truncating(self):
        with self.assertRaises(ValueError):
            self.observe("obs:long", "word " * 501, "agent:a")
        self.assertIsNone(self.store.get_observation("obs:long"))

    def test_exact_independent_traces_remain_active_and_reinforce(self):
        first = self.observe(
            "obs:1", "nothing reads legacy_status_code", "agent:a")
        second = self.observe(
            "obs:2", "nothing reads legacy_status_code", "agent:b")
        self.assertIsNone(first["hint"])
        self.assertIsNone(second["hint"])
        self.assertNotIn("exact_duplicate_of", second)
        statuses = [r[0] for r in self.store.db.execute(
            "SELECT status FROM observations ORDER BY id")]
        self.assertEqual(statuses, ["active", "active"])
        cluster_id = self.tools._create_cluster(
            "obs:1", "legacy_status_code appears unread", "signal")["id"]
        self.tools._join_cluster(
            "obs:2", cluster_id, "independent exact trace")
        cluster = self.store.get_cluster(cluster_id)
        self.assertEqual(cluster["reinforcement"], 2)
        self.assertEqual(cluster["distinct_authors"], 2)

    def test_writer_gets_no_feedback_about_other_observations(self):
        self.observe("obs:1", "flag looks unused", "agent:a")
        result = self.observe("obs:2", "flag looks unused", "agent:b")
        self.assertEqual(result, {"id": "obs:2", "hint": None})
        self.assertFalse(hasattr(self.store, "precheck_observation"))

    def test_location_optional_and_canonical_path(self):
        self.observe("obs:1", "nothing reads legacy_status_code",
                     "agent:a")
        self.observe(
            "obs:2", "dead helper in the bridge module", "agent:b",
            location={"repository": "bridge",
                      "revision": "abc123",
                      "file_path": "src/util/dead.mjs",
                      "symbol": "deadHelper",
                      "line_range": [10, 20],
                      "task_context": "fixing reconnect"})
        self.observe(
            "obs:3", "stale generated directory", "agent:c",
            location={"directory_path": "src/generated"})
        one = self.store.get_observation("obs:1")
        two = self.store.get_observation("obs:2")
        three = self.store.get_observation("obs:3")
        self.assertIsNone(one["path"])
        self.assertEqual(two["path"], "src/util/dead.mjs")
        self.assertEqual(two["location_kind"], "file")
        self.assertEqual(two["symbol"], "deadHelper")
        self.assertEqual(json.loads(two["line_range"]), [10, 20])
        self.assertEqual(three["path"], "src/generated")
        self.assertEqual(three["location_kind"], "directory")

    def test_embedding_model_mixing_refused_on_reopen(self):
        self.observe("obs:1", "signal", "agent:a")
        self.store.close()

        class OtherEmbedder(HashEmbedder):
            name = "other-embedder"

        with self.assertRaises(ValueError):
            LiteStore(self.db_path, OtherEmbedder())
        # tearDown closes self.store; point it at a fresh in-memory
        # store because the file-backed store is already closed.
        self.store = LiteStore(":memory:", get_embedder("hash"))


class ExternalIdentityTest(StoreTestCase):
    def test_composite_key_idempotent_and_both_or_neither(self):
        first = self.observe(
            "obs:1", "Remove knob X", "workflow:a",
            external_namespace="knob-removal", external_link_id="X")
        other_namespace = self.observe(
            "obs:2", "Deprecate API X", "workflow:b",
            external_namespace="api-deprecation", external_link_id="X")
        replay = self.observe(
            "obs:3", "Remove knob X rerun", "workflow:a",
            external_namespace="knob-removal", external_link_id="X")
        self.assertNotEqual(first["id"], other_namespace["id"])
        self.assertTrue(replay["already_inserted"])
        self.assertEqual(replay["id"], "obs:1")
        with self.assertRaises(ValueError):
            self.observe(
                "obs:4", "half link", "workflow:a",
                external_namespace="knob-removal")
        with self.assertRaises(ValueError):
            self.observe(
                "obs:5", "half link", "workflow:a",
                external_link_id="Y")

    def test_external_chain_namespace_listing_and_cluster_of_one(self):
        self.assertFalse(self.store.exists_by_external_link(
            "knob-removal", "JK-3003"))
        missing = self.store.get_observation_by_external_link(
            "knob-removal", "JK-3003")
        self.assertFalse(missing["exists"])
        self.assertIsNone(missing["cluster"])

        inserted = self.observe(
            "obs:k1", "Remove knob JK-3003", "workflow:knob-removal",
            external_namespace="knob-removal",
            external_link_id="JK-3003")
        self.observe(
            "obs:k2", "Remove knob JK-3004", "workflow:knob-removal",
            external_namespace="knob-removal",
            external_link_id="JK-3004")
        rows = self.store.list_by_external_namespace("knob-removal")
        self.assertEqual([r["external_link_id"] for r in rows],
                         ["JK-3003", "JK-3004"])
        members = self.store.list_observations(
            cluster_id=inserted["cluster_id"])
        self.assertEqual([m["id"] for m in members], ["obs:k1"])

        chain = self.store.get_observation_by_external_link(
            "knob-removal", "JK-3003")
        self.assertTrue(chain["exists"])
        self.assertFalse(chain["workflow"]["linked"])
        self.dispatch_cluster(
            inserted["cluster_id"], "Remove JK-3003",
            "structured knob-removal candidate")
        chain = self.store.get_observation_by_external_link(
            "knob-removal", "JK-3003")
        self.assertTrue(chain["workflow"]["linked"])
        self.assertEqual(chain["workflow"]["workflow_state"], "open")
        self.assertEqual(chain["workflow"]["dispatch_epoch"], 1)

    def test_unlinked_traces_can_reinforce_linked_cluster(self):
        linked = self.observe(
            "obs:k1", "Remove knob flag", "workflow:knob-removal",
            external_namespace="knob-removal", external_link_id="flag")
        self.observe("obs:a", "flag looks unused", "agent:a")
        self.tools._join_cluster(
            "obs:a", linked["cluster_id"],
            "independent unlinked reinforcement")
        cluster = self.store.get_cluster(linked["cluster_id"])
        self.assertEqual(cluster["reinforcement"], 2)
        self.assertEqual(
            {o["id"] for o in cluster["observations"]},
            {"obs:k1", "obs:a"})

    def test_unique_external_key_enforced_in_storage(self):
        self.observe(
            "obs:k1", "Remove knob x", "workflow:k",
            external_namespace="knob-removal", external_link_id="x")
        with self.assertRaises(Exception):
            self.store.db.execute(
                "INSERT INTO observations(id,text,author,created_at,"
                "external_namespace,external_link_id) VALUES"
                "('obs:evil','dup','agent:e',"
                "'2027-01-01T00:00:00+00:00','knob-removal','x')")


    def test_external_insert_interrupt_rolls_back_then_retry(self):
        original_event = self.store._event

        def interrupt(actor, object_type, object_id, action,
                      detail=None):
            if object_type == "cluster" and action == "created":
                raise RuntimeError("simulated interrupt between writes")
            return original_event(
                actor, object_type, object_id, action, detail)

        with mock.patch.object(self.store, "_event", interrupt):
            with self.assertRaises(RuntimeError):
                self.observe(
                    "obs:k1", "Remove knob X", "workflow:k",
                    external_namespace="knob-removal",
                    external_link_id="X")
        self.reopen()
        self.assertEqual(self.store.stats()["observations"], 0)
        self.assertEqual(self.store.stats()["clusters"], 0)
        inserted = self.observe(
            "obs:k1", "Remove knob X", "workflow:k",
            external_namespace="knob-removal", external_link_id="X")
        self.assertEqual(self.store.stats()["observations"], 1)
        self.assertEqual(self.store.stats()["clusters"], 1)
        chain = self.store.get_observation_by_external_link(
            "knob-removal", "X")
        self.assertEqual(chain["observation"]["id"], "obs:k1")
        self.assertEqual(chain["cluster"]["id"],
                         inserted["cluster_id"])

    def test_external_legacy_orphan_repaired_on_replay(self):
        self.observe("obs:legacy", "Remove knob Y", "workflow:k")
        self.store.db.execute(
            "UPDATE observations SET external_namespace=?,"
            "external_link_id=?,cluster_id=NULL WHERE id=?",
            ("knob-removal", "Y", "obs:legacy"))
        self.store.db.commit()
        self.reopen()
        replay = self.observe(
            "obs:rerun", "Remove knob Y", "workflow:k",
            external_namespace="knob-removal", external_link_id="Y")
        self.assertTrue(replay["already_inserted"])
        self.assertTrue(replay["repaired_orphan"])
        self.assertEqual(replay["id"], "obs:legacy")
        self.assertTrue(replay["cluster_id"])
        self.assertEqual(self.store.stats()["observations"], 1)
        self.assertEqual(self.store.stats()["clusters"], 1)
        again = self.observe(
            "obs:rerun-2", "Remove knob Y", "workflow:k",
            external_namespace="knob-removal", external_link_id="Y")
        self.assertEqual(again["cluster_id"], replay["cluster_id"])
        self.assertFalse(again["repaired_orphan"])
        self.assertEqual(self.store.stats()["clusters"], 1)


class ClusterBehaviorTest(StoreTestCase):
    def test_cluster_reinforcement_authors_ttl_and_query_api(self):
        cluster_id = self.make_cluster(
            "obs:1", "x is deprecated and unused", "agent:a")
        self.observe("obs:2", "x is deprecated and unused", "agent:b")
        self.observe("obs:3", "x still looks unused", "agent:b")
        self.tools._join_cluster("obs:2", cluster_id, "agreeing trace")
        self.tools._join_cluster("obs:3", cluster_id, "agreeing trace")
        cluster = self.store.get_cluster(cluster_id)
        self.assertEqual(cluster["reinforcement"], 3)
        self.assertEqual(cluster["distinct_authors"], 2)
        self.assertTrue(cluster["expires_at"].startswith("2027-04-01"))
        self.assertEqual(
            self.store.get_cluster(cluster["guid"])["id"], cluster_id)
        self.assertEqual(len(self.store.list_clusters(status="open")), 1)
        self.assertEqual(
            len(self.store.list_observations(cluster_id=cluster_id)), 3)
        self.assertTrue(self.store.search_observations("deprecated x"))
        self.assertTrue(self.store.search_clusters("deprecated x"))
        self.assertTrue(self.store.list_cluster_history(cluster_id))

    def test_search_identifier_and_paraphrase_surface(self):
        self.observe("obs:1", "legacy_status_code is unread", "agent:a")
        self.observe("obs:2", "no consumers remain for the old status flag",
                     "agent:b")
        self.observe("obs:3", "settings icon is misaligned", "agent:c")
        hits = self.store.search_observations("legacy_status_code", k=3)
        self.assertEqual(hits[0]["id"], "obs:1")
        self.assertIn("obs:2", [h["id"] for h in hits])

    def test_opposing_claims_are_ordinary_separate_clusters(self):
        remove_id = self.make_cluster(
            "obs:1", "legacy_status_code appears unread", "agent:a",
            "legacy_status_code appears unread")
        self.observe(
            "obs:2", "legacy_status_code must be kept; billing reads it",
            "agent:b")
        keep_id = self.tools._create_cluster(
            "obs:2", "legacy_status_code must be kept",
            "opposing claim; ordinary separate cluster")["id"]
        self.assertNotEqual(remove_id, keep_id)
        self.assertNotIn("competing_cluster_ids",
                         self.store.get_cluster(remove_id))
        self.assertNotIn("competing_cluster_ids",
                         self.store.get_cluster(keep_id))
        dispatched = self.dispatch_cluster(remove_id)
        self.assertNotIn("competing_clusters", dispatched["payload"])
        self.assertEqual(
            [o["id"] for o in
             dispatched["payload"]["supporting_observations"]],
            ["obs:1"])
        # Removed tool/action are unknown and mutate nothing.
        self.observe("obs:3", "another reader claim", "agent:c")
        result = self.tools.call("preserve_competing", {
            "observation_id": "obs:3",
            "competing_cluster_id": remove_id,
            "summary": "another reader claim", "reason": "opposing"})
        self.assertIn("error", result)
        self.assertIsNone(
            self.store.get_observation("obs:3")["cluster_id"])
        rejected = self.tools.submit_decisions([{
            "ref": "bad", "observation_ids": ["obs:3"],
            "action": "preserve_competing",
            "competing_target": remove_id,
            "summary": "another reader claim",
            "disposition": "defer", "rationale": "opposing"}],
            batch_id="removed-action")
        self.assertIn("error", rejected)
        self.assertIsNone(
            self.store.get_observation("obs:3")["cluster_id"])

    def test_opposing_reports_both_orders_reinforce_only_own_claim(self):
        for order in ("remove-first", "keep-first"):
            with self.subTest(order=order):
                store = LiteStore(":memory:", get_embedder("hash"))
                store.set_clock("2027-01-01T12:00:00+00:00")
                tools = ConsolidatorTools(store, DummyWorkflowSystem())
                claims = {
                    "remove": (
                        "legacy_status_code appears unread",
                        "legacy_status_code appears unread"),
                    "keep": (
                        "Billing still reads legacy_status_code",
                        "Billing still reads legacy_status_code"),
                }
                sequence = (("remove", "keep") if order == "remove-first"
                            else ("keep", "remove"))
                clusters = {}
                for index, claim in enumerate(sequence):
                    oid = f"obs:{claim}:1"
                    store.observe(
                        oid, claims[claim][0], f"agent:{claim}",
                        location={"repository": "app",
                                  "revision": f"rev-{index}",
                                  "path": f"src/{claim}.py"})
                    clusters[claim] = tools._create_cluster(
                        oid, claims[claim][1],
                        "ordinary claim cluster")["id"]
                for claim in ("remove", "keep"):
                    oid = f"obs:{claim}:2"
                    store.observe(oid, claims[claim][0],
                                  f"agent:{claim}-repeat")
                    tools._join_cluster(
                        oid, clusters[claim],
                        "repeat supports only its own claim")
                self.assertNotEqual(clusters["remove"], clusters["keep"])
                for claim in ("remove", "keep"):
                    cluster = store.get_cluster(clusters[claim])
                    self.assertEqual(cluster["reinforcement"], 2)
                    self.assertEqual(
                        {o["id"] for o in cluster["observations"]},
                        {f"obs:{claim}:1", f"obs:{claim}:2"})
                    first = store.get_observation(f"obs:{claim}:1")
                    self.assertEqual(first["path"], f"src/{claim}.py")
                    self.assertTrue(first["revision"].startswith("rev-"))
                store.close()

    def test_exact_identifier_search_raw_pending_paginated(self):
        self.observe("obs:1", "legacy_status_code appears unread",
                     "agent:a")
        cluster_id = self.tools._create_cluster(
            "obs:1", "legacy_status_code appears unread", "signal")["id"]
        self.observe("obs:2", "Billing still reads legacy_status_code",
                     "agent:b")  # pending/unclustered
        self.observe("obs:3", "legacy_status_code_v2 is a different flag",
                     "agent:c")
        first = self.store.search_identifier(
            "legacy_status_code", limit=1)
        self.assertEqual(
            (first["total"], first["returned"], first["complete"]),
            (2, 1, False))
        second = self.store.search_identifier(
            "legacy_status_code", limit=1,
            cursor=first["next_cursor"])
        self.assertEqual(
            (second["total"], second["returned"], second["complete"],
             second["next_cursor"]), (2, 1, True, None))
        self.assertEqual(
            [first["items"][0]["id"], second["items"][0]["id"]],
            ["obs:1", "obs:2"])
        self.assertEqual(first["items"][0]["cluster_id"], cluster_id)
        self.assertIsNone(second["items"][0]["cluster_id"])
        via_tool = self.tools.search_identifier(
            "legacy_status_code", limit=10)
        self.assertTrue(via_tool["complete"])
        self.assertEqual(via_tool["total"], 2)

    def test_late_billing_evidence_refresh_open_and_not_yet(self):
        for workflow_state in ("open", "not_yet"):
            with self.subTest(workflow_state=workflow_state):
                tmp = tempfile.TemporaryDirectory()
                db_path = os.path.join(tmp.name, "lite.db")
                store = LiteStore(db_path, get_embedder("hash"))
                store.set_clock("2027-01-01T12:00:00+00:00")
                workflow = DummyWorkflowSystem()
                tools = ConsolidatorTools(store, workflow)
                store.observe(
                    "obs:1", "I found no readers of legacy_status_code",
                    "agent:a", location={"repository": "app",
                                         "revision": "r1",
                                         "path": "src/flags.py"})
                remove_id = tools._create_cluster(
                    "obs:1", "legacy_status_code appears unread",
                    "removal signal")["id"]
                store.observe(
                    "obs:2", "The old status flag legacy_status_code "
                             "appears unused", "agent:b")
                tools._join_cluster("obs:2", remove_id, "agreeing trace")
                dispatched = tools._dispatch(
                    remove_id, "Investigate removing legacy_status_code",
                    "two independent traces")
                dispatch_id = dispatched["payload"]["dispatch_id"]
                if workflow_state == "not_yet":
                    apply_outcome(store, dispatch_id, {
                        "state": "not_yet",
                        "reason": "waiting on rollout",
                        "next_review_at": "2027-03-01T00:00:00+00:00"})
                # Ten repeated supporting reports after dispatch.
                for i in range(10):
                    oid = f"obs:repeat-{i}"
                    store.observe(
                        oid, "legacy_status_code appears unread",
                        f"agent:repeat-{i}")
                    tools._join_cluster(oid, remove_id, "repeat support")
                reinforcement_before = store.get_cluster(
                    remove_id)["reinforcement"]
                store.observe(
                    "obs:3", "Billing still reads legacy_status_code",
                    "agent:billing",
                    location={"repository": "app", "revision": "r2",
                              "path": "src/billing.py"})
                # Complete paginated exact lookup before O3 clustered.
                found, cursor = [], None
                while True:
                    page = store.search_identifier(
                        "legacy_status_code", limit=5, cursor=cursor)
                    found.extend(page["items"])
                    if page["complete"]:
                        break
                    cursor = page["next_cursor"]
                self.assertEqual(page["total"], 13)
                self.assertEqual(len(found), 13)
                late = next(o for o in found if o["id"] == "obs:3")
                self.assertIsNone(late["cluster_id"])
                self.assertEqual(late["path"], "src/billing.py")
                # Simulated investigator refresh: pause for verification.
                investigator_decision = (
                    "pause_for_verification" if any(
                        "still reads" in o["text"] for o in found)
                    else "proceed")
                self.assertEqual(investigator_decision,
                                 "pause_for_verification")
                self.assertEqual(workflow.created_count, 1)
                self.assertEqual(
                    store.get_cluster(remove_id)["workflow_state"],
                    workflow_state)
                self.assertEqual(
                    store.get_cluster(remove_id)["reinforcement"],
                    reinforcement_before)
                payload = store.dispatch_payload(dispatch_id)
                self.assertNotIn("competing_clusters", payload)
                # Consolidate late evidence as an ordinary cluster.
                keep_id = tools._create_cluster(
                    "obs:3", "Billing still reads legacy_status_code",
                    "opposing evidence, ordinary cluster")["id"]
                tools._defer(keep_id,
                            "evidence for investigator; no second "
                            "removal workflow")
                store.observe(
                    "obs:4", "Billing still reads legacy_status_code",
                    "agent:billing-2")
                tools._join_cluster("obs:4", keep_id,
                                   "repeat supports reader claim only")
                self.assertEqual(
                    store.get_cluster(remove_id)["reinforcement"],
                    reinforcement_before)
                self.assertEqual(
                    store.get_cluster(keep_id)["reinforcement"], 2)
                store.close()
                store = LiteStore(db_path, get_embedder("hash"))
                store.set_clock("2027-01-02T12:00:00+00:00")
                self.assertEqual(
                    store.get_cluster(remove_id)["workflow_state"],
                    workflow_state)
                self.assertEqual(
                    {o["id"] for o in
                     store.get_cluster(keep_id)["observations"]},
                    {"obs:3", "obs:4"})
                self.assertEqual(workflow.created_count, 1)
                store.close()
                tmp.cleanup()

    def test_legacy_competition_table_rows_untouched_not_read(self):
        cluster_id = self.make_cluster()
        self.store.db.execute(
            "CREATE TABLE cluster_competition(cluster_id TEXT, "
            "competing_cluster_id TEXT, reason TEXT, created_at TEXT)")
        self.store.db.execute(
            "INSERT INTO cluster_competition VALUES(?,?,?,?)",
            (cluster_id, "cluster:legacy", "pre-change link",
             "2026-12-30T00:00:00+00:00"))
        self.store.db.commit()
        self.reopen()
        rows = self.store.db.execute(
            "SELECT cluster_id,competing_cluster_id,reason "
            "FROM cluster_competition").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], "pre-change link")
        self.assertNotIn("competing_cluster_ids",
                         self.store.get_cluster(cluster_id))
        dispatched = self.dispatch_cluster(cluster_id)
        self.assertNotIn("competing_clusters", dispatched["payload"])

    def test_agent_can_false_split_lookalikes_and_dispatch_arbitrary(self):
        self.observe("obs:1", "KDTreeStats records build statistics",
                     "agent:a")
        self.observe("obs:2", "KdTreeQueryStats records query statistics",
                     "agent:b")
        self.observe(
            "obs:3",
            "Widget rendering flickers when the window is resized",
            "agent:c")
        result = self.tools.submit_decisions([
            {"ref": "build", "observation_ids": ["obs:1"],
             "action": "create", "summary": "KDTreeStats build statistics",
             "disposition": "defer",
             "rationale": "distinct lookalike, no maintenance signal"},
            {"ref": "query", "observation_ids": ["obs:2"],
             "action": "create",
             "summary": "KdTreeQueryStats query statistics",
             "disposition": "defer",
             "rationale": "distinct lookalike, no maintenance signal"},
            {"ref": "widget", "observation_ids": ["obs:3"],
             "action": "create", "summary": "Widget resize flicker",
             "disposition": "dispatch",
             "title": "Investigate Widget resize flicker",
             "rationale": "arbitrary concrete user-visible issue"},
        ], batch_id="lookalikes")
        self.assertEqual(result["rejected"], 0)
        self.assertEqual(self.store.stats()["clusters"], 3)
        self.assertEqual(self.workflow.created_count, 1)

    def test_temporal_evidence_can_update_cluster_before_dispatch(self):
        cluster_id = self.make_cluster(
            "obs:1", "billing still reads x", "agent:a",
            "billing reader blocks x removal")
        self.tools._defer(cluster_id, "reader still present")
        self.store.set_clock("2027-02-01T12:00:00+00:00")
        self.observe(
            "obs:2", "billing migrated off x; zero readers remain",
            "agent:b", created_at="2027-02-01T12:00:00+00:00")
        self.tools._join_cluster(
            "obs:2", cluster_id, "later migration evidence")
        dispatched = self.dispatch_cluster(
            cluster_id, "Investigate removing x",
            "migration removed the last reader")
        self.assertEqual(dispatched["epoch"], 1)
        self.assertEqual(
            [o["id"] for o in
             dispatched["payload"]["supporting_observations"]],
            ["obs:1", "obs:2"])


class DispatchAndOutcomeTest(StoreTestCase):
    def test_dispatch_payload_identity_and_duplicate_suppression(self):
        cluster_id = self.make_cluster()
        dispatched = self.dispatch_cluster(cluster_id)
        self.assertTrue(dispatched["dispatched"])
        self.assertEqual(dispatched["epoch"], 1)
        self.assertIn(":epoch:1", dispatched["idempotency_key"])
        payload = dispatched["payload"]
        self.assertEqual(payload["dispatch_id"],
                         dispatched["dispatch_id"])
        self.assertEqual(payload["cluster_id"], cluster_id)
        self.assertTrue(payload["supporting_observations"])
        self.assertEqual(payload["reinforcement"], 1)

        duplicate = self.dispatch_cluster(
            cluster_id, "Investigate again", "duplicate attempt")
        self.assertEqual(duplicate["decision"], "already_open")
        self.assertEqual(self.workflow.created_count, 1)
        replay = self.workflow.create_workflow_item(payload)
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(self.workflow.created_count, 1)

    def test_crash_after_remote_create_reuses_reservation(self):
        cluster_id = self.make_cluster()

        def crash(_created):
            raise RuntimeError("simulated crash after remote creation")

        with self.assertRaises(RuntimeError):
            self.tools._dispatch(
                cluster_id, "Investigate legacy flag",
                "concrete unread signal", after_remote_create=crash)
        self.assertEqual(self.workflow.created_count, 1)
        reserved = self.store.get_cluster(cluster_id)
        self.assertTrue(reserved["dispatch_reserved_key"])
        self.assertTrue(reserved["dispatch_id"])

        self.reopen()
        recovered = self.dispatch_cluster(
            cluster_id, "Investigate legacy flag",
            "concrete unread signal")
        self.assertTrue(recovered["reused_reservation"])
        self.assertTrue(recovered["idempotent_replay"])
        self.assertEqual(self.workflow.created_count, 1)

    def test_dispatch_cluster_helper_replays_reserved_dispatch(self):
        cluster_id = self.make_cluster()
        reserved = self.tools._reserve_dispatch(
            cluster_id, "Investigate signal", "concrete signal")
        dispatched = dispatch_cluster(
            self.store, reserved["dispatch_id"], self.workflow)
        self.assertTrue(dispatched["dispatched"])
        again = dispatch_cluster(
            self.store, reserved["dispatch_id"], self.workflow)
        self.assertEqual(again["decision"], "already_open")
        self.assertEqual(self.workflow.created_count, 1)

    def test_not_yet_then_completed_done_and_callback_replay(self):
        cluster_id = self.make_cluster()
        dispatched = self.dispatch_cluster(cluster_id)
        dispatch_id = dispatched["dispatch_id"]
        waiting = apply_outcome(self.store, dispatch_id, {
            "state": "not_yet", "reason": "waiting for rollout",
            "next_review_at": "2027-02-01T00:00:00+00:00"})
        self.assertEqual(waiting["workflow_state"], "not_yet")
        self.assertEqual(
            self.dispatch_cluster(cluster_id)["decision"],
            "already_open")
        done = apply_outcome(self.store, dispatch_id, {
            "state": "completed", "disposition": "done",
            "reason": "removed and verified"})
        self.assertEqual(done["cluster_status"], "completed")
        replay = apply_outcome(self.store, dispatch_id, {
            "state": "not_yet", "reason": "stale callback"})
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["workflow_state"], "completed")
        epochs = self.store.list_workflow_epochs(cluster_id)
        self.assertEqual(len(epochs), 1)
        self.assertEqual(epochs[0]["disposition"], "done")

    def test_no_action_cooldown_then_second_epoch_with_new_evidence(self):
        cluster_id = self.make_cluster()
        first = self.dispatch_cluster(cluster_id)
        outcome = self.store.record_workflow_outcome(
            first["dispatch_id"], "completed", "workflow-system",
            disposition="no_action", reason="permanent for now",
            at="2027-01-03T12:00:00+00:00")
        self.assertEqual(outcome["cluster_status"], "dropped")
        self.assertTrue(outcome["cooldown_until"].startswith("2027-02-02"))
        blocked = self.dispatch_cluster(
            cluster_id, "Investigate again", "try immediately")
        self.assertEqual(blocked["decision"], "cooldown")

        self.store.set_clock("2027-03-01T12:00:00+00:00")
        self.observe("obs:2", "still nothing reads the legacy flag",
                     "agent:b",
                     created_at="2027-03-01T12:00:00+00:00")
        self.tools._join_cluster(
            "obs:2", cluster_id, "post-outcome reinforcement")
        second = self.dispatch_cluster(
            cluster_id, "Investigate legacy flag again",
            "cooldown elapsed and new independent trace arrived")
        self.assertEqual(second["epoch"], 2)
        self.assertIn(":epoch:2", second["idempotency_key"])
        self.assertEqual(self.workflow.created_count, 2)
        prior = self.tools.prior_workflow_outcomes(cluster_id)
        self.assertEqual([d["epoch"] for d in prior["dispatches"]],
                         [1, 2])

    def test_completed_done_recurrence_requires_two_new_traces(self):
        cluster_id = self.make_cluster()
        first = self.dispatch_cluster(cluster_id)
        self.store.record_workflow_outcome(
            first["dispatch_id"], "completed", "workflow-system",
            disposition="done", reason="removed",
            at="2027-01-03T12:00:00+00:00")
        # Fresh evidence during suppression keeps the still-active
        # terminal cluster matchable; it does not revive an expired
        # identity.  Suppression ends 2027-04-03.
        self.store.set_clock("2027-03-01T12:00:00+00:00")
        self.observe("obs:2", "legacy flag was reintroduced",
                     "agent:b",
                     created_at="2027-03-01T12:00:00+00:00")
        self.tools._join_cluster("obs:2", cluster_id, "recurrence trace")
        self.store.set_clock("2027-04-04T12:00:00+00:00")
        blocked = self.dispatch_cluster(
            cluster_id, "Investigate recurrence", "one new trace")
        self.assertEqual(blocked["decision"],
                         "insufficient_recurrence")
        self.observe("obs:3", "reintroduced legacy flag is unread",
                     "agent:c",
                     created_at="2027-04-04T12:00:00+00:00")
        self.tools._join_cluster("obs:3", cluster_id, "second trace")
        second = self.dispatch_cluster(
            cluster_id, "Investigate recurrence",
            "two post-completion traces")
        self.assertEqual(second["epoch"], 2)

    def test_expiry_is_final_and_not_yet_does_not_decay(self):
        open_id = self.make_cluster(
            "obs:open", "stale helper looks unused", "agent:a")
        waiting_id = self.make_cluster(
            "obs:wait", "migration candidate waits", "agent:b")
        dispatched = self.dispatch_cluster(waiting_id)
        self.store.record_workflow_outcome(
            dispatched["dispatch_id"], "not_yet", "workflow-system",
            reason="waiting", at="2027-01-03T12:00:00+00:00",
            next_review_at="2027-04-01T00:00:00+00:00")
        self.store.set_clock("2027-12-01T12:00:00+00:00")
        self.assertEqual(self.store.expire_clusters(), 1)
        self.assertIsNone(self.store.get_cluster(open_id))
        self.assertEqual(
            self.store.get_cluster_archive(open_id)["status"],
            "expired")
        self.assertEqual(
            self.store.get_cluster(waiting_id)["workflow_state"],
            "not_yet")
        self.assertIsNone(self.store.get_observation("obs:open"))
        self.assertIsNotNone(
            self.store.get_observation_archive("obs:open"))
        self.assertEqual(self.store.list_clusters(status="expired"), [])
        self.assertTrue(
            self.store.list_clusters_archive(status="expired"))
        self.assertTrue(self.store.list_cluster_history(open_id))

    def test_dummy_workflow_end_to_end(self):
        cluster_id = self.make_cluster(
            text="nothing appears to be reading x; delete it",
            summary="x appears unread")
        dispatched = self.dispatch_cluster(
            cluster_id, "Investigate removing x",
            "single concrete observation in a quiet area; dispatch")
        outcome = self.workflow.investigate(dispatched["workflow_id"])
        self.assertEqual(outcome["state"], "completed")
        self.assertEqual(outcome["disposition"], "done")
        applied = apply_outcome(
            self.store, dispatched["dispatch_id"], outcome)
        self.assertEqual(applied["cluster_status"], "completed")
        epoch = self.store.list_workflow_epochs(cluster_id)[0]
        self.assertIn("quiet area", epoch["rationale"])


class BatchAndRecoveryTest(StoreTestCase):
    def test_batch_refs_receipts_duplicate_and_dependents(self):
        for oid, text, author in [
                ("obs:1", "retry loop has no exit", "agent:a"),
                ("obs:2", "retry loop stuck at root", "agent:b"),
                ("obs:3", "icon misaligned", "agent:c")]:
            self.observe(oid, text, author)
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
        out = self.tools._apply_operations(ops, batch_id="batch-1")
        self.assertEqual([r["status"] for r in out["receipts"]],
                         ["applied"] * 4)
        self.assertEqual(self.workflow.created_count, 1)
        again = self.tools._apply_operations(ops, batch_id="batch-1")
        self.assertEqual([r["status"] for r in again["receipts"]],
                         ["already_applied"] * 4)
        self.assertEqual(self.workflow.created_count, 1)

        self.observe("obs:4", "another weak thing", "agent:d")
        bad = self.tools._apply_operations([
            {"kind": "create", "ref": "bad",
             "observations": ["obs:missing"], "summary": "x",
             "reason": "invalid observation"},
            {"kind": "dispatch", "target": "bad", "title": "x",
             "reason": "dependent on failed create"},
            {"kind": "create", "ref": "ok",
             "observations": ["obs:4"],
             "summary": "another weak thing", "reason": "distinct"},
            {"kind": "defer", "target": "ok", "reason": "weak"},
        ], batch_id="batch-bad")
        self.assertEqual([r["status"] for r in bad["receipts"]],
                         ["rejected", "rejected",
                          "applied", "applied"])
        self.assertEqual(self.workflow.created_count, 1)

    def test_malformed_envelope_rejected_before_mutation_and_replay(self):
        self.observe("obs:1", "retry loop stuck", "agent:a")
        out = self.tools._apply_operations([
            {"kind": "create", "ref": "new1",
             "observations": ["obs:1"], "summary": "retry loop stuck",
             "reason": "signal"},
            {"kind": "dispatch", "target": "new1"},
        ], batch_id="malformed")
        self.assertEqual(out["error_category"], "invalid_envelope")
        self.assertEqual(out["receipts"], [])
        self.assertIsNone(
            self.store.get_observation("obs:1")["cluster_id"])
        self.assertEqual(self.store.stats()["clusters"], 0)
        self.assertEqual(self.store.db.execute(
            "SELECT COUNT(*) FROM consolidation_operations"
        ).fetchone()[0], 0)

        self.reopen()
        decision = [{
            "ref": "new1", "observation_ids": ["obs:1"],
            "action": "create", "summary": "retry loop stuck",
            "disposition": "dispatch",
            "title": "Investigate retry loop",
            "rationale": "concrete signal"}]
        valid = self.tools.submit_decisions(decision, batch_id="valid")
        replay = self.tools.submit_decisions(decision, batch_id="valid")
        self.assertEqual([r["status"] for r in valid["receipts"]],
                         ["applied", "applied"])
        self.assertEqual([r["status"] for r in replay["receipts"]],
                         ["already_applied", "already_applied"])
        self.assertEqual(self.workflow.created_count, 1)

    def test_structured_decisions_opposing_and_unresolved(self):
        self.observe("obs:1", "remove legacy flag", "agent:a")
        self.observe("obs:2", "keep legacy flag", "agent:b")
        self.observe("obs:3", "unclear helper", "agent:c")
        out = self.tools.submit_decisions([
            {"ref": "remove", "observation_ids": ["obs:1"],
             "action": "create", "summary": "remove legacy flag",
             "disposition": "dispatch", "title": "Investigate removal",
             "rationale": "unread signal"},
            {"ref": "keep", "observation_ids": ["obs:2"],
             "action": "create",
             "summary": "keep legacy flag",
             "disposition": "unresolved",
             "rationale": "opposing claim needs investigation"},
            {"ref": "unclear", "observation_ids": ["obs:3"],
             "action": "unresolved", "disposition": "unresolved",
             "rationale": "insufficient evidence"},
        ], batch_id="structured")
        self.assertEqual(out["rejected"], 0)
        self.assertEqual(len(out["unresolved"]), 2)
        self.assertIsNone(
            self.store.get_observation("obs:3")["cluster_id"])
        keep = self.store.get_observation("obs:2")
        remove = self.store.get_observation("obs:1")
        self.assertTrue(keep["cluster_id"])
        self.assertNotEqual(keep["cluster_id"], remove["cluster_id"])
        self.assertNotIn(
            "competing_cluster_ids",
            self.store.get_cluster(remove["cluster_id"]))

    def test_compact_summaries_pagination_complete_flag(self):
        for i in range(3):
            self.make_cluster(f"obs:{i}", f"signal {i}", "agent:a")
        page = self.tools.list_cluster_summaries(limit=2)
        self.assertEqual(
            (page["total"], page["returned"], page["complete"]),
            (3, 2, False))
        page2 = self.tools.list_cluster_summaries(
            limit=2, cursor=page["next_cursor"])
        self.assertEqual((page2["returned"], page2["complete"]),
                         (1, True))

    def test_agent_cap_restart_decisions_once_idle_free(self):
        for i in range(6):
            self.observe(f"obs:{i}", f"helper h{i} unused",
                         f"agent:{i}")

        def unclustered():
            return self.tools.outstanding_counts()["unclustered"]

        for expected in (4, 2, 0):
            class Model(ScriptedModel):
                def __call__(self, prompt):
                    if getattr(self, "_done", False):
                        return json.dumps({
                            "tool": "finish",
                            "args": {"summary": "pass complete"},
                            "reason": "scoped work decided"})
                    self._done = True
                    segment = prompt.split(
                        "Remaining bounded observations", 1)[-1]
                    segment = segment.split("Clusters awaiting", 1)[0]
                    ids = list(dict.fromkeys(
                        re.findall(r'"id":"(obs:\d+)"', segment)))[:2]
                    decisions = [{
                        "ref": "r" + oid.split(":")[1],
                        "observation_ids": [oid], "action": "create",
                        "summary": f"helper {oid} unused",
                        "disposition": "defer",
                        "rationale": "distinct signal, low priority"}
                        for oid in ids]
                    return json.dumps({
                        "tool": "submit_decisions",
                        "args": {"batch_id": f"cap-{expected}",
                                 "decisions": decisions},
                        "reason": "batch straightforward cases"})

            result = AgenticConsolidator(
                self.store, Model([]), workflow_system=self.workflow,
                max_unclustered=2).run()
            self.assertEqual(unclustered(), expected)
            self.assertEqual(
                result["outstanding"]["awaiting_judgment"], 0)
            self.reopen()
        fourth = AgenticConsolidator(
            self.store, ScriptedModel([]),
            workflow_system=self.workflow, max_unclustered=2).run()
        self.assertEqual(fourth["model_calls"], 0)
        self.assertEqual(fourth["outstanding"], {
            "unclustered": 0, "awaiting_judgment": 0,
            "reserved_dispatch": 0})

    def test_malformed_output_and_budget_preserve_pending_decision(self):
        # An externally linked observation starts as a cluster of one
        # awaiting judgment: pending work with no model write yet.
        linked = self.observe(
            "obs:1", "legacy flag unread", "agent:a",
            external_namespace="flag-removal", external_link_id="legacy")
        cluster_id = linked["cluster_id"]
        model = ScriptedModel([
            '{"tool":"submit_decisions","args":{"decisions":[',
            '{"tool":"submit_decisions","args":{"decisions":[',
            '{"tool":"submit_decisions","args":{"decisions":[',
        ])
        first = AgenticConsolidator(
            self.store, model, workflow_system=self.workflow).run()
        self.assertEqual(first["paused"], "unparseable_model_output")
        self.assertEqual(first["outstanding"]["unclustered"], 0)
        self.assertEqual(first["outstanding"]["awaiting_judgment"], 1)
        self.reopen()

        model = ScriptedModel([
            {"tool": "submit_decisions", "args": {
                "batch_id": "resume-1", "decisions": [{
                    "ref": "legacy", "observation_ids": ["obs:1"],
                    "action": "existing", "target": cluster_id,
                    "disposition": "dispatch",
                    "title": "Investigate legacy flag",
                    "rationale": "pending concrete signal"}]},
             "reason": "resume pending decision"},
            {"tool": "finish", "args": {"summary": "decided"},
             "reason": "pending resolved"},
        ])
        second = AgenticConsolidator(
            self.store, model, workflow_system=self.workflow).run()
        self.assertEqual(second["outstanding"]["awaiting_judgment"], 0)
        self.assertEqual(self.workflow.created_count, 1)

        self.observe("obs:2", "other helper unused", "agent:b")
        third = AgenticConsolidator(
            self.store,
            ScriptedModel([{
                "tool": "submit_decisions", "args": {
                    "batch_id": "budget", "decisions": [{
                        "ref": "other", "observation_ids": ["obs:2"],
                        "action": "create",
                        "summary": "other helper unused",
                        "disposition": "defer",
                        "rationale": "weak singleton"}]},
                "reason": "decide, then budget pauses before finish"}]),
            workflow_system=self.workflow, max_model_calls=1).run()
        self.assertEqual(third["paused"], "model_call_budget")
        self.assertEqual(third["outstanding"]["unclustered"], 0)
        self.assertEqual(third["outstanding"]["awaiting_judgment"], 0)

    def test_reserved_dispatch_reconciles_on_restart_runner(self):
        self.observe("obs:1", "legacy flag unread", "agent:a")
        out = self.tools._apply_operations([
            {"kind": "create", "ref": "c1",
             "observations": ["obs:1"],
             "summary": "legacy flag unread", "reason": "signal"},
            {"kind": "dispatch", "target": "c1",
             "title": "Investigate legacy flag",
             "reason": "concrete signal"},
        ], batch_id="crash-batch",
            after_remote_create=lambda created: (_ for _ in ()).throw(
                RuntimeError("crash after remote creation")))
        self.assertEqual(out["receipts"][1]["status"], "pending")
        self.assertEqual(self.workflow.created_count, 1)
        self.reopen()
        result = AgenticConsolidator(
            self.store, ScriptedModel([]),
            workflow_system=self.workflow).run()
        self.assertEqual(result["model_calls"], 0)
        self.assertEqual(self.workflow.created_count, 1)
        self.assertEqual(result["outstanding"]["reserved_dispatch"], 0)
        self.assertEqual(len(result["recovered_reserved"]), 1)

    def test_model_outage_preserves_work_and_next_pass_recovers(self):
        self.observe("obs:1", "legacy flag unread", "agent:a")

        def down(_prompt):
            raise RuntimeError("model endpoint unavailable")

        paused = AgenticConsolidator(
            self.store, down, workflow_system=self.workflow).run()
        self.assertEqual(paused["paused"], "model_unavailable")
        self.assertEqual(paused["outstanding"]["unclustered"], 1)
        self.assertEqual(self.store.stats()["clusters"], 0)

        model = ScriptedModel([
            {"tool": "submit_decisions", "args": {
                "batch_id": "after-outage", "decisions": [{
                    "ref": "legacy", "observation_ids": ["obs:1"],
                    "action": "create",
                    "summary": "legacy flag unread",
                    "disposition": "defer",
                    "rationale": "weak singleton"}]},
             "reason": "model recovered"},
            {"tool": "finish", "args": {"summary": "done"},
             "reason": "decided"},
        ])
        recovered = AgenticConsolidator(
            self.store, model, workflow_system=self.workflow).run()
        self.assertEqual(recovered["outstanding"]["unclustered"], 0)
        self.assertEqual(
            recovered["outstanding"]["awaiting_judgment"], 0)


class ContractAndAdapterTest(StoreTestCase):
    def test_structured_json_action_parses(self):
        action = parse_model_action(json.dumps({
            "tool": "submit_decisions",
            "args": {"batch_id": "b1", "decisions": []},
            "reason": "structured"}))
        self.assertEqual(action["tool"], "submit_decisions")

    def test_legacy_line_input_rejected_without_mutation(self):
        self.observe("obs:1", "retry loop stuck", "agent:a")
        with self.assertRaises(ModelOutputError) as caught:
            parse_model_action(
                "submit_decisions b1\n"
                "create|new1|obs:1|retry loop stuck|signal\n"
                "dispatch|new1|Investigate retry loop|signal")
        self.assertEqual(caught.exception.category,
                         "invalid_structure")
        self.assertIsNone(
            self.store.get_observation("obs:1")["cluster_id"])
        self.assertEqual(self.store.stats()["clusters"], 0)

    def test_malformed_json_and_missing_tool_rejected(self):
        for raw in ('{"tool":"submit_decisions","args":{',
                    '{"args":{}}', 'not json', ''):
            with self.subTest(raw=raw):
                with self.assertRaises(ModelOutputError):
                    parse_model_action(raw)

    def test_retry_instruction_delivered_and_no_replay(self):
        self.observe(
            "obs:1", "legacy flag unread", "agent:a",
            external_namespace="flag-removal", external_link_id="legacy")
        model = ScriptedModel([
            {"tool": "counts", "args": {}, "reason": "assess first"},
            '{"tool":"submit_decisions","args":{"decisions":[',
            {"tool": "finish", "args": {"summary": "still pending"},
             "reason": "try finish"},
            {"tool": "finish", "args": {"summary": "still pending"},
             "reason": "try finish again"},
        ])
        result = AgenticConsolidator(
            self.store, model, workflow_system=self.workflow).run()
        self.assertIn("Retry instruction", model.prompts[2])
        self.assertIn("category=invalid_structure", model.prompts[2])
        self.assertIn("do not replay", model.prompts[2])
        self.assertEqual(result["outstanding"]["awaiting_judgment"], 1)
        self.assertEqual(self.store.stats()["clusters"], 1)
        self.assertEqual(
            result["diagnostics"][1]["parse_outcome"], "rejected")

    def test_completeness_truthful_in_final_prompt(self):
        ids = []
        for i in range(23):
            cluster_id = self.make_cluster(
                f"seed:{i}", f"seed signal {i}", "agent:seed")
            self.tools._defer(cluster_id, "seed decision")
            ids.append(cluster_id)
        self.observe("obs:new", "new distinct signal", "agent:a")
        model = ScriptedModel([
            {"tool": "submit_decisions", "args": {
                "batch_id": "complete-context", "decisions": [{
                    "ref": "new", "observation_ids": ["obs:new"],
                    "action": "create",
                    "summary": "new distinct signal",
                    "disposition": "defer",
                    "rationale": "weak singleton"}]},
             "reason": "complete context supplied"},
            {"tool": "finish", "args": {"summary": "done"},
             "reason": "decided"},
        ])
        result = AgenticConsolidator(
            self.store, model, workflow_system=self.workflow,
            max_unclustered=10).run()
        for cluster_id in ids:
            self.assertIn(cluster_id, model.prompts[0])
        history = result["prepared_context"]["active_clusters"]
        self.assertEqual(
            (history["state"], history["total"], history["returned"],
             history["complete"], history["next_cursor"]),
            ("complete", 23, 23, True, None))
        summarized = summarize_result(
            self.tools.list_cluster_summaries(limit=24))
        self.assertEqual(len(summarized["items"]), 24)
        self.assertTrue(summarized["complete"])

    def test_context_complete_records_omission_and_reread(self):
        for i in range(3):
            cluster_id = self.make_cluster(
                f"seed:{i}", f"seed signal {i}", "agent:seed")
            self.tools._defer(cluster_id, "seed decision")
        self.observe("obs:new", "new signal", "agent:a")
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
            self.store, model, workflow_system=self.workflow,
            history_max_chars=2500).run()
        list_results = [t["result"] for t in result["transcript"]
                        if t.get("tool") == "list_cluster_summaries"]
        self.assertEqual(len(list_results), 2)
        self.assertNotIn("error", list_results[1])
        self.assertTrue(any("omitted_history_records" in prompt
                            for prompt in model.prompts))
        for prompt in model.prompts:
            self.assertNotIn("[:6000]", prompt)

    def test_canonical_playbook_has_no_local_output_hacks(self):
        self.assertNotIn("<=3", PLAYBOOK)
        self.assertNotIn("<=8 words", PLAYBOOK)
        self.assertNotIn("<=6 words", PLAYBOOK)
        self.assertNotIn("line protocol", PLAYBOOK)
        self.assertIn("submit_decisions", PLAYBOOK)
        self.assertIn("active clusters only", PLAYBOOK)
        self.assertIn("complete, empty, or partial", PLAYBOOK)

    def test_native_tool_call_beats_accompanying_prose(self):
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

        adapter = OpenAICompatibleAdapter(
            base_url="http://model.invalid/v1", model="local-model",
            tools=[{"type": "function"}])
        with mock.patch(
                "lite.runtime_adapter.urllib.request.urlopen",
                return_value=Response()):
            response = adapter("decide")
        action = parse_model_action(response)
        self.assertEqual(action["tool"], "submit_decisions")
        self.assertEqual(response.diagnostics["finish_reason"],
                         "tool_calls")
        self.assertEqual(response.diagnostics["reasoning_tokens"], 5)

    def test_native_tool_malformed_arguments_do_not_mutate(self):
        self.observe("obs:1", "legacy flag unread", "agent:a")
        payload = {
            "model": "local-model",
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {"content": "", "tool_calls": [{
                    "function": {
                        "name": "submit_decisions",
                        "arguments": "{not-json"}}]}}],
            "usage": {},
        }

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(payload).encode()

        adapter = OpenAICompatibleAdapter(
            base_url="http://model.invalid/v1", model="local-model",
            tools=[{"type": "function"}])
        with mock.patch(
                "lite.runtime_adapter.urllib.request.urlopen",
                return_value=Response()):
            response = adapter("decide")
        action = parse_model_action(response)
        result = self.tools.call(action["tool"], action["args"])
        self.assertIn("error", result)
        self.assertIsNone(
            self.store.get_observation("obs:1")["cluster_id"])
        self.assertEqual(self.store.stats()["clusters"], 0)



class P0GuaranteesTest(StoreTestCase):
    """One write interface; atomic rejection; eligible work only."""

    def test_submit_decisions_is_the_only_model_facing_write(self):
        writes = {name for name in TOOL_SPECS
                  if name not in ("counts", "list_cluster_summaries",
                                  "search_meaning", "search_keyword",
                                  "search_identifier",
                                  "inspect_cluster",
                                  "inspect_observation",
                                  "prior_workflow_outcomes",
                                  "outstanding_work", "finish")}
        self.assertEqual(writes, {"submit_decisions"})
        self.assertIn("only write action", PLAYBOOK)
        self.observe("obs:1", "legacy flag unread", "agent:a")
        for name, args in [
                ("create_cluster", {"observation_id": "obs:1",
                                    "summary": "x", "reason": "y"}),
                ("join_cluster", {"observation_id": "obs:1",
                                  "cluster_id": "c", "reason": "y"}),
                ("update_summary", {"cluster_id": "c", "summary": "x",
                                    "reason": "y"}),
                ("dispatch", {"cluster_id": "c", "title": "x",
                              "rationale": "y"}),
                ("defer", {"cluster_id": "c", "reason": "y"}),
                ("apply_consolidation", {"operations": []})]:
            with self.subTest(tool=name):
                result = self.tools.call(name, args)
                self.assertIn("unknown tool", result["error"])
        self.assertIsNone(
            self.store.get_observation("obs:1")["cluster_id"])
        self.assertEqual(self.store.stats()["clusters"], 0)

    def test_rejected_two_observation_operation_leaves_no_partial(self):
        self.observe("obs:1", "retry loop has no exit", "agent:a")
        self.observe("obs:2", "retry loop stuck at root", "agent:b")
        decisions = [{
            "ref": "retry", "observation_ids": ["obs:1", "obs:2"],
            "action": "create", "summary": "retry loop has no exit",
            "disposition": "dispatch",
            "title": "Investigate retry loop",
            "rationale": "two independent traces"}]
        real_join = self.tools._join_cluster
        calls = {"n": 0}

        def failing_join(*args, **kwargs):
            calls["n"] += 1
            raise RuntimeError("injected failure on second observation")

        self.tools._join_cluster = failing_join
        out = self.tools.submit_decisions(decisions, batch_id="atomic")
        self.assertEqual([r["status"] for r in out["receipts"]],
                         ["rejected", "rejected"])
        # No partial change: neither observation assigned, no cluster,
        # no dispatch reservation, no workflow.
        for oid in ("obs:1", "obs:2"):
            self.assertIsNone(
                self.store.get_observation(oid)["cluster_id"])
        self.assertEqual(self.store.stats()["clusters"], 0)
        self.assertEqual(self.store.stats()["dispatches"], 0)
        self.assertEqual(self.workflow.created_count, 0)

        # Restart and retry the identical submission: it completes
        # exactly once, without duplicating cluster or workflow.
        self.reopen()
        retry = self.tools.submit_decisions(decisions, batch_id="atomic")
        self.assertEqual([r["status"] for r in retry["receipts"]],
                         ["applied", "applied"])
        cluster_ids = {self.store.get_observation(oid)["cluster_id"]
                       for oid in ("obs:1", "obs:2")}
        self.assertEqual(len(cluster_ids), 1)
        self.assertEqual(self.store.stats()["clusters"], 1)
        self.assertEqual(self.workflow.created_count, 1)
        replay = self.tools.submit_decisions(decisions, batch_id="atomic")
        self.assertEqual([r["status"] for r in replay["receipts"]],
                         ["already_applied", "already_applied"])
        self.assertEqual(self.workflow.created_count, 1)

    def test_expired_cluster_cannot_dispatch(self):
        cluster_id = self.make_cluster()
        self.store.set_clock("2027-05-01T12:00:00+00:00")
        # Past expires_at even before soft-expiry runs.
        out = self.tools.submit_decisions([{
            "ref": "stale", "observation_ids": ["obs:1"],
            "action": "existing", "target": cluster_id,
            "disposition": "dispatch", "title": "Investigate signal",
            "rationale": "stale signal"}],
            batch_id="expired-open")
        self.assertEqual(out["receipts"][0]["status"], "rejected")
        self.assertEqual(out["receipts"][0]["error"],
                         "cluster unavailable")
        self.assertEqual(self.store.expire_clusters(), 1)
        out = self.tools.submit_decisions([{
            "ref": "stale", "observation_ids": ["obs:1"],
            "action": "existing", "target": cluster_id,
            "disposition": "dispatch", "title": "Investigate signal",
            "rationale": "stale signal"}],
            batch_id="expired-status")
        self.assertEqual(out["receipts"][0]["status"], "rejected")
        self.assertEqual(self.workflow.created_count, 0)
        self.assertIsNone(self.store.get_cluster(cluster_id))
        cluster = self.store.get_cluster_archive(cluster_id)
        self.assertIsNone(cluster["dispatch_reserved_key"])
        self.assertIsNone(cluster["workflow_id"])

    def test_unrelated_cluster_not_dispatchable_in_scoped_pass(self):
        unrelated = self.make_cluster(
            "obs:old", "unrelated stale helper", "agent:seed")
        self.tools._defer(unrelated, "seed decision")
        self.observe("obs:new", "new distinct signal", "agent:a")
        model = ScriptedModel([
            {"tool": "submit_decisions", "args": {
                "batch_id": "scope-attack", "decisions": [{
                    "ref": "old", "observation_ids": ["obs:old"],
                    "action": "existing", "target": unrelated,
                    "disposition": "dispatch",
                    "title": "Investigate unrelated",
                    "rationale": "try to launch unrelated work"}]},
             "reason": "attempt out-of-scope dispatch"},
            {"tool": "submit_decisions", "args": {
                "batch_id": "scope-legit", "decisions": [{
                    "ref": "new", "observation_ids": ["obs:new"],
                    "action": "create", "summary": "new distinct signal",
                    "disposition": "defer",
                    "rationale": "weak singleton"}]},
             "reason": "decide scoped work"},
            {"tool": "finish", "args": {"summary": "done"},
             "reason": "scoped work decided"},
        ])
        result = AgenticConsolidator(
            self.store, model, workflow_system=self.workflow).run()
        self.assertEqual(result["receipts"][0]["status"], "rejected")
        self.assertIn("outside scoped decisions",
                      result["receipts"][0]["error"])
        self.assertEqual(self.workflow.created_count, 0)
        self.assertIsNone(
            self.store.get_cluster(unrelated)["workflow_id"])

    def test_joining_new_evidence_makes_cluster_eligible(self):
        cluster_id = self.make_cluster(
            "obs:old", "legacy flag appears unread", "agent:seed")
        self.tools._defer(cluster_id, "seed decision")
        self.observe("obs:new", "legacy flag still unread", "agent:a")
        self.tools.allowed_observation_ids = {"obs:new"}
        self.tools.allowed_decision_cluster_ids = set()
        out = self.tools.submit_decisions([{
            "ref": "legacy", "observation_ids": ["obs:new"],
            "action": "join", "target": cluster_id,
            "disposition": "dispatch",
            "title": "Investigate legacy flag",
            "rationale": "new independent trace reinforces signal"}],
            batch_id="join-eligible")
        self.assertEqual(out["rejected"], 0)
        self.assertEqual(self.workflow.created_count, 1)

    def test_one_open_workflow_per_cluster_across_retries(self):
        cluster_id = self.make_cluster()
        first = self.dispatch_cluster(cluster_id)
        self.assertEqual(first["decision"], "reserved")
        for batch_id in ("again-1", "again-2"):
            out = self.tools.submit_decisions([{
                "ref": "legacy", "observation_ids": ["obs:1"],
                "action": "existing", "target": cluster_id,
                "disposition": "dispatch",
                "title": "Investigate signal again",
                "rationale": "duplicate attempt"}],
                batch_id=batch_id)
            self.assertEqual(out["receipts"][0]["status"], "applied")
            self.assertEqual(out["receipts"][0]["decision"],
                             "already_open")
        self.assertEqual(self.workflow.created_count, 1)
        self.assertEqual(
            len(self.store.list_workflow_epochs(cluster_id)), 1)



class ClusterLifecycleTest(StoreTestCase):
    """Active-only expiry: final, effective without a sweep."""

    def test_dated_example_a_signal_fades_and_returns_fresh(self):
        cluster_id = self.make_cluster(
            "obs:1", "unused knob legacy_status_code", "agent:a")
        first = self.dispatch_cluster(cluster_id)
        self.assertEqual(first["epoch"], 1)
        outcome = self.store.record_workflow_outcome(
            first["dispatch_id"], "completed", "workflow-system",
            disposition="no_action", reason="not now",
            at="2027-01-05T12:00:00+00:00")
        self.assertTrue(outcome["cooldown_until"].startswith(
            "2027-02-04"))
        self.store.set_clock("2027-02-04T12:00:00+00:00")
        self.assertIsNotNone(self.store.get_cluster(cluster_id))
        self.store.set_clock("2027-04-01T12:00:00+00:00")
        # Effective at the deadline even though no sweep has run.
        self.assertIsNone(self.store.get_cluster(cluster_id))
        self.assertEqual(self.tools.counts()["active_clusters"], 0)

        self.store.set_clock("2027-05-10T12:00:00+00:00")
        self.observe("obs:2", "unused knob legacy_status_code",
                     "agent:b")
        out = self.tools.submit_decisions([{
            "ref": "fresh", "observation_ids": ["obs:2"],
            "action": "create",
            "summary": "unused knob legacy_status_code",
            "disposition": "dispatch",
            "title": "Investigate unused knob",
            "rationale": "fresh independent report"}],
            batch_id="dated-a-fresh")
        self.assertEqual(out["rejected"], 0)
        fresh_id = out["receipts"][0]["cluster_id"]
        self.assertNotEqual(fresh_id, cluster_id)
        fresh = self.store.get_cluster(fresh_id)
        self.assertEqual(fresh["reinforcement"], 1)
        self.assertEqual(fresh["dispatch_epoch"], 1)
        self.assertEqual(
            [o["id"] for o in fresh["observations"]], ["obs:2"])
        archive = self.store.get_cluster_archive(cluster_id)
        self.assertEqual(archive["dispatch_epoch"], 1)
        self.assertEqual(
            [o["id"] for o in archive["observations"]], ["obs:1"])

    def test_dated_example_b_fresh_evidence_before_expiry(self):
        cluster_id = self.make_cluster(
            "obs:1", "unused knob legacy_status_code", "agent:a")
        first = self.dispatch_cluster(cluster_id)
        self.store.record_workflow_outcome(
            first["dispatch_id"], "completed", "workflow-system",
            disposition="no_action", reason="not now",
            at="2027-01-05T12:00:00+00:00")
        self.store.set_clock("2027-03-10T12:00:00+00:00")
        self.observe("obs:2", "legacy_status_code still unused",
                     "agent:b")
        self.tools._join_cluster("obs:2", cluster_id, "confirmation")
        cluster = self.store.get_cluster(cluster_id)
        self.assertTrue(cluster["expires_at"].startswith("2027-06-08"))
        second = self.dispatch_cluster(
            cluster_id, "Investigate unused knob again",
            "cooldown ended and fresh evidence arrived")
        self.assertEqual(second["epoch"], 2)

    def test_dated_example_c_not_yet_owns_past_ttl(self):
        cluster_id = self.make_cluster()
        first = self.dispatch_cluster(cluster_id)
        self.store.record_workflow_outcome(
            first["dispatch_id"], "not_yet", "workflow-system",
            reason="waiting", at="2027-01-15T12:00:00+00:00",
            next_review_at="2027-02-01T12:00:00+00:00")
        self.store.set_clock("2027-04-01T12:00:00+00:00")
        self.assertIsNotNone(self.store.get_cluster(cluster_id))
        self.assertEqual(
            self.dispatch_cluster(cluster_id)["decision"],
            "already_open")
        outcome = self.store.record_workflow_outcome(
            first["dispatch_id"], "completed", "workflow-system",
            disposition="done", reason="removed",
            at="2027-05-01T12:00:00+00:00")
        self.assertTrue(outcome["cooldown_until"].startswith(
            "2027-07-30"))
        self.assertTrue(outcome["effective_expires_at"].startswith(
            "2027-07-30"))
        self.store.set_clock("2027-07-29T12:00:00+00:00")
        self.assertIsNotNone(self.store.get_cluster(cluster_id))
        self.store.set_clock("2027-07-30T12:00:00+00:00")
        self.assertIsNone(self.store.get_cluster(cluster_id))

    def test_expired_exact_match_filtered_before_ranking_and_context(self):
        expired_id = self.make_cluster(
            "obs:expired", "legacy_status_code exact expired trace",
            "agent:a", summary="legacy_status_code exact expired trace")
        self.tools._defer(expired_id, "seed")
        self.store.set_clock("2027-03-15T12:00:00+00:00")
        active_id = self.make_cluster(
            "obs:active", "old status flag may be unused", "agent:b",
            summary="old status flag may be unused")
        self.tools._defer(active_id, "seed")
        self.store.set_clock("2027-04-02T12:00:00+00:00")

        meaning = self.tools.search_meaning(
            "legacy_status_code exact expired trace", k=1)
        self.assertEqual([i["id"] for i in meaning["items"]],
                         [active_id])
        self.assertEqual(meaning["total"], 1)
        keyword = self.tools.search_keyword("legacy_status_code", k=1)
        self.assertEqual(keyword["total"], 0)
        identifier = self.tools.search_identifier(
            "legacy_status_code", limit=1)
        self.assertEqual(identifier["total"], 0)
        self.assertTrue(identifier["complete"])
        summaries = self.tools.list_cluster_summaries(limit=1)
        self.assertEqual(summaries["total"], 1)
        self.assertEqual(summaries["items"][0]["id"], active_id)
        counts = self.tools.counts()
        self.assertEqual(counts["active_clusters"], 1)
        self.assertNotIn("expired", counts["clusters_by_status"])
        for result in (self.tools.inspect_cluster(expired_id),
                       self.tools.prior_workflow_outcomes(expired_id),
                       self.tools.inspect_observation("obs:expired")):
            self.assertIn("unavailable", result["error"])
            self.assertNotIn(expired_id, json.dumps(result))
            self.assertNotIn("exact expired trace", json.dumps(result))

        self.observe("obs:fresh", "new unrelated helper", "agent:c")
        model = ScriptedModel([
            {"tool": "submit_decisions", "args": {
                "batch_id": "resume-active", "decisions": [{
                    "ref": "fresh", "observation_ids": ["obs:fresh"],
                    "action": "create", "summary": "new unrelated helper",
                    "disposition": "defer",
                    "rationale": "weak singleton"}]},
             "reason": "decide fresh work"},
            {"tool": "finish", "args": {"summary": "done"},
             "reason": "complete"},
        ])
        result = AgenticConsolidator(
            self.store, model, workflow_system=self.workflow).run()
        prompt = model.prompts[0]
        self.assertNotIn(expired_id, prompt)
        self.assertNotIn("exact expired trace", prompt)
        self.assertEqual(
            result["prepared_context"]["active_clusters"]["total"], 1)

    def test_boundary_without_sweep_stale_operations_do_not_mutate(self):
        cluster_id = self.make_cluster()
        self.store.set_clock("2027-04-01T11:59:59+00:00")
        self.assertIsNotNone(self.store.get_cluster(cluster_id))
        self.store.set_clock("2027-04-01T12:00:00+00:00")
        self.observe("obs:fresh", "legacy_status_code still unread",
                     "agent:b")
        join = self.tools.submit_decisions([{
            "ref": "join", "observation_ids": ["obs:fresh"],
            "action": "join", "target": cluster_id,
            "disposition": "defer", "rationale": "try stale join"}],
            batch_id="boundary-join")
        self.assertEqual(join["receipts"][0]["status"], "rejected")
        self.assertIsNone(
            self.store.get_observation("obs:fresh")["cluster_id"])
        dispatch = self.tools.submit_decisions([{
            "ref": "old", "observation_ids": ["obs:1"],
            "action": "existing", "target": cluster_id,
            "disposition": "dispatch", "title": "Investigate",
            "rationale": "try stale dispatch"}],
            batch_id="boundary-dispatch")
        self.assertEqual(dispatch["receipts"][0]["status"], "rejected")
        archive = self.store.get_cluster_archive(cluster_id)
        # No sweep yet: effective expiry hid it, but the stale
        # operations recorded no join/reservation/workflow mutation.
        self.assertEqual(archive["status"], "open")
        self.assertIsNone(archive["dispatch_reserved_key"])
        self.assertEqual(self.workflow.created_count, 0)
        self.store.set_clock("2027-04-01T12:00:01+00:00")
        self.assertEqual(self.store.expire_due()["clusters"], 1)
        self.assertEqual(self.store.expire_due(),
                         {"clusters": 0, "observations": 0})
        archive = self.store.get_cluster_archive(cluster_id)
        self.assertEqual(archive["status"], "expired")
        self.assertTrue(archive["expired_at"].startswith("2027-04-01"))
        self.assertEqual(archive["observations"][0]["status"],
                         "expired")
        self.assertIsNotNone(self.store.get_observation("obs:fresh"))

    def test_reserved_and_open_ownership_survive_ttl(self):
        reserved_id = self.make_cluster(
            "obs:reserved", "reserved signal", "agent:a")
        reserved = self.tools._reserve_dispatch(
            reserved_id, "Investigate reserved", "concrete")
        open_id = self.make_cluster(
            "obs:open", "open signal", "agent:b")
        self.dispatch_cluster(open_id)
        self.store.set_clock("2027-12-01T12:00:00+00:00")
        self.assertEqual(self.store.expire_due()["clusters"], 0)
        recovered = self.dispatch_cluster(
            reserved_id, "Investigate reserved", "concrete")
        self.assertTrue(recovered["reused_reservation"])
        self.assertEqual(recovered["idempotency_key"],
                         reserved["idempotency_key"])
        self.observe("obs:late", "open signal confirmed again",
                     "agent:c")
        self.tools._join_cluster("obs:late", open_id, "late evidence")
        self.assertEqual(
            self.dispatch_cluster(open_id)["decision"], "already_open")
        self.assertEqual(self.workflow.created_count, 2)

    def test_pending_observation_backlog_rule_and_restart(self):
        self.observe("obs:pending", "pending helper unused", "agent:a")
        self.reopen("2027-03-01T12:00:00+00:00")
        self.assertEqual(self.tools.outstanding_counts()["unclustered"], 1)
        self.assertIsNotNone(self.store.get_observation("obs:pending"))
        self.store.set_clock("2027-04-01T12:00:00+00:00")
        self.assertIsNone(self.store.get_observation("obs:pending"))
        self.assertEqual(self.tools.outstanding_counts()["unclustered"], 0)
        result = AgenticConsolidator(
            self.store, ScriptedModel([]),
            workflow_system=self.workflow).run()
        self.assertEqual(result["model_calls"], 0)
        archive = self.store.get_observation_archive("obs:pending")
        self.assertEqual(archive["status"], "expired")
        self.assertIsNone(archive["cluster_id"])
        self.assertEqual(self.store.expire_due(),
                         {"clusters": 0, "observations": 0})

    def test_external_weekly_refresh_silence_late_and_reuse(self):
        key = {"external_namespace": "flag-removal",
               "external_link_id": "enable_legacy_scheduler"}
        first = self.observe(
            "obs:scan-1", "enable_legacy_scheduler removal candidate",
            "workflow:flag-removal",
            confirmed_at="2027-01-01T12:00:00+00:00", **key)
        for day in (8, 15, 22):
            replay = self.observe(
                f"obs:scan-{day}", "changed wording must not replace",
                "workflow:other",
                confirmed_at=f"2027-01-{day:02d}T12:00:00+00:00",
                **key)
            self.assertTrue(replay["already_inserted"])
            self.assertTrue(replay["refreshed"])
            self.assertEqual(replay["id"], "obs:scan-1")
            self.assertEqual(replay["cluster_id"], first["cluster_id"])
        cluster = self.store.get_cluster(first["cluster_id"])
        self.assertEqual(cluster["reinforcement"], 1)
        self.assertEqual(cluster["distinct_authors"], 1)
        self.assertTrue(cluster["expires_at"].startswith("2027-04-22"))
        observation = self.store.get_observation("obs:scan-1")
        self.assertEqual(observation["author"], "workflow:flag-removal")
        self.assertIn("removal candidate", observation["text"])

        self.store.set_clock("2027-01-29T12:00:00+00:00")
        duplicate = self.observe(
            "obs:retry", "enable_legacy_scheduler removal candidate",
            "workflow:flag-removal",
            confirmed_at="2027-01-22T12:00:00+00:00", **key)
        self.assertFalse(duplicate["refreshed"])
        older = self.observe(
            "obs:older", "enable_legacy_scheduler removal candidate",
            "workflow:flag-removal",
            confirmed_at="2027-01-15T12:00:00+00:00", **key)
        self.assertFalse(older["refreshed"])
        self.assertTrue(self.store.get_cluster(
            first["cluster_id"])["expires_at"].startswith("2027-04-22"))

        self.store.set_clock("2027-04-22T12:00:00+00:00")
        self.assertIsNone(self.store.get_cluster(first["cluster_id"]))
        self.store.set_clock("2027-06-01T12:00:00+00:00")
        late = self.observe(
            "obs:late-retry", "enable_legacy_scheduler removal candidate",
            "workflow:flag-removal",
            confirmed_at="2027-01-22T12:00:00+00:00", **key)
        self.assertTrue(late["stale_delivery"])
        self.assertFalse(self.store.exists_by_external_link(
            "flag-removal", "enable_legacy_scheduler"))
        fresh = self.observe(
            "obs:scan-june", "enable_legacy_scheduler removal candidate",
            "workflow:flag-removal",
            confirmed_at="2027-06-01T12:00:00+00:00", **key)
        self.assertFalse(fresh["already_inserted"])
        self.assertNotEqual(fresh["cluster_id"], first["cluster_id"])
        dispatched = self.dispatch_cluster(
            fresh["cluster_id"], "Investigate scheduler flag",
            "fresh scan")
        self.assertEqual(dispatched["epoch"], 1)
        archive = self.store.get_external_link_archive(
            "flag-removal", "enable_legacy_scheduler")
        self.assertEqual(len(archive["identities"]), 2)

    def test_external_refresh_preserves_terminal_state_no_trigger(self):
        key = {"external_namespace": "flag-removal",
               "external_link_id": "legacy_flag"}
        linked = self.observe(
            "obs:key", "legacy_flag removal candidate", "workflow:flags",
            confirmed_at="2027-01-01T12:00:00+00:00", **key)
        self.observe("obs:independent", "legacy_flag looks unused",
                     "agent:a")
        self.tools._join_cluster(
            "obs:independent", linked["cluster_id"], "reinforcement")
        first = self.dispatch_cluster(linked["cluster_id"])
        outcome = self.store.record_workflow_outcome(
            first["dispatch_id"], "completed", "workflow-system",
            disposition="no_action", reason="permanent for now",
            at="2027-01-05T12:00:00+00:00")
        for month in ("02", "03", "04", "05"):
            self.store.set_clock(f"2027-{month}-01T12:00:00+00:00")
            replay = self.observe(
                f"obs:refresh-{month}", "different scan wording",
                "workflow:other",
                confirmed_at=f"2027-{month}-01T12:00:00+00:00", **key)
            self.assertTrue(replay["refreshed"])
        cluster = self.store.get_cluster(linked["cluster_id"])
        self.assertEqual(cluster["reinforcement"], 2)
        self.assertEqual(cluster["distinct_authors"], 2)
        self.assertEqual(cluster["cooldown_until"],
                         outcome["cooldown_until"])
        self.assertEqual(cluster["decision_state"], "decided")
        self.assertEqual(
            self.tools.outstanding_counts()["awaiting_judgment"], 0)
        blocked = self.dispatch_cluster(
            linked["cluster_id"], "Investigate again",
            "rescan only")
        self.assertEqual(blocked["decision"],
                         "insufficient_recurrence")
        self.assertEqual(self.workflow.created_count, 1)

    def _closed_cluster(self, disposition):
        cluster_id = self.make_cluster()
        first = self.dispatch_cluster(cluster_id)
        self.store.record_workflow_outcome(
            first["dispatch_id"], "completed", "workflow-system",
            disposition=disposition, reason="closed for recurrence test",
            at="2027-01-05T12:00:00+00:00")
        return cluster_id

    def _join_confirmed(self, oid, cluster_id, confirmed_at):
        self.observe(
            oid, f"legacy_status_code evidence {oid}", "agent:b",
            confirmed_at=confirmed_at)
        self.tools._join_cluster(
            oid, cluster_id, "recurrence evidence")

    def test_recurrence_uses_source_confirmation_after_no_action(self):
        cluster_id = self._closed_cluster("no_action")
        # Confirmed Jan 3, delivered/joined Feb 10 after cooldown:
        # predates Jan 5 closure, so zero recurrence credit.
        self.store.set_clock("2027-02-10T12:00:00+00:00")
        self._join_confirmed(
            "obs:earlier", cluster_id, "2027-01-03T12:00:00+00:00")
        blocked = self.dispatch_cluster(cluster_id)
        self.assertEqual(blocked["decision"],
                         "insufficient_recurrence")
        self.assertEqual(blocked["new_observations_since_outcome"], 0)
        self.assertEqual(self.store.db.execute(
            "SELECT COUNT(*) FROM dispatches").fetchone()[0], 1)
        # Equal to outcome is not strictly later.
        self._join_confirmed(
            "obs:equal", cluster_id, "2027-01-05T12:00:00+00:00")
        blocked = self.dispatch_cluster(cluster_id)
        self.assertEqual(blocked["decision"],
                         "insufficient_recurrence")
        self.assertEqual(self.workflow.created_count, 1)
        # Genuinely later source evidence passes; dispatch remains
        # the agent's choice, exercised here explicitly.
        self._join_confirmed(
            "obs:later", cluster_id, "2027-01-06T12:00:00+00:00")
        dispatched = self.dispatch_cluster(cluster_id)
        self.assertEqual(dispatched["epoch"], 2)
        self.assertEqual(self.workflow.created_count, 2)

    def test_recurrence_after_done_requires_two_later_confirmations(self):
        cluster_id = self._closed_cluster("done")
        self.store.set_clock("2027-02-10T12:00:00+00:00")
        self._join_confirmed(
            "obs:earlier", cluster_id, "2027-01-03T12:00:00+00:00")
        self._join_confirmed(
            "obs:equal", cluster_id, "2027-01-05T12:00:00+00:00")
        self._join_confirmed(
            "obs:later-1", cluster_id, "2027-01-06T12:00:00+00:00")
        self.store.set_clock("2027-04-05T12:00:00+00:00")
        blocked = self.dispatch_cluster(cluster_id)
        self.assertEqual(blocked["decision"],
                         "insufficient_recurrence")
        self.assertEqual(blocked["new_observations_since_outcome"], 1)
        self.assertEqual(blocked["needed"], 2)
        self.assertEqual(self.store.db.execute(
            "SELECT COUNT(*) FROM dispatches").fetchone()[0], 1)
        self._join_confirmed(
            "obs:later-2", cluster_id, "2027-01-07T12:00:00+00:00")
        dispatched = self.dispatch_cluster(cluster_id)
        self.assertEqual(dispatched["epoch"], 2)

    def test_receipt_replay_after_expiry_strips_identity(self):
        self.observe("obs:stale", "stale helper unused", "agent:a")
        self.observe("obs:control", "control helper unused", "agent:b")
        decisions = [
            {"ref": "stale", "observation_ids": ["obs:stale"],
             "action": "create", "summary": "stale helper unused",
             "disposition": "defer", "rationale": "weak"},
            {"ref": "control", "observation_ids": ["obs:control"],
             "action": "create", "summary": "control helper unused",
             "disposition": "defer", "rationale": "weak"}]
        first = self.tools.submit_decisions(
            decisions, batch_id="receipt-expiry")
        stale_id = first["refs"]["stale"]
        control_id = first["refs"]["control"]
        # Keep only the control active past the stale cluster's
        # April 1 evidence deadline.
        self.store.set_clock("2027-03-15T12:00:00+00:00")
        self.observe("obs:control-fresh",
                     "control helper still unused", "agent:c")
        self.tools._join_cluster(
            "obs:control-fresh", control_id, "fresh control evidence")
        before = (
            self.store.db.execute(
                "SELECT COUNT(*) FROM clusters").fetchone()[0],
            self.store.db.execute(
                "SELECT COUNT(*) FROM dispatches").fetchone()[0],
            self.workflow.created_count)
        self.store.set_clock("2027-05-01T12:00:00+00:00")
        replay = self.tools.submit_decisions(
            decisions, batch_id="receipt-expiry")
        self.assertEqual(
            [r["status"] for r in replay["receipts"]],
            ["already_applied"] * len(replay["receipts"]))
        self.assertEqual(replay["refs"], {"control": control_id})
        self.assertNotIn(stale_id, json.dumps(replay))
        self.assertNotIn(
            stale_id, json.dumps(summarize_result(replay)))
        self.assertIn(control_id, json.dumps(summarize_result(replay)))
        after = (
            self.store.db.execute(
                "SELECT COUNT(*) FROM clusters").fetchone()[0],
            self.store.db.execute(
                "SELECT COUNT(*) FROM dispatches").fetchone()[0],
            self.workflow.created_count)
        self.assertEqual(after, before)

    def test_migration_removes_lifetime_unique_and_reuses_key(self):
        self.store.close()
        os.remove(self.db_path)
        raw = sqlite3.connect(self.db_path)
        raw.executescript("""
CREATE TABLE observations(
  id TEXT PRIMARY KEY, text TEXT NOT NULL, author TEXT NOT NULL,
  author_kind TEXT NOT NULL DEFAULT 'agent',
  provenance_json TEXT NOT NULL DEFAULT '{}',
  embedding BLOB, embedding_model TEXT,
  status TEXT NOT NULL DEFAULT 'active', cluster_id TEXT,
  repository TEXT, revision TEXT, path TEXT, location_kind TEXT,
  line_range TEXT, symbol TEXT, task_context TEXT,
  external_namespace TEXT, external_link_id TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(external_namespace, external_link_id));
CREATE TABLE clusters(
  id TEXT PRIMARY KEY, guid TEXT NOT NULL UNIQUE,
  representative_text TEXT NOT NULL, embedding BLOB,
  embedding_model TEXT,
  reinforcement INTEGER NOT NULL DEFAULT 1,
  distinct_authors INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'open',
  decision_state TEXT NOT NULL DEFAULT 'awaiting',
  decision_pending_since TEXT, dispatch_decision TEXT,
  dispatch_decision_reason TEXT, dispatch_decided_at TEXT,
  dispatch_id TEXT, workflow_id TEXT, workflow_state TEXT,
  disposition TEXT, dispatch_epoch INTEGER NOT NULL DEFAULT 0,
  idempotency_key TEXT, dispatch_reserved_epoch INTEGER,
  dispatch_reserved_key TEXT, dispatch_reserved_at TEXT,
  cooldown_until TEXT, expires_at TEXT, next_review_at TEXT,
  outcome_at TEXT, outcome_reason TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE dispatches(
  id TEXT PRIMARY KEY, cluster_id TEXT NOT NULL,
  epoch INTEGER NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL, rationale TEXT,
  observation_ids_json TEXT NOT NULL DEFAULT '[]',
  workflow_id TEXT, workflow_state TEXT NOT NULL DEFAULT 'reserved',
  disposition TEXT, outcome_reason TEXT, next_review_at TEXT,
  reserved_at TEXT NOT NULL, dispatched_at TEXT, outcome_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(cluster_id, epoch));
CREATE TABLE consolidation_operations(
  op_id TEXT PRIMARY KEY, batch_id TEXT, op_index INTEGER,
  kind TEXT, payload_json TEXT, status TEXT, result_json TEXT,
  created_at TEXT, updated_at TEXT);
CREATE TABLE events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  actor TEXT, object_type TEXT, object_id TEXT, action TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX idx_dispatches_cluster
  ON dispatches(cluster_id, epoch);
""")
        embedder = get_embedder("hash")
        blob = embedder.encode(["legacy flag removal candidate"])[0]
        from lite.embeddings import vec_to_blob
        raw.execute(
            "INSERT INTO clusters(id,guid,representative_text,embedding,"
            "embedding_model,status,decision_state,expires_at,"
            "created_at,updated_at) VALUES(?,?,?,?,?,'expired',"
            "'decided',?,?,?)",
            ("cluster:old", "old-guid", "legacy flag removal candidate",
             vec_to_blob(blob), embedder.name,
             "2027-04-01T12:00:00+00:00",
             "2027-01-01T12:00:00+00:00",
             "2027-04-01T12:00:00+00:00"))
        raw.execute(
            "INSERT INTO observations(id,text,author,embedding,"
            "embedding_model,status,cluster_id,external_namespace,"
            "external_link_id,created_at) VALUES(?,?,?,?,?,'active',"
            "?,?,?,?)",
            ("obs:old", "legacy flag removal candidate", "workflow:flags",
             vec_to_blob(blob), embedder.name, "cluster:old",
             "flag-removal", "legacy_flag",
             "2027-01-01T12:00:00+00:00"))
        raw.commit(); raw.close()

        self.store = LiteStore(self.db_path, get_embedder("hash"))
        self.store.set_clock("2027-06-01T12:00:00+00:00")
        self.tools = ConsolidatorTools(self.store, self.workflow)
        table_sql = self.store.db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND "
            "name='observations'").fetchone()[0]
        self.assertNotIn("UNIQUE(external_namespace", table_sql)
        index_sql = self.store.db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND "
            "name='active_external_identity'").fetchone()[0]
        self.assertIn("WHERE status='active'", index_sql)
        migrated_indexes = {
            row[0]: row[1] for row in self.store.db.execute(
                "SELECT name,sql FROM sqlite_master "
                "WHERE type='index' AND name NOT LIKE 'sqlite_%'")}
        self.assertNotIn("idx_dispatches_cluster", migrated_indexes)
        self.assertIn("idx_clusters_active_updated", migrated_indexes)
        self.assertIn("idx_observations_active_created",
                      migrated_indexes)
        self.assertIn("idx_observations_external_history",
                      migrated_indexes)
        self.reopen("2027-06-01T12:00:00+00:00")
        reopened_indexes = {
            row[0]: row[1] for row in self.store.db.execute(
                "SELECT name,sql FROM sqlite_master "
                "WHERE type='index' AND name NOT LIKE 'sqlite_%'")}
        self.assertEqual(reopened_indexes, migrated_indexes)
        fresh = self.observe(
            "obs:new", "legacy flag removal candidate", "workflow:flags",
            confirmed_at="2027-06-01T12:00:00+00:00",
            external_namespace="flag-removal",
            external_link_id="legacy_flag")
        self.assertFalse(fresh["already_inserted"])
        self.assertNotEqual(fresh["cluster_id"], "cluster:old")
        archive = self.store.get_external_link_archive(
            "flag-removal", "legacy_flag")
        self.assertEqual(
            [c["observation"]["id"] for c in archive["identities"]],
            ["obs:old", "obs:new"])

    def test_simultaneous_external_imports_one_active_owner(self):
        self.store.close()
        results, errors = [], []

        def import_once(index):
            store = LiteStore(self.db_path, get_embedder("hash"))
            store.set_clock("2027-01-01T12:00:00+00:00")
            try:
                results.append(store.observe(
                    f"obs:import-{index}", "legacy flag candidate",
                    "workflow:flags",
                    confirmed_at="2027-01-01T12:00:00+00:00",
                    external_namespace="flag-removal",
                    external_link_id="legacy_flag"))
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)
            finally:
                store.close()

        threads = [threading.Thread(target=import_once, args=(i,))
                   for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len({r["id"] for r in results}), 1)
        self.assertEqual(len({r["cluster_id"] for r in results}), 1)
        self.store = LiteStore(self.db_path, get_embedder("hash"))
        self.store.set_clock("2027-01-01T12:00:00+00:00")
        self.tools = ConsolidatorTools(self.store, self.workflow)
        self.assertEqual(self.store.stats()["observations"], 1)
        self.assertEqual(self.store.stats()["clusters"], 1)

class AcceptanceFixtureTest(unittest.TestCase):
    def test_small_fixture_zero_semantic_search(self):
        report = small_fixture(scripted_factory, get_embedder("hash"))
        self.assertTrue(all(report["checks"].values()),
                        report["checks"])

    def test_large_fixture_dispatch_defer_and_opposing(self):
        report = large_fixture(scripted_factory, get_embedder("hash"))
        self.assertTrue(all(report["checks"].values()),
                        report["checks"])


class StructuredProducerTest(StoreTestCase):
    def test_linked_flag_candidates_are_idempotent_and_agent_decided(self):
        flags = [
            ("JK-1", "ramping_flag removal candidate"),
            ("JK-2", "done_flag removal candidate"),
            ("JK-3", "kill_switch is permanent; do not remove"),
        ]
        clusters = {}
        for flag_id, text in flags:
            inserted = self.observe(
                f"obs:{flag_id}", text, "workflow:flag-removal",
                external_namespace="flag-removal",
                external_link_id=flag_id)
            clusters[flag_id] = inserted["cluster_id"]
            replay = self.observe(
                f"obs:{flag_id}-rerun", text, "workflow:flag-removal",
                external_namespace="flag-removal",
                external_link_id=flag_id)
            self.assertTrue(replay["already_inserted"])
        self.assertEqual(self.store.stats()["observations"], 3)
        self.tools._defer(clusters["JK-1"], "rollout still ramping")
        self.dispatch_cluster(
            clusters["JK-2"], "Remove done_flag",
            "rollout complete")
        self.tools._defer(clusters["JK-3"], "permanent kill switch")
        self.assertEqual(self.workflow.created_count, 1)
        self.assertEqual(
            self.store.get_observation_by_external_link(
                "flag-removal", "JK-2")["workflow"]["workflow_state"],
            "open")


if __name__ == "__main__":
    unittest.main()
