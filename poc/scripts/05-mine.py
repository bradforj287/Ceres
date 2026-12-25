#!/usr/bin/env python3
"""Step 5: stronger-agent miner. Reads only triage-flagged entities
with their full live observation set and proposes concrete work items
with justification edges. Proposals only — never ready directly from
the fuzzy lane; blocked when the miner states a blocking reason.
Every proposal is deduped against existing open work first: exact
identity-key (type + canonical entity) merges deterministically,
fuzzy duplicates merge via hybrid search + judge.
--miner local (PoC strong tier) or stub (rules, for tests). At work
a small/cheap remote model plugs into this same interface."""
from _common import LLMSession, llm_ask, open_kg, parser
import kg as kgmod
import miner

ap = parser(__doc__)
ap.add_argument("--miner", default="local", choices=["local", "stub"])
args = ap.parse_args()
kg = open_kg(args)

if args.miner == "local":
    with LLMSession():
        proposals = miner.mine(kg, miner.LocalModelMiner(llm_ask),
                               judge=kgmod.LocalModelJudge())
else:
    proposals = miner.mine(kg, miner.StubMiner(),
                           judge=kgmod.StubJudge())
for p in proposals:
    print(" ", p)
created = sum(1 for p in proposals if p.get("action") == "created")
merged = sum(1 for p in proposals
             if str(p.get("action", "")).startswith("merged"))
print(f"{len(proposals)} proposals: {created} created, "
      f"{merged} merged into existing work")
