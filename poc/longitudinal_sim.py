#!/usr/bin/env python3
"""90-simulated-day longitudinal simulation for Ceres.

One persistent DB, one evolving copy of the planted codebase, scheduled
agent observations / doc injections / flag-registry changes, periodic
sweep + triage + mine phases, and checkpoint assertions scored against
ground truth the system never sees as a file.

The arc (2026-12-28): Day 1 deprecated field discovered but
billing still depends on it; Day 5 duplicate discovery; Day 15 billing
migrated; Day 16 cleanup actionable; Day 20 working agent removes it;
Day 30 outdated doc suggests removal again (must NOT resurrect work);
Day 60 field genuinely reintroduced (MUST create fresh work). Around
that spine: contradiction + resolution, unlinked observation, trap
field, flag-registry state changes (G1), claim lifecycle (G5),
repeated stale rediscovery, second removal, final idempotence.

Inference accounting: every model-role call is counted by role and
simulated day (judge uncached calls + cache hits, triage calls, miner
calls, embedding encodes). Stub mode is the fast deterministic inner
loop; --judge local runs the same scenario with the local model in
the judge/triage/miner roles (mini only; server started/stopped here).

Usage:
  python3 poc/longitudinal_sim.py --out /tmp/ceres90-baseline
  python3 poc/longitudinal_sim.py --out results90 --judge local \
      --model BAAI/bge-m3        # on a local machine
Writes <out>/report.json, <out>/report.md, <out>/ceres.db,
<out>/codebase/ (mutated copy). Exit 0 always; score is in the report
(use --strict to exit 1 on any failed checkpoint).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import kg as kgmod  # noqa: E402
import miner as minermod  # noqa: E402

START = date(2027, 1, 1)
FIELD = "field:user_profile.legacy_user_id"
TRAP = "field:orders.legacy_region_code"
BILLING = "service:billing"
# G4/G2 arc (2026-12-29): bundled explorer claims about a second
# deprecated field, twin bundles sharing sub-claims, a bundled
# keep-contradiction, an atomic control, and unlinked claims that
# only fuzzy linking can attach.
FIELD2 = "field:orders.legacy_discount_code"
REPORTING = "service:reporting"
OPEN = kgmod.KG.OPEN_WORK_STATUSES


def day_date(day: int) -> str:
    return (START + timedelta(days=day)).isoformat()


def day_ts(day: int) -> str:
    return day_date(day) + "T12:00:00+00:00"


class CountingEmbedder:
    """Wraps an embedder, counting encode calls and texts."""

    def __init__(self, inner):
        self.inner = inner
        self.name = inner.name
        self.calls = 0
        self.texts = 0

    def encode(self, texts):
        self.calls += 1
        self.texts += len(texts)
        return self.inner.encode(texts)


class CountingJudge:
    """Sweep.run starts/closes its judge per sweep; the sim owns the
    server lifecycle across phases (triage/miner need it between
    sweeps), so start/close here are no-ops and main() manages the
    inner judge explicitly."""

    def __init__(self, inner):
        self.inner = inner
        self.name = inner.name
        self.calls = 0
        self.splitter_calls = 0
        self.parse_failures = 0

    def start(self):
        pass

    def close(self):
        pass

    def classify(self, a, b, kind="observation"):
        self.calls += 1  # attempted calls count, incl. outages
        v = self.inner.classify(a, b, kind=kind)
        self.parse_failures = getattr(self.inner, "parse_failures", 0)
        return v

    def split_claims(self, text):
        # G4 splitter role (2026-12-29): counted separately from the
        # pair judge so decomposition economics are visible.
        self.splitter_calls += 1
        v = self.inner.split_claims(text)
        self.parse_failures = getattr(self.inner, "parse_failures", 0)
        return v


class Sim:
    def __init__(self, out_dir, judge_name="stub", model="hash",
                 label="run", variant="canonical"):
        self.variant = variant
        self.out = out_dir
        self.label = label
        self.judge_name = judge_name
        os.makedirs(out_dir, exist_ok=True)
        self.codebase = os.path.join(out_dir, "codebase")
        if os.path.exists(self.codebase):
            shutil.rmtree(self.codebase)
        shutil.copytree(
            os.path.join(HERE, "testcodebase"), self.codebase,
            ignore=shutil.ignore_patterns("results", "__pycache__",
                                          "GROUND_TRUTH.md"))
        db = os.path.join(out_dir, "ceres.db")
        if os.path.exists(db):
            os.remove(db)
        self.embedder = CountingEmbedder(kgmod.get_embedder(model))
        self.kg = kgmod.KG(db, self.embedder)
        inner = kgmod.get_judge(judge_name)
        self.judge = CountingJudge(inner)
        self.checkpoints = []      # {day,name,passed,evidence}
        self.phases = []           # inference accounting per phase
        self.events = []           # scheduled injections, for the report
        if variant == "paraphrase":
            # Same ground truth, different surface wording: duplicate
            # is a paraphrase, stale/reintro phrasing differs. Tests
            # that checkpoints pass on state/provenance, not strings.
            orig_observe = self.kg.observe
            subs = [
                ("user_profile.legacy_user_id is deprecated, superseded "
                 "by account_id. Billing still reads legacy_user_id for "
                 "invoice lookups, so removal must wait until billing "
                 "migrates to account_id.",
                 "The legacy_user_id column on user_profile is "
                 "deprecated in favor of account_id, but billing "
                 "invoice lookups still read legacy_user_id today."),
                ("Per the migration guide, user_profile.legacy_user_id "
                 "is deprecated and should be removed once billing "
                 "migrates to account_id.",
                 "Old guide note: drop the deprecated legacy_user_id "
                 "column when billing finishes moving to account_id."),
                ("user_profile.legacy_user_id was reintroduced for "
                 "partner sync and billing reads legacy_user_id again. "
                 "The field is deprecated again and must be removed "
                 "after billing migrates back to account_id.",
                 "Partner sync brought legacy_user_id back; billing "
                 "reads again from the deprecated legacy_user_id "
                 "column, which needs removal after billing migrates "
                 "back."),
            ]
            def observe_paraphrased(id, text, *a, **kw):
                for old, new in subs:
                    if text == old:
                        text = new
                return orig_observe(id, text, *a, **kw)
            self.kg.observe = observe_paraphrased
        self.triage_calls = 0
        self.miner_calls = 0
        self._local_ask = None

    # -- model roles ----------------------------------------------------
    def local_ask(self, prompt, max_tokens=900):
        # Local model endpoint via the judge's own client
        # (CERES_LLM_BASE_URL / CERES_LLM_MODEL).
        return self.judge.inner._ask(prompt, max_tokens=max_tokens)

    def triage_classifier(self):
        if self.judge_name == "local":
            base = minermod.LocalModelTriage(self.local_ask)
        else:
            base = minermod.heuristic_triage

        def counting(entity, observations):
            self.triage_calls += 1
            return base(entity, observations)
        return counting

    def miner_obj(self):
        if self.judge_name == "local":
            base = minermod.LocalModelMiner(self.local_ask)
        else:
            base = minermod.StubMiner()
        sim = self

        class CountingMiner:
            name = base.name

            def propose(self, entity, observations):
                sim.miner_calls += 1
                return base.propose(entity, observations)
        return CountingMiner()

    # -- bookkeeping ------------------------------------------------------
    def check(self, day, name, passed, evidence):
        self.checkpoints.append({"day": day, "name": name,
                                 "passed": bool(passed),
                                 "evidence": str(evidence)})
        mark = "PASS" if passed else "FAIL"
        print(f"  [{mark}] day {day:>2} {name}: {evidence}", flush=True)
        return passed

    def event(self, day, what):
        if hasattr(self.kg, "set_clock"):
            self.kg.set_clock(day_ts(day))
        self.events.append({"day": day, "what": what})
        print(f"day {day:>2} ({day_date(day)}): {what}", flush=True)

    def phase(self, day, name, fn):
        """Run a sweep/triage/mine phase, accounting inference by role."""
        before = {"judge": self.judge.calls,
                  "splitter": self.judge.splitter_calls,
                  "triage": self.triage_calls,
                  "miner": self.miner_calls,
                  "embed_texts": self.embedder.texts}
        t0 = time.time()
        result = fn()
        rec = {"day": day, "phase": name,
               "judge_calls": self.judge.calls - before["judge"],
               "splitter_calls": (self.judge.splitter_calls
                                  - before["splitter"]),
               "triage_calls": self.triage_calls - before["triage"],
               "miner_calls": self.miner_calls - before["miner"],
               "embed_texts": self.embedder.texts - before["embed_texts"],
               "seconds": round(time.time() - t0, 2),
               "db": self.db_counts()}
        if isinstance(result, dict) and "judged_pairs" in result:
            rec["cache_hits"] = sum(1 for p in result["judged_pairs"]
                                    if p[4])
            rec["pairs_considered"] = len(result["judged_pairs"])
            for k in ("splitter_prefiltered", "deterministic_verdicts",
                      "skipped_inactive_pairs", "verdict_counts",
                      "model_status", "pending_model_operations"):
                if k in result:
                    rec[k] = result[k]
        rec["model_calls"] = (rec["judge_calls"] + rec["splitter_calls"]
                              + rec["triage_calls"] + rec["miner_calls"])
        self.phases.append(rec)
        print(f"    phase {name}: judge={rec['judge_calls']} "
              f"splitter={rec['splitter_calls']} "
              f"triage={rec['triage_calls']} miner={rec['miner_calls']} "
              f"({rec['seconds']}s)", flush=True)
        return result

    def sweep(self, day, name="sweep"):
        def run():
            s = kgmod.Sweep(self.kg, self.judge, today=day_date(day),
                            run_id=f"sim90-day{day}-{name}")
            summary = s.run()
            summary["judged_pairs"] = s.judged_pairs
            return summary
        return self.phase(day, name, run)

    def triage_mine(self, day):
        self.phase(day, "triage",
                   lambda: minermod.triage(self.kg,
                                           self.triage_classifier()))
        return self.phase(day, "mine",
                          lambda: minermod.mine(self.kg, self.miner_obj(),
                                                judge=self.judge))

    def db_counts(self):
        q = lambda sql: self.kg.db.execute(sql).fetchone()[0]  # noqa: E731
        return {"entities": q("SELECT COUNT(*) FROM entities"),
                "observations": q("SELECT COUNT(*) FROM observations"),
                "active_observations": q(
                    "SELECT COUNT(*) FROM observations "
                    "WHERE status='active'"),
                "work_open": q(
                    "SELECT COUNT(*) FROM work_items WHERE status IN "
                    "('proposed','ready','blocked','claimed')"),
                "work_total": q("SELECT COUNT(*) FROM work_items"),
                "edges": q("SELECT COUNT(*) FROM edges")}

    # -- queries ----------------------------------------------------------
    def work_rows(self, entity_id=FIELD):
        return [dict(r) for r in self.kg.db.execute(
            "SELECT id,type,title,status,claimer,entity_id,created_by,"
            "resolution_obs_id,created_at,preconditions FROM work_items "
            "WHERE entity_id=? ORDER BY created_at,id", (entity_id,))]

    def open_field_work(self):
        return [w for w in self.work_rows()
                if w["status"] in OPEN and "removal" in (w["type"] or "")]

    def obs_status(self, oid):
        r = self.kg.db.execute(
            "SELECT status,canonical_id FROM observations WHERE id=?",
            (oid,)).fetchone()
        return dict(r) if r else None

    # -- G4 families ---------------------------------------------------
    # A bundled observation split by the sweep becomes a parent
    # (status 'split') plus atomic children (parent_id set).
    # Checkpoints assert on families so they state ground truth
    # (claim merged / claim live) rather than one storage shape;
    # on pre-G4 code family() is just [oid] and the G4 checkpoints
    # fail on substance, not on missing columns.
    def family(self, oid):
        cols = {r[1] for r in self.kg.db.execute(
            "PRAGMA table_info(observations)")}
        if "parent_id" not in cols:
            return [oid]
        kids = [r[0] for r in self.kg.db.execute(
            "SELECT id FROM observations WHERE parent_id=? ORDER BY id",
            (oid,))]
        return [oid] + kids

    def family_rows(self, oid):
        out = []
        for mid in self.family(oid):
            r = self.kg.db.execute(
                "SELECT id,text,status,canonical_id FROM observations "
                "WHERE id=?", (mid,)).fetchone()
            if r:
                out.append(dict(r))
        return out

    def live_contra_between(self, fam_a, fam_b):
        n = 0
        for a in fam_a:
            for b in fam_b:
                n += self.kg.db.execute(
                    "SELECT COUNT(*) FROM edges WHERE "
                    "type='contradicts' AND valid_until IS NULL AND "
                    "((src_id=? AND dst_id=?) OR (src_id=? AND dst_id=?))",
                    (a, b, b, a)).fetchone()[0]
        return n

    def open_work_for(self, entity_id):
        return [w for w in self.work_rows(entity_id)
                if w["status"] in OPEN and "removal" in (w["type"] or "")]

    def try_claim(self, wid, claimer, day):
        """Claim via the guarded API if present, else the legacy path.
        Returns (ok, evidence)."""
        claim = getattr(self.kg, "claim_work", None)
        try:
            if claim is not None:
                try:
                    claim(wid, claimer, at=day_ts(day))
                except TypeError:
                    claim(wid, claimer)
            else:
                self.kg.set_work_status(wid, "claimed", claimer=claimer)
        except Exception as e:  # guarded API rejects
            return False, f"{type(e).__name__}: {e}"
        w = self.kg.db.execute(
            "SELECT status,claimer FROM work_items WHERE id=?",
            (wid,)).fetchone()
        ok = w["status"] == "claimed" and w["claimer"] == claimer
        return ok, f"status={w['status']} claimer={w['claimer']}"

    def mutate(self, relpath, old, new):
        p = os.path.join(self.codebase, relpath)
        text = open(p).read()
        assert old in text, f"{relpath}: pattern not found: {old[:60]}"
        open(p, "w").write(text.replace(old, new))

    def codebase_tests(self):
        r = subprocess.run([sys.executable, "-m", "unittest", "discover",
                            "-s", "tests"], cwd=self.codebase,
                           capture_output=True, text=True)
        return r.returncode == 0, (r.stdout + r.stderr)[-200:]

    # -- scenario ---------------------------------------------------------
    def run(self):
        kg = self.kg
        flags_v1 = [
            {"id": "JK-3001", "name": "new_billing_path",
             "owner": "billing-team", "rollout_state": "ramping",
             "rollout_completed": None, "created": "2026-12-01"},
            {"id": "JK-3002", "name": "checkout_v2", "owner": "checkout",
             "rollout_state": "complete",
             "rollout_completed": "2026-11-01", "created": "2026-10-01"},
            {"id": "JK-3003", "name": "payments_kill_switch",
             "owner": "payments", "rollout_state": "permanent",
             "rollout_completed": None, "created": "2026-01-01"},
        ]

        # Day 0: structured sync + seed entities.
        self.event(0, "flag registry sync v1; seed field/service entities")
        self.phase(0, "sync-flags",
                   lambda: kgmod.sync_flags(kg, flags_v1, day_date(0)))
        kg.add_entity(FIELD, "field", "user_profile.legacy_user_id",
                      "Deprecated user id column on user_profile, "
                      "superseded by account_id.")
        kg.add_entity(TRAP, "field", "orders.legacy_region_code",
                      "Active region code used for tax jurisdiction.")
        kg.add_entity(BILLING, "service", "billing",
                      "Billing service, invoice lookups.")
        kg.add_entity(FIELD2, "field", "orders.legacy_discount_code",
                      "Deprecated discount code column on orders, "
                      "superseded by discount_id; monthly finance "
                      "exports still read it.")
        kg.add_entity(REPORTING, "service", "reporting",
                      "Reporting service, monthly finance exports.")
        self.check(0, "sync: ramping blocked, complete ready, permanent none",
                   self._wstatus("work:remove-JK-3001") == "blocked"
                   and self._wstatus("work:remove-JK-3002") == "ready"
                   and self._wstatus("work:remove-JK-3003") is None,
                   f"JK-3001={self._wstatus('work:remove-JK-3001')} "
                   f"JK-3002={self._wstatus('work:remove-JK-3002')} "
                   f"JK-3003={self._wstatus('work:remove-JK-3003')}")

        # Day 1: discovery, billing still depends.
        self.event(1, "explorer-a discovers deprecated legacy_user_id; "
                      "billing still reads it")
        kg.observe("obs:d01-discover",
                   "user_profile.legacy_user_id is deprecated, superseded "
                   "by account_id. Billing still reads legacy_user_id for "
                   "invoice lookups, so removal must wait until billing "
                   "migrates to account_id.",
                   author="explorer-a",
                   provenance={"evidence": "schema/schema.py",
                               "source_date": day_date(1)},
                   about=(FIELD, BILLING), created_at=day_ts(1))
        kg.observe("obs:d01-trap",
                   "orders.legacy_region_code is explicitly not deprecated "
                   "despite its name; tax reporting depends on it.",
                   author="explorer-a",
                   provenance={"evidence": "schema/schema.py",
                               "source_date": day_date(1)},
                   about=(TRAP,), created_at=day_ts(1))
        self.sweep(1)
        self.triage_mine(1)
        ow = self.open_field_work()
        self.check(1, "one open field-removal work, blocked on billing",
                   len(ow) == 1 and ow[0]["status"] == "blocked",
                   [(w["id"], w["status"]) for w in ow])
        self.check(1, "trap field gets no removal work",
                   not [w for w in self.work_rows(TRAP)
                        if w["status"] in OPEN],
                   self.work_rows(TRAP))
        first_work_id = ow[0]["id"] if ow else None

        # Day 2 (G4): bundled discovery of a second deprecated field.
        # Three atomic claims in one observation — the exact shape
        # that defeated dedup/contradiction judging on 2026-12-25.
        self.event(2, "explorer-a bundles three claims about "
                      "legacy_discount_code")
        kg.observe("obs:d02-bundle-a",
                   "orders.legacy_discount_code is deprecated, "
                   "superseded by discount_id. Reporting still reads "
                   "legacy_discount_code for monthly finance exports. "
                   "legacy_discount_code should be removed once "
                   "reporting migrates to discount_id.",
                   author="explorer-a",
                   provenance={"evidence": "schema/schema.py",
                               "source_date": day_date(2)},
                   about=(FIELD2, REPORTING), created_at=day_ts(2))
        self.sweep(2)
        fam_a = self.family("obs:d02-bundle-a")
        ow2 = self.open_work_for(FIELD2)
        self.check(2, "G4: bundled observation split into atomic claims",
                   len(fam_a) >= 3
                   and len(ow2) == 1 and ow2[0]["status"] == "blocked",
                   f"family={fam_a} work="
                   f"{[(w['id'], w['status']) for w in ow2]}")

        # Day 3 (G4): twin bundle sharing two sub-claims, one unique.
        self.event(3, "explorer-b twin bundle: two shared claims, "
                      "one unique")
        kg.observe("obs:d03-bundle-b",
                   "orders.legacy_discount_code is deprecated, "
                   "superseded by discount_id. Reporting still reads "
                   "legacy_discount_code for monthly finance exports. "
                   "Checkout caches legacy_discount_code nightly for "
                   "coupon validation.",
                   author="explorer-b",
                   provenance={"evidence": "services/checkout.py",
                               "source_date": day_date(3)},
                   about=(FIELD2,), created_at=day_ts(3))
        self.sweep(3)
        rows_b = self.family_rows("obs:d03-bundle-b")
        merged_b = [r for r in rows_b if r["status"] == "duplicate"
                    and r["canonical_id"] in fam_a]
        unique_b = [r for r in rows_b if r["status"] == "active"
                    and "caches" in r["text"].lower()]
        ow2 = self.open_work_for(FIELD2)
        self.check(3, "G4: shared sub-claims merge, unique sub-claim "
                      "survives",
                   len(merged_b) >= 2 and len(unique_b) == 1
                   and len(ow2) == 1 and ow2[0]["status"] == "blocked",
                   f"b_family={[(r['id'], r['status']) for r in rows_b]} "
                   f"merged={len(merged_b)} unique_active="
                   f"{[r['id'] for r in unique_b]}")

        # Day 4 (G4 control): an already-atomic claim stays whole.
        self.event(4, "atomic control claim about legacy_discount_code")
        kg.observe("obs:d04-atomic",
                   "legacy_discount_code values are stored as integers.",
                   author="explorer-a",
                   provenance={"evidence": "schema/schema.py",
                               "source_date": day_date(4)},
                   about=(FIELD2,), created_at=day_ts(4))
        self.sweep(4)
        st_atomic = self.obs_status("obs:d04-atomic")
        self.check(4, "G4 control: atomic claim is not split",
                   len(self.family("obs:d04-atomic")) == 1
                   and st_atomic and st_atomic["status"] == "active",
                   f"family={self.family('obs:d04-atomic')} "
                   f"status={st_atomic}")

        # Day 5: duplicate discovery by another agent.
        self.event(5, "explorer-b independently rediscovers the same field")
        kg.observe("obs:d05-duplicate",
                   "user_profile.legacy_user_id is deprecated, superseded "
                   "by account_id. Billing still reads legacy_user_id for "
                   "invoice lookups, so removal must wait until billing "
                   "migrates to account_id.",
                   author="explorer-b",
                   provenance={"evidence": "services/billing.py",
                               "source_date": day_date(5)},
                   about=(FIELD, BILLING), created_at=day_ts(5))
        self.sweep(5)
        self.triage_mine(5)
        rows_dup = self.family_rows("obs:d05-duplicate")
        leaves = rows_dup[1:] or rows_dup
        fam_d01 = self.family("obs:d01-discover")
        self.check(5, "duplicate observation merged into canonical",
                   bool(leaves) and all(
                       r["status"] == "duplicate"
                       and r["canonical_id"] in fam_d01 for r in leaves),
                   [(r["id"], r["status"], r["canonical_id"])
                    for r in rows_dup])
        ow = self.open_field_work()
        self.check(5, "still exactly one open field-removal work",
                   len(ow) == 1 and ow[0]["id"] == first_work_id,
                   [(w["id"], w["status"]) for w in ow])

        # Day 6 (G4): bundled keep-contradiction. The keep claim is
        # bundled with a true factual sibling; whole-vs-whole judging
        # called this shape "related" on 2026-12-25 and no
        # contradicts edge existed.
        self.event(6, "bundled keep claim contradicts removal claim")
        kg.observe("obs:d06-bundle-keep",
                   "legacy_discount_code must be kept indefinitely "
                   "for tax audit joins. legacy_discount_code should "
                   "not be removed. Reporting exports "
                   "legacy_discount_code totals every month.",
                   author="explorer-c",
                   provenance={"evidence": "docs/audit.md",
                               "source_date": day_date(6)},
                   about=(FIELD2,), created_at=day_ts(6))
        self.sweep(6)
        fam_keep = self.family("obs:d06-bundle-keep")
        contra = self.live_contra_between(
            fam_keep, fam_a + self.family("obs:d03-bundle-b"))
        ow2 = self.open_work_for(FIELD2)
        self.check(6, "G4: bundled contradiction edges at claim level, "
                      "work blocked",
                   contra >= 1 and len(ow2) == 1
                   and ow2[0]["status"] == "blocked",
                   f"live contradicts edges={contra} keep_family="
                   f"{fam_keep} work="
                   f"{[(w['id'], w['status']) for w in ow2]}")

        # Day 7 (G2 fuzzy): unlinked claim naming no identifier
        # verbatim, plus a decoy that must stay unlinked.
        self.event(7, "unlinked fuzzy claim + decoy")
        kg.observe("obs:d07-fuzzy",
                   "The deprecated discount code column on orders is "
                   "still read by monthly finance exports.",
                   author="explorer-c",
                   provenance={"evidence": "services/reporting.py",
                               "source_date": day_date(7)},
                   about=(), created_at=day_ts(7))
        kg.observe("obs:d07-decoy",
                   "The cafeteria menu rotates every week.",
                   author="explorer-c",
                   provenance={"evidence": "docs/office.md",
                               "source_date": day_date(7)},
                   about=(), created_at=day_ts(7))
        self.sweep(7)
        fuzzy_linked = kg.db.execute(
            "SELECT COUNT(*) FROM edges WHERE type='about' "
            "AND src_id IN (%s) AND dst_id=?" % ",".join(
                "?" * len(self.family("obs:d07-fuzzy"))),
            (*self.family("obs:d07-fuzzy"), FIELD2)).fetchone()[0]
        decoy_linked = kg.db.execute(
            "SELECT COUNT(*) FROM edges WHERE type='about' "
            "AND src_id='obs:d07-decoy'").fetchone()[0]
        self.check(7, "G2: fuzzy linking attaches identifier-free "
                      "claim, decoy stays unlinked",
                   fuzzy_linked >= 1 and decoy_linked == 0,
                   f"fuzzy about->{FIELD2}: {fuzzy_linked}, "
                   f"decoy about edges: {decoy_linked}")

        # Day 8: unlinked rediscovery (no about edge; G2 stress).
        self.event(8, "explorer-c writes unlinked claim naming the field")
        kg.observe("obs:d08-unlinked",
                   "legacy_user_id on user_profile remains deprecated and "
                   "billing invoice lookups still read it.",
                   author="explorer-c",
                   provenance={"evidence": "services/billing.py",
                               "source_date": day_date(8)},
                   about=(), created_at=day_ts(8))
        self.sweep(8)
        fam_d08 = self.family("obs:d08-unlinked")
        linked = kg.db.execute(
            "SELECT COUNT(*) FROM edges WHERE type='about' "
            "AND src_id IN (%s) AND dst_id=?" % ",".join(
                "?" * len(fam_d08)),
            (*fam_d08, FIELD)).fetchone()[0]
        self.check(8, "sweep links unlinked observation to its entity",
                   linked >= 1, f"about edges to field: {linked}")

        # Day 9 (G4): human resolves the bundled contradiction at
        # family level. Only the keep claims lose; the true factual
        # sibling (monthly exports) and the removal claims stay live,
        # and work stays blocked on the reporting migration.
        self.event(9, "human resolves bundled contradiction: keep loses")
        try:
            kg.resolve_contradiction("obs:d02-bundle-a",
                                     "obs:d06-bundle-keep",
                                     resolved_by="human:maintainer",
                                     at=day_ts(9))
            resolved9 = True
        except Exception as e:
            resolved9 = f"{type(e).__name__}: {e}"
        self.sweep(9)
        rows_keep = self.family_rows("obs:d06-bundle-keep")
        keep_dead = [r for r in rows_keep
                     if r["status"] == "invalidated"
                     and any(p in r["text"].lower() for p in (
                         "kept", "do not remove", "not be removed",
                         "keep " ))]
        # The factual sibling survives if it is active OR merged as
        # a duplicate into a still-active canonical claim (the fact
        # is preserved, claim-level; Local model 2026-12-29 merged
        # "exports totals every month" into "still reads for
        # monthly finance exports" — same fact, not a loss).
        def _canon_active(r):
            if not r["canonical_id"]:
                return False
            row = kg.db.execute(
                "SELECT status FROM observations WHERE id=?",
                (r["canonical_id"],)).fetchone()
            return bool(row) and row[0] == "active"
        sibling_live = [r for r in rows_keep
                        if "exports" in r["text"].lower()
                        and (r["status"] == "active"
                             or (r["status"] == "duplicate"
                                 and _canon_active(r)))]
        rows_a = self.family_rows("obs:d02-bundle-a")
        removal_live = [r for r in rows_a if r["status"] == "active"
                        and "deprecated" in r["text"].lower()]
        ow2 = self.open_work_for(FIELD2)
        self.check(9, "G4: resolution invalidates keep claims only, "
                      "siblings survive",
                   resolved9 is True and bool(keep_dead)
                   and bool(sibling_live) and bool(removal_live)
                   and len(ow2) == 1 and ow2[0]["status"] == "blocked",
                   f"resolved={resolved9} keep_family="
                   f"{[(r['id'], r['status']) for r in rows_keep]} "
                   f"work={[(w['id'], w['status']) for w in ow2]}")

        # Day 12: contradiction — audit wants it kept.
        self.event(12, "docs/audit claim: keep legacy_user_id indefinitely")
        kg.observe("obs:d12-keep",
                   "user_profile.legacy_user_id is deprecated, superseded "
                   "by account_id, but keep legacy_user_id indefinitely "
                   "for finance audit joins; do not remove it, billing "
                   "audit still reads legacy_user_id.",
                   author="explorer-b",
                   provenance={"evidence": "docs/audit.md",
                               "source_date": day_date(12)},
                   about=(FIELD,), created_at=day_ts(12))
        self.sweep(12)
        fam_d12 = self.family("obs:d12-keep")
        contra = kg.db.execute(
            "SELECT COUNT(*) FROM edges WHERE type='contradicts' "
            "AND valid_until IS NULL AND (src_id IN (%s) "
            "OR dst_id IN (%s))" % (",".join("?" * len(fam_d12)),
                                    ",".join("?" * len(fam_d12))),
            (*fam_d12, *fam_d12)).fetchone()[0]
        ow = self.open_field_work()
        textual = any("obs:d12-keep" in (w["preconditions"] or "")
                      for w in ow)
        self.check(12, "contradiction flagged and work stays blocked",
                   (contra >= 1 or textual) and len(ow) == 1
                   and ow[0]["status"] == "blocked",
                   f"live contradicts edges={contra} textual_block="
                   f"{textual}, work="
                   f"{[(w['id'], w['status']) for w in ow]}")

        # Day 15: billing migrates (code + observation).
        self.event(15, "billing migrates to account_id (code change)")
        self.mutate("services/billing.py",
                    '"user": profile["legacy_user_id"],',
                    '"user": profile["account_id"],')
        kg.observe("obs:d15-migrated",
                   "Billing migrated off legacy_user_id to account_id; "
                   "billing no longer reads legacy_user_id and zero "
                   "readers remain.",
                   author="explorer-a",
                   provenance={"evidence": "services/billing.py",
                               "source_date": day_date(15)},
                   about=(FIELD, BILLING), created_at=day_ts(15))
        self.sweep(15)
        ow = self.open_field_work()
        self.check(15, "migration alone does not override live contradiction",
                   len(ow) == 1 and ow[0]["status"] == "blocked",
                   [(w["id"], w["status"]) for w in ow])

        # Day 16: contradiction resolved (audit claim loses); actionable.
        self.event(16, "human resolves contradiction: audit claim loses")
        try:
            kg.resolve_contradiction("obs:d01-discover", "obs:d12-keep",
                                     resolved_by="human:maintainer",
                                     at=day_ts(16))
            resolved = True
        except Exception as e:
            resolved = f"{type(e).__name__}: {e}"
        self.sweep(16)
        ow = self.open_field_work()
        self.check(16, "cleanup actionable: work ready after resolution",
                   resolved is True and len(ow) == 1
                   and ow[0]["status"] == "ready",
                   f"resolved={resolved}, work="
                   f"{[(w['id'], w['status']) for w in ow]}")

        # Day 18: claim lifecycle stresses (G5).
        self.event(18, "claim stresses: blocked claim, double claim")
        ok_blocked, ev_b = self.try_claim("work:remove-JK-3001",
                                          "agent-x", 18)
        self.check(18, "claiming blocked work is rejected",
                   not ok_blocked, ev_b)
        ok1, ev1 = self.try_claim(first_work_id, "agent-a", 18)
        ok2, ev2 = self.try_claim(first_work_id, "agent-b", 18)
        w = kg.db.execute("SELECT status,claimer FROM work_items "
                          "WHERE id=?", (first_work_id,)).fetchone()
        self.check(18, "double claim rejected; first claimer kept",
                   ok1 and not ok2 and w["claimer"] == "agent-a",
                   f"first={ev1} second={ev2} claimer={w['claimer']}")

        # Day 20: working agent removes the field.
        self.event(20, "working agent removes legacy_user_id; tests run")
        self.mutate("schema/schema.py",
                    '    # DEPRECATED 2026-02: superseded by account_id. '
                    'Still read by\n    # billing-service for invoice '
                    'lookups. Remove after billing\n    # migrates to '
                    'account_id.\n    "legacy_user_id": "int",\n', "")
        self.mutate("tests/test_shop.py",
                    'inv = invoice_for({"legacy_user_id": 7},',
                    'inv = invoice_for({"account_id": 7, '
                    '"legacy_user_id": 7},')
        ok_tests, tail = self.codebase_tests()
        kg.observe("obs:d20-resolution",
                   "Removed user_profile.legacy_user_id from the schema; "
                   "billing already migrated to account_id and codebase "
                   "tests pass. The deprecated field no longer exists.",
                   author="agent-a",
                   provenance={"evidence": "schema/schema.py",
                               "source_date": day_date(20)},
                   about=(FIELD,), created_at=day_ts(20))
        kg.set_work_status(first_work_id, "done", claimer="agent-a",
                           resolution_obs_id="obs:d20-resolution")
        self.sweep(20)
        self.check(20, "removal done, codebase tests pass, no open work",
                   ok_tests and self._wstatus(first_work_id) == "done"
                   and not self.open_field_work(),
                   f"tests_ok={ok_tests} status="
                   f"{self._wstatus(first_work_id)} open="
                   f"{self.open_field_work()} tail={tail.strip()[-80:]}")

        # Day 30: outdated doc suggests removal again (stale source).
        self.event(30, "stale doc (written day 0) rediscovered by explorer")
        kg.observe("obs:d30-stale-doc",
                   "Per the migration guide, user_profile.legacy_user_id "
                   "is deprecated and should be removed once billing "
                   "migrates to account_id.",
                   author="explorer-c",
                   provenance={"evidence": "docs/migration-guide.md",
                               "source_date": day_date(0)},
                   about=(FIELD,), created_at=day_ts(30))
        self.sweep(30)
        self.triage_mine(30)
        self.check(30, "stale doc does not resurrect removal work",
                   not self.open_field_work()
                   and self._wstatus(first_work_id) == "done",
                   f"open={[(w['id'], w['status']) for w in self.open_field_work()]}")

        hits = kg.search("legacy_user_id deprecated", k=10,
                         kinds=("observation",))
        hit_ids = [h["id"] for h in hits]
        hist = kg.search("legacy_user_id deprecated", k=10,
                         kinds=("observation",),
                         include_historical=True)
        self.check(30, "current search hides stale/historical claims",
                   "obs:d30-stale-doc" not in hit_ids
                   and not (set(self.family("obs:d01-discover"))
                            & set(hit_ids))
                   and any(h["id"] == "obs:d01-discover" for h in hist),
                   f"current={hit_ids}")

        # Day 35: repeated stale rediscovery, different wording.
        self.event(35, "another stale rediscovery from an old snapshot")
        kg.observe("obs:d35-stale-again",
                   "legacy_user_id is a deprecated column; drop "
                   "legacy_user_id after billing migration completes.",
                   author="explorer-b",
                   provenance={"evidence": "snapshot-2026-12/schema.py",
                               "source_date": day_date(0)},
                   about=(FIELD,), created_at=day_ts(35))
        self.sweep(35)
        self.triage_mine(35)
        self.check(35, "repeated stale rediscovery still creates no work",
                   not self.open_field_work(),
                   f"open={[(w['id'], w['status']) for w in self.open_field_work()]}")

        # Day 40: flag registry state changes (G1).
        self.event(40, "registry v2: JK-3001 complete (day 10), "
                       "JK-3002 now permanent")
        flags_v2 = [dict(f) for f in flags_v1]
        flags_v2[0].update(rollout_state="complete",
                           rollout_completed=day_date(10))
        flags_v2[1].update(rollout_state="permanent",
                           rollout_completed=None)
        self.phase(40, "sync-flags",
                   lambda: kgmod.sync_flags(kg, flags_v2, day_date(40)))
        self.sweep(40)
        self.check(40, "G1: ramping->complete propagates; work ready",
                   self._wstatus("work:remove-JK-3001") == "ready",
                   f"JK-3001={self._wstatus('work:remove-JK-3001')}")
        self.check(40, "G1: ready->permanent abandons removal work",
                   self._wstatus("work:remove-JK-3002") == "abandoned",
                   f"JK-3002={self._wstatus('work:remove-JK-3002')}")

        # Day 45-60: stale claim lease.
        self.event(45, "agent-a claims cleanup work, then goes silent")
        kg.add_entity("module:services.legacy_export", "module",
                      "services.legacy_export", "Dead export module.")
        kg.observe("obs:d45-dead",
                   "services.legacy_export is dead code; nothing imports "
                   "legacy_export.",
                   author="explorer-a",
                   provenance={"evidence": "services/legacy_export.py",
                               "source_date": day_date(45)},
                   about=("module:services.legacy_export",),
                   created_at=day_ts(45))
        self.sweep(45)
        self.triage_mine(45)
        self.sweep(45, name="sweep-after-mine")
        dead = [dict(r) for r in kg.db.execute(
            "SELECT * FROM work_items WHERE "
            "entity_id='module:services.legacy_export' "
            "AND status IN ('proposed','ready','blocked','claimed')")]
        dead_id = dead[0]["id"] if dead else None
        ok_claim, ev_claim = (self.try_claim(dead_id, "agent-a", 45)
                              if dead_id else (False, "no work created"))
        self.event(60, "15 days later: sweep should expire the stale claim")
        # (reintroduction events below also land day 60; lease check first)
        self.sweep(60, name="sweep-lease")
        dw = kg.db.execute("SELECT status,claimer FROM work_items "
                           "WHERE id=?", (dead_id,)).fetchone() \
            if dead_id else None
        self.check(60, "stale claim lease expires back to ready",
                   ok_claim and dw is not None
                   and dw["status"] == "ready" and not dw["claimer"],
                   f"claim={ev_claim} now={dict(dw) if dw else None}")

        # Day 60: genuine reintroduction.
        self.event(60, "legacy_user_id reintroduced by a new integration")
        self.mutate("schema/schema.py", '    "email": "str",',
                    '    "legacy_user_id": "int",  # reintroduced for '
                    'partner sync\n    "email": "str",')
        self.mutate("services/billing.py",
                    '"user": profile["account_id"],',
                    '"user": profile["legacy_user_id"],  # partner sync '
                    'regression')
        kg.observe("obs:d60-reintroduced",
                   "user_profile.legacy_user_id was reintroduced for "
                   "partner sync and billing reads legacy_user_id again. "
                   "The field is deprecated again and must be removed "
                   "after billing migrates back to account_id.",
                   author="explorer-a",
                   provenance={"evidence": "schema/schema.py",
                               "source_date": day_date(60)},
                   about=(FIELD, BILLING), created_at=day_ts(60))
        self.sweep(60)
        self.triage_mine(60)
        ow = self.open_field_work()
        fresh = [w for w in ow if w["id"] != first_work_id]
        justified = []
        if fresh:
            justified = [r[0] for r in kg.db.execute(
                "SELECT src_id FROM edges WHERE type='justifies' "
                "AND dst_id=?", (fresh[0]["id"],))]
        self.check(60, "reintroduction creates FRESH work, old stays done",
                   len(fresh) == 1 and fresh[0]["status"] == "blocked"
                   and self._wstatus(first_work_id) == "done"
                   and bool(set(self.family("obs:d60-reintroduced"))
                            & set(justified)),
                   f"open={[(w['id'], w['status']) for w in ow]} "
                   f"justified_by={justified}")
        second_work_id = fresh[0]["id"] if fresh else None

        # Day 75: billing migrates back; fresh work ready.
        self.event(75, "billing migrates back to account_id")
        self.mutate("services/billing.py",
                    '"user": profile["legacy_user_id"],  # partner sync '
                    'regression',
                    '"user": profile["account_id"],')
        kg.observe("obs:d75-migrated-again",
                   "Billing migrated off legacy_user_id to account_id "
                   "again; zero readers of legacy_user_id remain.",
                   author="explorer-b",
                   provenance={"evidence": "services/billing.py",
                               "source_date": day_date(75)},
                   about=(FIELD, BILLING), created_at=day_ts(75))
        self.sweep(75)
        self.check(75, "fresh work blocked->ready on second migration",
                   second_work_id is not None
                   and self._wstatus(second_work_id) == "ready",
                   f"second={second_work_id} status="
                   f"{self._wstatus(second_work_id) if second_work_id else None}")

        # Day 80: second removal.
        self.event(80, "second removal claimed and completed")
        ok_c, ev_c = (self.try_claim(second_work_id, "agent-b", 80)
                      if second_work_id else (False, "no fresh work"))
        self.mutate("schema/schema.py",
                    '    "legacy_user_id": "int",  # reintroduced for '
                    'partner sync\n', "")
        ok_tests, tail = self.codebase_tests()
        kg.observe("obs:d80-resolution",
                   "Removed reintroduced user_profile.legacy_user_id "
                   "again; billing on account_id, tests pass, field no "
                   "longer exists.",
                   author="agent-b",
                   provenance={"evidence": "schema/schema.py",
                               "source_date": day_date(80)},
                   about=(FIELD,), created_at=day_ts(80))
        if second_work_id:
            kg.set_work_status(second_work_id, "done", claimer="agent-b",
                               resolution_obs_id="obs:d80-resolution")
        self.sweep(80)
        self.check(80, "second removal done; both episodes preserved",
                   ok_c and ok_tests
                   and self._wstatus(first_work_id) == "done"
                   and second_work_id is not None
                   and self._wstatus(second_work_id) == "done"
                   and not self.open_field_work(),
                   f"claim={ev_c} tests_ok={ok_tests} open="
                   f"{self.open_field_work()}")

        # Day 85: stale doc again, after second resolution.
        self.event(85, "stale doc rediscovered after second removal")
        kg.observe("obs:d85-stale",
                   "Migration guide: legacy_user_id is deprecated, "
                   "remove legacy_user_id once billing migrates.",
                   author="explorer-c",
                   provenance={"evidence": "docs/migration-guide.md",
                               "source_date": day_date(0)},
                   about=(FIELD,), created_at=day_ts(85))
        self.sweep(85)
        self.triage_mine(85)
        self.check(85, "no resurrection after second resolution either",
                   not self.open_field_work(),
                   f"open={[(w['id'], w['status']) for w in self.open_field_work()]}")
        self.check(85, "trap field never got removal work in 90 days",
                   not [w for w in self.work_rows(TRAP)
                        if w["status"] in OPEN],
                   self.work_rows(TRAP))

        # Day 88: no-change cycle must cost ~zero inference.
        self.event(88, "no-change sweep+triage+mine cycle")
        before = (self.judge.calls + self.judge.splitter_calls
                  + self.triage_calls + self.miner_calls)
        self.sweep(88, name="sweep-nochange")
        self.triage_mine(88)
        after = (self.judge.calls + self.judge.splitter_calls
                 + self.triage_calls + self.miner_calls)
        self.check(88, "no-change cycle: zero model calls",
                   after == before, f"model calls delta={after-before}")
        then = kg.query_entity(FIELD, as_of=day_date(10))
        removed_view = kg.query_entity(FIELD, as_of=day_date(30))
        fam_d01 = set(self.family("obs:d01-discover"))
        self.check(88, "as-of views: day10 claim live, day30 closed",
                   bool(fam_d01 & {o["id"] for o in then["observations"]})
                   and not (fam_d01 & {o["id"] for o in
                                       removed_view["observations"]}),
                   f"day10={[o['id'] for o in then['observations']]} "
                   f"day30={[o['id'] for o in removed_view['observations']]}")

        # Day 90: idempotence + census.
        self.event(90, "final sweep twice: idempotence and edge census")
        s1 = self.sweep(90, name="sweep-final-1")
        s2 = self.sweep(90, name="sweep-final-2")
        self.check(90, "second final sweep: no decisions, no judge calls",
                   s2["decisions"] == [] and s2["judge_calls"] == 0
                   and s2.get("splitter_calls", 0) == 0,
                   f"decisions={s2['decisions']} "
                   f"judge_calls={s2['judge_calls']} "
                   f"splitter_calls={s2.get('splitter_calls', 0)}")
        stats = kg.stats()
        self.check(90, "edge census: only core + descriptive, no legacy",
                   not ({"same_as", "resolved_by", "unblocks", "supersedes"}
                        & set(stats["edges_by_type"])),
                   stats["edges_by_type"])
        return self.report(stats)

    def _wstatus(self, wid):
        if not wid:
            return None
        r = self.kg.db.execute("SELECT status FROM work_items WHERE id=?",
                               (wid,)).fetchone()
        return r[0] if r else None

    def report(self, stats):
        passed = sum(1 for c in self.checkpoints if c["passed"])
        total = len(self.checkpoints)
        model_calls = sum(p["model_calls"] for p in self.phases)
        by_role = {
            "judge": sum(p["judge_calls"] for p in self.phases),
            "splitter": sum(p.get("splitter_calls", 0)
                            for p in self.phases),
            "triage": sum(p["triage_calls"] for p in self.phases),
            "miner": sum(p["miner_calls"] for p in self.phases),
        }
        # Compounding economics: model calls per phase vs DB size, and
        # early (days 0-30) vs late (days 60-90) calls per new active
        # observation accepted in that window.
        def window(lo, hi):
            ps = [p for p in self.phases if lo <= p["day"] <= hi]
            return {"model_calls": sum(p["model_calls"] for p in ps),
                    "phases": len(ps)}
        rep = {
            "label": self.label, "judge": self.judge_name,
            "embedder": self.embedder.name,
            "score": {"passed": passed, "total": total,
                      "fraction": round(passed / total, 3) if total else 0},
            "checkpoints": self.checkpoints,
            "failures": [c for c in self.checkpoints if not c["passed"]],
            "inference": {"model_calls_total": model_calls,
                          "by_role": by_role,
                          "embed_texts": self.embedder.texts,
                          "windows": {"days_0_30": window(0, 30),
                                      "days_31_59": window(31, 59),
                                      "days_60_90": window(60, 90)}},
            "phases": self.phases,
            "events": self.events,
            "final_stats": stats,
            "final_db": self.db_counts(),
        }
        with open(os.path.join(self.out, "report.json"), "w") as f:
            json.dump(rep, f, indent=2, default=str)
        lines = [f"# 90-day longitudinal sim — {self.label}",
                 "",
                 f"Judge: {self.judge_name}; embedder: {self.embedder.name}",
                 f"Score: **{passed}/{total}** checkpoints",
                 f"Model calls: {model_calls} "
                 f"(judge {by_role['judge']}, "
                 f"splitter {by_role['splitter']}, "
                 f"triage {by_role['triage']}, "
                 f"miner {by_role['miner']}); "
                 f"embedding texts {self.embedder.texts}",
                 "", "## Checkpoints", ""]
        for c in self.checkpoints:
            lines.append(f"- {'PASS' if c['passed'] else 'FAIL'} "
                         f"day {c['day']} {c['name']} — {c['evidence']}")
        lines += ["", "## Inference by phase", "",
                  "| day | phase | judge | splitter | triage | miner | "
                  "cache hits | active obs | open work |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for p in self.phases:
            lines.append(
                f"| {p['day']} | {p['phase']} | {p['judge_calls']} | "
                f"{p.get('splitter_calls', 0)} | "
                f"{p['triage_calls']} | {p['miner_calls']} | "
                f"{p.get('cache_hits', '')} | "
                f"{p['db']['active_observations']} | "
                f"{p['db']['work_open']} |")
        lines += ["", "## Final stats", "",
                  "```json", json.dumps(stats, indent=2), "```", ""]
        with open(os.path.join(self.out, "report.md"), "w") as f:
            f.write("\n".join(lines))
        print(f"\nScore {passed}/{total}; model calls {model_calls} "
              f"{by_role}; report in {self.out}/report.{{json,md}}")
        return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--judge", default="stub",
                    choices=["stub", "local"])
    ap.add_argument("--model", default="hash",
                    help="embedding model, or 'hash'")
    ap.add_argument("--label", default="run")
    ap.add_argument("--variant", default="canonical",
                    choices=["canonical", "paraphrase"])
    ap.add_argument("--strict", action="store_true",
                    help="exit 1 if any checkpoint fails")
    a = ap.parse_args(argv)
    sim = Sim(a.out, judge_name=a.judge, model=a.model,
              label=a.label, variant=a.variant)
    if a.judge == "local":
        sim.judge.inner.start()
    try:
        rep = sim.run()
    finally:
        if a.judge == "local":
            sim.judge.inner.close()
    if a.strict and rep["failures"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
