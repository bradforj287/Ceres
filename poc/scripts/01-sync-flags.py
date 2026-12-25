#!/usr/bin/env python3
"""Step 1: structured sync. Flags registry -> knob entities + removal
work items, deterministically, by canonical ID. Idempotent: re-running
creates nothing. This is the golden path; no judge involved."""
import json
import os

from _common import DEFAULT_CODEBASE, open_kg, parser
import kg as kgmod

ap = parser(__doc__)
ap.add_argument("--codebase", default=DEFAULT_CODEBASE)
ap.add_argument("--today", default="2026-12-24")
args = ap.parse_args()

kg = open_kg(args)
with open(os.path.join(args.codebase, "flags.json")) as f:
    flags = json.load(f)
print("sync:", kgmod.sync_flags(kg, flags, args.today))
print("sync again (idempotence check):",
      kgmod.sync_flags(kg, flags, args.today))
for w in kg.db.execute("SELECT id,title,status FROM work_items ORDER BY id"):
    print(f"  {w['id']}: {w['title']} [{w['status']}]")
