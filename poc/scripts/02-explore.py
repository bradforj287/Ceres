#!/usr/bin/env python3
"""Step 2: explorer agent. a local model surveys assigned codebase files
(never GROUND_TRUTH.md), hybrid-searches the graph before each write
("has this been noted?"), and writes atomic observations + entities.
Cheap write path: no judge, duplicates accepted; the sweep cleans up.
Stateful: observation IDs are obs:<agent>-N; re-running overwrites
that agent's observations."""
import json

from _common import (DEFAULT_CODEBASE, LLMSession, extract_json,
                     llm_ask, open_kg, parser, read_codebase_files)

ap = parser(__doc__)
ap.add_argument("--codebase", default=DEFAULT_CODEBASE)
ap.add_argument("--agent", required=True, help="e.g. explorer-a")
ap.add_argument("--files", required=True,
                help="comma-separated paths relative to codebase")
args = ap.parse_args()
files = [f.strip() for f in args.files.split(",") if f.strip()]
kg = open_kg(args)

prompt = f"""You are an explorer agent surveying part of a codebase for maintenance issues: deprecated fields, dead code, duplicated code, stale feature flags, contradictions between code and docs. You write observations into a knowledge graph. One observation = one atomic claim, in your own words, naming the exact identifiers involved.
Atomicity is load-bearing: bundled claims defeat duplicate detection and contradiction flagging downstream. "field X is deprecated" and "service Y still reads X" are TWO observations. "Remove X once Y migrates" is one observation (the condition qualifies the recommendation). If you find both a removal case and a keep case for the same target, write them as separate observations — never bundle both sides into one.

Files assigned to you:
{read_codebase_files(args.codebase, files)}

Reply with ONLY a JSON array, max 6 items, each:
{{"entity_id": "kind:name e.g. field:orders.legacy_status_code, service:billing-service, knob:JK-2001 (flags MUST use knob:JK-xxxx), module:services.legacy_export",
 "entity_kind": "field|service|knob|module|table",
 "entity_name": "short name",
 "entity_description": "one sentence",
 "observation": "one or two sentences, the claim, with exact identifiers",
 "evidence": "file path"}}
Report only things supported by the files. If a field is active and needed, do not call it deprecated."""

with LLMSession():
    raw = llm_ask(prompt)
items = extract_json(raw)
if not isinstance(items, list):
    print("Explorer output unparseable. Raw:\n", raw)
    raise SystemExit(1)
for i, it in enumerate(items[:6]):
    eid, text = str(it["entity_id"]).strip(), str(it["observation"]).strip()
    hits = kg.search(text, k=3)
    print(f"search before write: top hit "
          f"{hits[0]['kind']}:{hits[0]['id']} (bm25 rank "
          f"{hits[0]['bm25_rank']})" if hits else "search: graph empty")
    kg.add_entity(eid, str(it.get("entity_kind", "thing")),
                  str(it.get("entity_name", eid)),
                  str(it.get("entity_description", "")),
                  source=f"agent:{args.agent}")
    oid = f"obs:{args.agent}-{i+1}"
    res = kg.observe(oid, text, author=args.agent,
                     provenance={"evidence": it.get("evidence"),
                                 "territory": files}, about=(eid,))
    print(f"  {oid} -> {eid}: {text}")
    if res["hint"]:
        print(f"    duplicate hint: {res['hint']}")
print(json.dumps({"agent": args.agent, "written": len(items[:6])}))
