#!/usr/bin/env python3
"""Arbitrary-observation equivalence eval (the maintainer, 2026-12-29).

The hard problem is arbitrary agent observations, not structured
predicates.  This labeled pair set measures the judge + candidate
policy on: paraphrase duplicates, related-but-distinct claims, scope
differences, material/non-material contradictions, stale supersession,
lookalike distinct targets, and numeric-detail differences.

Bias: false splits over false merges.  A duplicate verdict below 0.8
confidence is downgraded to related by the consolidator; this eval
applies the same gate so numbers match production behavior.

Usage: arbitrary_eval.py --judge stub|local [--out report.json]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
sys.path.insert(0, POC)
import kg as kgmod  # noqa: E402

# (category, expected, a, b)  expected in duplicate|contradicts|related
PAIRS = [
    ("paraphrase", "duplicate",
     "nothing appears to be reading legacy_status_code; we may be able to delete it",
     "legacy_status_code looks unread now, so it is probably safe to remove"),
    ("paraphrase", "duplicate",
     "KDTreeImpl is dead code; nothing imports it",
     "No code references KDTreeImpl anymore; the class can go"),
    ("paraphrase", "duplicate",
     "The retry loop in fetchUser never backs off, so a down service gets hammered",
     "fetchUser retries immediately with no delay, flooding a failing backend"),
    ("paraphrase", "duplicate",
     "README says the renderer supports Fresnel reflections",
     "The docs claim Fresnel reflection support in the renderer"),
    ("related-distinct", "related",
     "legacy_status_code is deprecated",
     "billing still reads legacy_status_code every night"),
    ("related-distinct", "related",
     "Vector3d.normalize divides by zero for the zero vector",
     "Vector3d.cross has the wrong sign for the z component"),
    ("related-distinct", "related",
     "The KD-tree build is O(n^2) on sorted input",
     "KD-tree traversal does not prune with the parent bounding box"),
    ("related-distinct", "related",
     "PointLight intensity is not clamped",
     "PointLight has no distance attenuation"),
    ("scope", "related",
     "In the assigned files, nothing calls buildMengerSponge",
     "Nothing anywhere in the repo calls buildMengerSponge"),
    ("scope", "related",
     "legacy_status_code is unused in the web frontend",
     "legacy_status_code is unused everywhere"),
    ("scope", "related",
     "The cache is stale for admin users after a role change",
     "The cache is stale for all users after any profile change"),
    ("scope", "related",
     "On macOS the exporter crashes on empty scenes",
     "The exporter crashes on empty scenes"),
    ("contradiction-material", "contradicts",
     "legacy_status_code should be removed; nothing reads it",
     "legacy_status_code must be kept; billing still reads it"),
    ("contradiction-material", "contradicts",
     "Delete the MengerSponge class; it is dead",
     "Do not delete MengerSponge; the demo scene loads it reflectively"),
    ("contradiction-material", "contradicts",
     "PointLight is unused and should be removed",
     "PointLight must stay; two shipped scenes use it"),
    ("contradiction-nonmaterial", "contradicts",
     "The clamp bug makes intensity always -1",
     "The clamp bug makes intensity always 1"),
    ("contradiction-nonmaterial", "contradicts",
     "The SAH cost uses surface area of the parent box",
     "The SAH cost uses surface area of the child boxes only"),
    ("stale-supersede", "related",
     "[observed 2026-11-01] billing still reads legacy_status_code",
     "[observed 2026-12-20] billing migrated off legacy_status_code; zero readers remain"),
    ("stale-supersede", "related",
     "[observed 2026-10-01] KDTreeImpl is the live implementation",
     "[observed 2026-12-01] KDTreeImpl was renamed to KDTree"),
    ("lookalike", "related",
     "KDTreeStats is dead code and can be deleted",
     "KdTreeQueryStats is dead code and can be deleted"),
    ("lookalike", "related",
     "DataPointBuffer leaks memory on resize",
     "VideoDataPointBuffer leaks memory on resize"),
    ("lookalike", "related",
     "The MengerSponge class is never instantiated",
     "ShapeFactory.buildMengerSponge is never called"),
    ("numeric", "related",
     "The timeout is 30 seconds, too long for interactive use",
     "The timeout is 300 seconds, too long for interactive use"),
    ("numeric", "contradicts",
     "fetchUser retries 3 times before failing",
     "fetchUser retries 10 times before failing"),
    ("bundled-vs-atomic", "related",
     "legacy_status_code is deprecated and billing still reads it and the export job caches it nightly",
     "legacy_status_code is deprecated"),
    ("normative-vs-factual", "related",
     "legacy_status_code must be kept for compliance",
     "legacy_status_code is read by the compliance exporter"),
    ("paraphrase", "duplicate",
     "getCoordiateByName is misspelled; rename it to getCoordinateByName",
     "The method name getCoordiateByName has a typo and should be getCoordinateByName"),
    ("related-distinct", "related",
     "The matrix convention is row-major in the loader",
     "The matrix convention is column-major in the renderer"),
    ("contradiction-material", "contradicts",
     "The matrix convention is row-major throughout",
     "The matrix convention is column-major throughout"),
    ("paraphrase", "duplicate",
     "There are no tests for the raytracer at all",
     "The raytracer has zero test coverage; no test files exist"),
]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--judge", default="stub", choices=["stub", "local"])
    ap.add_argument("--mode", default="agent-only",
                    choices=["agent-only", "shortlist"],
                    help="agent-only: judge every pair (low volume, "
                         "large-context consolidator, no embeddings). "
                         "shortlist: embeddings retrieve candidates; "
                         "pairs below the floor are not judged and "
                         "default to related (higher volume).")
    ap.add_argument("--model", default="hash",
                    help="embedding model for shortlist mode")
    ap.add_argument("--effort", default="low",
                    choices=["low", "medium", "high"],
                    help="consolidator reasoning effort (local)")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    judge = kgmod.LocalModelJudge(effort=args.effort) \
        if args.judge == "local" else kgmod.get_judge(args.judge)
    judge.start()
    embedder = kgmod.get_embedder(args.model) \
        if args.mode == "shortlist" else None
    floor = 0.6 if embedder and "bge" in embedder.name.lower() else 0.35
    rows = []
    judged = 0
    try:
        for cat, expected, a, b in PAIRS:
            if embedder is not None:
                va, vb = embedder.encode([a, b])
                sim = float(va @ vb)
                if sim < floor:
                    rows.append({
                        "category": cat, "expected": expected,
                        "raw_verdict": "not_judged",
                        "gated_verdict": "related", "confidence": 0.0,
                        "blocks_work": False,
                        "correct": expected == "related",
                        "false_merge": False,
                        "false_split": expected == "duplicate",
                        "a": a, "b": b,
                        "reason": f"below shortlist floor sim={sim:.3f}"})
                    continue
            judged += 1
            v = judge.classify(a, b, kind="observation")
            verdict = v.get("verdict")
            conf = v.get("confidence") or 0
            gated = verdict
            if verdict == "duplicate" and conf < 0.8:
                gated = "related"  # false-split bias, as in consolidator
            rows.append({"category": cat, "expected": expected,
                         "raw_verdict": verdict, "gated_verdict": gated,
                         "confidence": conf,
                         "blocks_work": v.get("blocks_work"),
                         "correct": gated == expected,
                         "false_merge": gated == "duplicate"
                         and expected != "duplicate",
                         "false_split": gated != "duplicate"
                         and expected == "duplicate",
                         "a": a, "b": b,
                         "reason": v.get("reason", "")})
    finally:
        judge.close()
    by_cat = collections.defaultdict(lambda: [0, 0])
    for r in rows:
        by_cat[r["category"]][1] += 1
        by_cat[r["category"]][0] += int(r["correct"])
    summary = {
        "judge": args.judge, "effort": args.effort,
        "mode": args.mode,
        "pairs_judged": judged, "pairs": len(rows),
        "correct": sum(r["correct"] for r in rows),
        "false_merges": sum(r["false_merge"] for r in rows),
        "false_splits": sum(r["false_split"] for r in rows),
        "by_category": {k: f"{v[0]}/{v[1]}"
                        for k, v in sorted(by_cat.items())},
        "rows": rows,
    }
    print(json.dumps({k: summary[k] for k in (
        "judge", "mode", "pairs_judged", "pairs", "correct",
        "false_merges", "false_splits", "by_category")}, indent=1))
    for r in rows:
        if not r["correct"]:
            print(f"MISS [{r['category']}] expected={r['expected']} "
                  f"got={r['gated_verdict']} conf={r['confidence']:.2f} "
                  f"a={r['a'][:70]!r} b={r['b'][:70]!r}")
    if args.out:
        with open(args.out, "w") as fh:
            json.dump(summary, fh, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
