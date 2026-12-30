#!/usr/bin/env python3
"""Ablations for Ceres Lite on identical replay input.

no-judge      Lite with the semantic judge disabled (classify always
              "related", splitter always atomic): exact dedup +
              deterministic derivation only.  Measures what the judge
              buys: paraphrase dedup, contradiction blocking, identity.
single-agent  Stateless baseline: same explorer observations grouped
              by entity, one model call per entity asking for candidate
              work, exact-title dedup only, no persistent state, no
              contradiction/rejection memory.  NOT cost-matched to
              Lite consolidation (different call shape); it measures
              what a one-shot pass produces from the same discovery
              input, duplicates and contradictions included.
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
sys.path.insert(0, os.path.join(POC, "scripts"))
import external_trial as ext  # noqa: E402
import kg as kgmod  # noqa: E402
import lite  # noqa: E402
from lite.external import LiteTrial  # noqa: E402


class NullJudge:
    """Deterministic-only ablation judge: never merges, never blocks."""
    name = "null-judge-ablation"

    def start(self):
        pass

    def close(self):
        pass

    def classify(self, a, b, kind="observation"):
        return {"verdict": "related", "confidence": 0.0,
                "blocks_work": False, "reason": "judge disabled"}

    def split_claims(self, text):
        return {"claims": [text]}


def run_no_judge(repo, out, model, label, replay):
    kgmod.KG = lite.LiteKG
    kgmod.Sweep = lite.Consolidator
    trial = LiteTrial(repo, out, "stub", model, label,
                      replay_batches=replay)
    trial.judge = ext.RecordingJudge(NullJudge())
    return trial.run()


def run_single_agent(replay, judge_name, label):
    by_entity = collections.defaultdict(list)
    for agent, items in replay.items():
        for item in items:
            eid = str(item.get("entity_id") or "class:Unknown").strip()
            text = str(item.get("observation") or "").strip()
            if text:
                by_entity[eid].append({"agent": agent, "text": text})
    ask = None
    if judge_name == "local":
        from _common import local_ask
        ask = local_ask
    calls = 0
    proposals = []
    for eid, obs in sorted(by_entity.items()):
        if ask is None:
            # Stub baseline: one candidate per observation mentioning a
            # maintenance signal; no dedup beyond exact title.
            for o in obs:
                t = o["text"].lower()
                if any(k in t for k in ("dead", "unused", "deprecated",
                                        "remove", "delete", "duplicat",
                                        "no callers", "nothing")):
                    proposals.append({"entity_id": eid,
                                      "title": f"Address {eid}",
                                      "from": o["text"]})
            continue
        calls += 1
        prompt = (
            "You are a maintenance agent. Given observations about one "
            "code entity, list candidate work items worth dispatching "
            "to an investigator. Reply with JSON only: "
            '{"work": [{"title": "...", "type": "..."}]}. '
            "Empty list if nothing is actionable.\n\n"
            f"Entity: {eid}\nObservations:\n"
            + "\n".join(f"- {o['text']}" for o in obs))
        try:
            raw = ask(prompt, max_tokens=700)
            data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
            for w in data.get("work") or []:
                proposals.append({"entity_id": eid,
                                  "title": str(w.get("title") or ""),
                                  "type": str(w.get("type") or "")})
        except Exception as exc:  # noqa: BLE001
            proposals.append({"entity_id": eid, "error": repr(exc)})
    seen, unique = set(), []
    for p in proposals:
        key = (p.get("entity_id"), (p.get("title") or "").lower())
        if key in seen:
            continue
        seen.add(key)
        unique.append(p)
    return {"label": label, "mode": "single-agent-stateless",
            "model_calls": calls, "entities": len(by_entity),
            "observations": sum(len(v) for v in by_entity.values()),
            "proposals_raw": len(proposals),
            "proposals_exact_title_deduped": len(unique),
            "proposals": unique,
            "note": "not cost-matched; no persistent state, no "
                    "contradiction blocking, no rejection memory"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", required=True,
                    choices=["no-judge", "single-agent"])
    ap.add_argument("--repo")
    ap.add_argument("--out", required=True)
    ap.add_argument("--judge", default="stub", choices=["stub", "local"])
    ap.add_argument("--model", default="hash")
    ap.add_argument("--label", default="lite-ablation")
    ap.add_argument("--replay-report", required=True)
    args = ap.parse_args(argv)
    with open(args.replay_report) as fh:
        replay = json.load(fh)["explorer_batches"]
    if args.mode == "no-judge":
        report = run_no_judge(args.repo, args.out, args.model,
                              args.label, replay)
        print(json.dumps({"total_calls": report["total_calls"],
                          "stats": report["snapshot"]["stats"]}, indent=1))
    else:
        report = run_single_agent(replay, args.judge, args.label)
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "report.json"), "w") as fh:
            json.dump(report, fh, indent=1)
        print(json.dumps({k: report[k] for k in (
            "model_calls", "entities", "observations", "proposals_raw",
            "proposals_exact_title_deduped")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
