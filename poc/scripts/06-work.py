#!/usr/bin/env python3
"""Step 6: working agent. Lists ready work; a local model claims one item,
edits one file in a copy of the codebase (results/codebase-after, so
the planted codebase stays intact), tests must pass, then it writes a
resolution observation and completes the work. --list only shows
ready work without claiming."""
import json
import os
import re
import shutil
import subprocess
import sys

from _common import (DEFAULT_CODEBASE, LLMSession, extract_json,
                     llm_ask, open_kg, parser, read_codebase_files)

ap = parser(__doc__)
ap.add_argument("--codebase", default=DEFAULT_CODEBASE)
ap.add_argument("--list", action="store_true", help="list ready work only")
args = ap.parse_args()
kg = open_kg(args)
ready = [dict(r) for r in kg.db.execute(
    "SELECT id,type,title,entity_id FROM work_items WHERE status='ready'")]
print("ready work:", json.dumps(ready, indent=1))
if args.list or not ready:
    raise SystemExit(0)

results = os.path.join(args.codebase, "results")
dest = os.path.join(results, "codebase-after")
if os.path.exists(dest):
    shutil.rmtree(dest)
shutil.copytree(args.codebase, dest, ignore=shutil.ignore_patterns(
    "results", "GROUND_TRUTH.md", "run_test.py", "__pycache__"))
candidates = ["services/flags.py", "services/checkout.py"]
prompt = f"""You are a working agent. Claim ONE ready work item below and do it by editing ONE file. Behavior must not change; tests must keep passing.

Ready work items: {json.dumps(ready)}

Files you may edit:
{read_codebase_files(args.codebase, candidates)}

Reply with ONLY a JSON object:
{{"work_id": "...", "file": "services/flags.py or services/checkout.py",
 "new_content": "the complete new content of that file",
 "summary": "one sentence describing the change"}}"""
with LLMSession():
    raw = llm_ask(prompt)
plan = extract_json(raw)
if not isinstance(plan, dict) or plan.get("work_id") not in {w["id"] for w in ready} \
        or plan.get("file") not in candidates:
    print("Invalid plan from working agent. Raw:\n", raw)
    raise SystemExit(1)
wid, rel = plan["work_id"], plan["file"]
kg.set_work_status(wid, "claimed", claimer="working-agent")
target = os.path.join(dest, rel)
before = open(target).read()
open(target, "w").write(plan["new_content"])
diff = subprocess.run(["diff", "-u", "--label", f"a/{rel}",
                       "--label", f"b/{rel}", "/dev/stdin", target],
                      input=before, capture_output=True, text=True).stdout
os.makedirs(results, exist_ok=True)
open(os.path.join(results, "working-agent.diff"), "w").write(diff)
print(diff)
tests = subprocess.run([sys.executable, "-m", "unittest", "discover",
                        "-s", "tests"], cwd=dest,
                       capture_output=True, text=True)
print("tests pass:", tests.returncode == 0)
print((tests.stdout + tests.stderr)[-300:])
if tests.returncode != 0:
    print("Work left claimed; not completed.")
    raise SystemExit(1)
oid = "obs:working-agent-resolution"
kg.observe(oid, f"Completed {wid}: {plan.get('summary', '')} "
                f"Edited {rel}; tests pass.",
           author="working-agent",
           provenance={"diff": "results/working-agent.diff"})
kg.set_work_status(wid, "done", claimer="working-agent",
                   resolution_obs_id=oid)
print(f"completed {wid}")
