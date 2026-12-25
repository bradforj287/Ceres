#!/usr/bin/env python3
"""Step 4: cheap triage tier. A dumb classifier flips a boolean
worth_mining bit on every entity with live observations. High recall,
false positives fine — its only job is deciding where the stronger
miner (step 5) spends attention. --classifier heuristic (default,
free) or a local model (one yes/no question per entity)."""
from _common import LLMSession, llm_ask, open_kg, parser
import miner

ap = parser(__doc__)
ap.add_argument("--classifier", default="heuristic",
                choices=["heuristic", "local"])
args = ap.parse_args()
kg = open_kg(args)

if args.classifier == "local":
    with LLMSession():
        results = miner.triage(kg, miner.LocalModelTriage(llm_ask))
else:
    results = miner.triage(kg)
for r in results:
    print(f"  {'MINE ' if r['worth_mining'] else 'skip '} {r['entity']} "
          f"({r['observations']} obs, signals={r['signals']})")
print(f"{sum(r['worth_mining'] for r in results)}/{len(results)} "
      "entities flagged worth mining")
