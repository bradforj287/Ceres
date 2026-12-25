#!/usr/bin/env python3
"""Step 3: offline mining sweep. Embeddings shortlist candidate pairs;
the judge (a local model, or stub for plumbing) classifies duplicate /
contradicts / related; entity duplicates merge via duplicates; rule-based
work derivation; contradicted work blocks; preconditions evaluate;
permanent determinations abandon removal work. Idempotent: verdicts
cached by pair hash, re-running makes no new decisions."""
from _common import open_kg, parser
import kg as kgmod

ap = parser(__doc__)
ap.add_argument("--judge", default="local", choices=["local", "stub"])
ap.add_argument("--today", default="2026-12-24")
args = ap.parse_args()

kg = open_kg(args)
summary = kgmod.Sweep(kg, kgmod.get_judge(args.judge),
                      today=args.today).run()
print(f"judge calls: {summary['judge_calls']} "
      f"(parse failures {summary['parse_failures']}), "
      f"{summary['sweep_seconds']}s")
for d in summary["decisions"]:
    print(" ", d)
print("stats:", kg.stats())
