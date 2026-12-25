#!/usr/bin/env python3
"""Run the whole pipeline end to end by chaining the numbered
scripts — the tested path is the documented path:
01 sync -> 02 explore (x2, overlapping) -> 03 sweep -> 04 triage ->
05 mine -> 03 sweep again (preconditions) -> 06 work.
Starts from a fresh DB. a local model server is started/stopped by the
scripts that need it."""
import os
import subprocess
import sys

from _common import DEFAULT_CODEBASE, DEFAULT_DB, HERE, parser

ap = parser(__doc__)
ap.add_argument("--codebase", default=DEFAULT_CODEBASE)
args = ap.parse_args()

if os.path.exists(args.db):
    os.remove(args.db)


def run(script, *extra):
    cmd = [sys.executable, os.path.join(HERE, script),
           "--db", args.db, "--model", args.model, *extra]
    print(f"\n=== {script} {' '.join(extra)} ===", flush=True)
    subprocess.run(cmd, check=True)


run("01-sync-flags.py", "--codebase", args.codebase)
run("02-explore.py", "--codebase", args.codebase, "--agent", "explorer-a",
    "--files", "schema/schema.py,services/billing.py,services/checkout.py")
run("02-explore.py", "--codebase", args.codebase, "--agent", "explorer-b",
    "--files", "services/reporting.py,services/checkout.py,docs/flags.md,"
               "docs/audit.md,services/legacy_export.py")
run("03-sweep.py")
run("04-triage.py")
run("05-mine.py")
run("03-sweep.py")
run("06-work.py", "--codebase", args.codebase)
run("07-search.py", "legacy_status_code")
print("\nPipeline complete. DB:", args.db)
