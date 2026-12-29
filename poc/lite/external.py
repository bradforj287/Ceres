#!/usr/bin/env python3
"""Ceres Lite on the raytracer external trial.

Two modes:
  fresh   -- new local model explorers, same territories/probes as full Ceres
  replay  -- reuse explorer batches from a full-Ceres report JSON, so
             consolidation economics/precision compare on identical
             discovery input (explorer calls excluded from Lite totals)

The probe/refactor/stale/reintroduction sequence is inherited from
external_trial.Trial; only storage and consolidation are swapped.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
sys.path.insert(0, POC)
sys.path.insert(0, os.path.join(POC, "scripts"))
import external_trial as ext  # noqa: E402
import kg as kgmod  # noqa: E402
import lite  # noqa: E402


class LiteTrial(ext.Trial):
    def __init__(self, *args, replay_batches=None, **kw):
        self.replay_batches = replay_batches
        super().__init__(*args, **kw)

    def sweep(self, today="2026-12-29"):
        ask = None
        if self.judge_name == "local":
            def ask(prompt, max_tokens=900):
                self.calls["miner"] += 1
                return self._model_ask(prompt, max_tokens)
        return lite.Consolidator(self.kg, self.judge, today=today,
                                 ask=ask).run()

    def triage_mine(self):
        return {"triage": [], "proposals": [],
                "note": "Lite consolidates in sweep(); no triage/miner"}

    def explore_local(self):
        if self.replay_batches is not None:
            return self.replay_batches
        return super().explore_local()

    def write_batches_concurrently(self, batches):
        # Same concurrent-writer stress, Lite connections.
        import concurrent.futures
        errors = []

        def write(agent, items):
            kg = lite.LiteKG(self.db_path, self.embedder)
            kg.set_clock("2026-12-29T12:00:00+00:00")
            written = []
            try:
                for i, item in enumerate(items, 1):
                    eid = str(item.get("entity_id") or "class:Unknown").strip()
                    text = str(item.get("observation") or "").strip()
                    if not text:
                        continue
                    kg.add_entity(
                        eid, str(item.get("entity_kind") or "class"),
                        str(item.get("entity_name") or eid),
                        str(item.get("entity_description") or ""),
                        source=f"agent:{agent}")
                    oid = f"obs:{agent}-{i}"
                    kg.observe(oid, text, author=agent,
                               provenance={"evidence": item.get("evidence"),
                                           "trial": self.label},
                               about=(eid,))
                    written.append(oid)
            except Exception as exc:
                errors.append({"agent": agent, "error": repr(exc)})
            finally:
                kg.db.close()
            return written

        import time
        t0 = time.time()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(write, a, items)
                       for a, items in batches.items()]
            written = [oid for f in futures for oid in f.result()]
        self.explorer_items = [
            {"agent": agent, **item}
            for agent, items in batches.items() for item in items]
        return {"written": written, "errors": errors,
                "seconds": round(time.time() - t0, 3)}

    def concurrent_claims(self):
        ready = [r[0] for r in self.kg.db.execute(
            "SELECT id FROM work_items WHERE status='ready' ORDER BY id")]
        if not ready:
            return {"ready": [], "attempts": []}
        wid = ready[0]
        import concurrent.futures

        def claim(agent):
            kg = lite.LiteKG(self.db_path, self.embedder)
            kg.set_clock("2026-12-29T12:00:00+00:00")
            try:
                return {"agent": agent, "result": kg.claim_work(wid, agent)}
            except Exception as exc:
                return {"agent": agent, "error": repr(exc)}
            finally:
                kg.db.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            attempts = list(pool.map(claim, [f"claimer-{i}" for i in range(4)]))
        return {"work_item": wid, "ready_before": ready, "attempts": attempts}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--judge", default="stub", choices=["stub", "local"])
    ap.add_argument("--model", default="hash")
    ap.add_argument("--label", default="lite-external")
    ap.add_argument("--replay-report",
                    help="full-Ceres report JSON to reuse explorer batches")
    args = ap.parse_args(argv)
    replay = None
    if args.replay_report:
        with open(args.replay_report) as fh:
            replay = json.load(fh)["explorer_batches"]
    kgmod.KG = lite.LiteKG
    kgmod.Sweep = lite.Consolidator
    report = LiteTrial(args.repo, args.out, args.judge, args.model,
                       args.label, replay_batches=replay).run()
    print(json.dumps({"total_calls": report["total_calls"],
                      "stats": report["snapshot"]["stats"],
                      "repeat_stability": report["repeat_stability"],
                      "verdict_replay": {
                          "replayed": report["verdict_replay"]["replayed"],
                          "flips": len(report["verdict_replay"]["flips"])}},
                     indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
