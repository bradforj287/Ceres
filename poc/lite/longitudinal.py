#!/usr/bin/env python3
"""Run the standing 90-day longitudinal scenario against Ceres Lite.

Same scenario, checkpoints, codebase mutations, and inference accounting
as longitudinal_sim.py; only the storage/consolidation implementation is
swapped.  Proposal-model calls are reported in the miner column so totals
remain comparable with full Ceres (Lite has no triage stage).
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
sys.path.insert(0, POC)
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
import longitudinal_sim as ls  # noqa: E402
import miner as minermod  # noqa: E402


class LiteSim(ls.Sim):
    def sweep(self, day, name="sweep"):
        def run():
            ask = self.local_ask if self.judge_name == "local" else None
            s = lite.Consolidator(
                self.kg, self.judge, today=ls.day_date(day),
                run_id=f"lite90-day{day}-{name}", ask=ask)
            summary = s.run()
            summary["judged_pairs"] = s.judged_pairs
            # Proposal calls occupy the miner column for comparability.
            self.miner_calls += summary.get("proposal_calls", 0)
            return summary
        return self.phase(day, name, run)

    def triage_mine(self, day):
        # Lite consolidates in sweep(); these phases remain in the
        # scenario to prove no-change cycles stay free.
        self.phase(day, "triage", lambda: [])
        return self.phase(day, "mine", lambda: [])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True)
    ap.add_argument("--judge", default="stub", choices=["stub", "local"])
    ap.add_argument("--model", default="hash")
    ap.add_argument("--label", default="lite-run")
    ap.add_argument("--variant", default="canonical",
                    choices=["canonical", "paraphrase"])
    ap.add_argument("--strict", action="store_true")
    a = ap.parse_args(argv)
    kgmod.KG = lite.LiteKG
    kgmod.Sweep = lite.Consolidator
    kgmod.sync_flags = lite.sync_flags
    minermod.triage = lite.triage
    minermod.mine = lite.mine
    sim = LiteSim(a.out, judge_name=a.judge, model=a.model,
                  label=a.label, variant=a.variant)
    if a.judge == "local":
        server = kgmod.LocalModelJudge()
        server.start()
        try:
            rep = sim.run()
        finally:
            server.close()
    else:
        rep = sim.run()
    if a.strict and rep["score"]["passed"] != rep["score"]["total"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
