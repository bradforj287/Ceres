#!/usr/bin/env python3
"""Diagnose local-model batch truncation without tuning blindly.

Experiments (one variable at a time):
A  labeled reconstruction of the historical JSON batch at its
   original client cap (the original prompt/response were not
   preserved with finish reasons, so this cannot prove every old run)
B  same prompt/schema at 8k/16k/32k requested output tokens
C  fixed supported limit: canonical structured decisions vs legacy
   line format vs native tool schema (if the endpoint accepts it)
D  clean contract, complete prepared context, adaptive batching on
   the frozen 31 observations is run via taskd_trial.py clean31;
   this script records the decisive prompt-level comparison repeats.

Output is sanitized: hashes, settings, finish reasons, usage,
latency, parse category/offset, operation counts.  No prompt or raw
response text is written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
sys.path.insert(0, POC)
sys.path.insert(0, os.path.join(POC, "scripts"))
import kg as kgmod  # noqa: E402
from lite.contract import PLAYBOOK, TOOL_SPECS  # noqa: E402
from lite.runtime_adapter import (  # noqa: E402
    ModelOutputError, OpenAICompatibleAdapter, parse_model_action)


def synthetic_observations(count=31):
    return [{
        "id": f"obs:{i}",
        "text": (f"module_{i % 7} helper_{i} appears unused; "
                 f"no callers found in the current tree ({i})"),
        "author": f"agent:{i % 8}",
    } for i in range(count)]


def structured_prompt(observations):
    return (
        PLAYBOOK + "\n\nTools:\n" +
        "\n".join(f"- {v}" for v in TOOL_SPECS.values()) +
        "\n\nPrepared context (completeness is explicit):\n" +
        json.dumps({
            "selected_observations": observations,
            "cluster_history": {"state": "empty", "total": 0,
                                "returned": 0, "complete": True,
                                "summaries": []},
            "outstanding_counts": {"unclustered": len(observations),
                                   "awaiting_judgment": 0,
                                   "reserved_dispatch": 0},
        }, separators=(",", ":")) +
        "\nSubmit structured decisions for every observation, then "
        "finish on the next turn. Exactly one JSON object only.")


def legacy_prompt(observations):
    return (
        "You are the consolidator. Cluster these observations and "
        "dispatch or defer each cluster. Reply ONLY with legacy lines:\n"
        "apply_consolidation diagnosis\n"
        "create|new1|obs:0,obs:1|summary|reason\n"
        "dispatch|new1|title|reason\n"
        "defer|new2|reason\n\nObservations:\n" +
        json.dumps(observations, separators=(",", ":")))


def historical_json_prompt(observations):
    """Labeled reconstruction, not the unpreserved original prompt."""
    return (
        "You are the consolidator agent. Reply with exactly one JSON "
        "object: {\"tool\":\"apply_consolidation\",\"args\":{"
        "\"batch_id\":\"diagnosis\",\"operations\":[{\"kind\":\"create\","
        "\"ref\":\"new1\",\"observations\":[\"obs:0\"],"
        "\"summary\":\"...\",\"reason\":\"...\"},{\"kind\":\"dispatch\","
        "\"target\":\"new1\",\"title\":\"...\",\"reason\":\"...\"}]},"
        "\"reason\":\"...\"}. Include create plus dispatch/defer "
        "operations for every observation. No prose.\n\n" +
        json.dumps(observations, separators=(",", ":")))


def run_one(label, prompt, max_tokens, *, tools=None,
            response_format=None):
    adapter = OpenAICompatibleAdapter(
        max_tokens=max_tokens, tools=tools,
        response_format=response_format, role=label)
    record = {
        "label": label,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "prompt_chars": len(prompt),
        "requested_max_tokens": max_tokens,
        "adapter_config": adapter.config(),
    }
    try:
        response = adapter(prompt)
    except Exception as exc:
        record.update(outcome="runtime_error",
                      error=f"{type(exc).__name__}: {exc}",
                      diagnostics=adapter.calls[-1]
                      if adapter.calls else {})
        return record
    record["diagnostics"] = response.diagnostics
    try:
        action = parse_model_action(response.text)
    except ModelOutputError as exc:
        record.update(
            outcome="parse_rejected", parse_category=exc.category,
            parse_error=str(exc), parse_offset=exc.offset,
            operation_count=0)
        return record
    args = action.get("args") or {}
    operations = args.get("operations") or args.get("decisions") or []
    record.update(outcome="parsed", tool=action.get("tool"),
                  operation_count=len(operations))
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--observations",
                        help="frozen observations JSON (private; "
                             "only its hash/count are recorded)")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--original-cap", type=int, default=1400,
                        help="historical demo/trial client cap")
    args = parser.parse_args(argv)

    if args.observations:
        with open(args.observations, "rb") as handle:
            raw = handle.read()
        observations = json.loads(raw)
        if isinstance(observations, dict):
            observations = observations.get("observations") or []
        input_sha = hashlib.sha256(raw).hexdigest()
        input_label = "frozen observations (private text withheld)"
    else:
        observations = synthetic_observations()
        input_sha = hashlib.sha256(json.dumps(
            observations, sort_keys=True).encode()).hexdigest()
        input_label = "synthetic reconstruction fixture"

    judge = kgmod.get_judge("local")
    judge.start()
    try:
        probe = OpenAICompatibleAdapter().probe_serving_config()
        # Sanitized probe: keep model ids/config, drop raw payloads.
        probe.pop("models_endpoint", None)
        historical = historical_json_prompt(observations)
        structured = structured_prompt(observations)
        legacy = legacy_prompt(observations)
        experiments = {
            "A_reconstruction_original_cap": run_one(
                "A", historical, args.original_cap),
            "B_vary_output": [
                run_one(f"B-{limit}", historical, limit)
                for limit in (8000, 16000, 32000)],
            "C_format_fixed_16000": {
                "structured": run_one("C-structured", structured, 16000),
                "legacy_line": run_one("C-legacy", legacy, 16000),
                "native_tool_schema": run_one(
                    "C-native", structured, 16000,
                    tools=[{
                        "type": "function",
                        "function": {
                            "name": "submit_decisions",
                            "description": "Submit structured "
                                           "consolidation decisions",
                            "parameters": {
                                "type": "object",
                                "properties": {
                                    "batch_id": {"type": "string"},
                                    "decisions": {
                                        "type": "array",
                                        "items": {"type": "object"}}},
                                "required": ["decisions"]}}}],
                    ),
            },
            "D_clean_contract_repeats": [
                run_one(f"D-{i + 1}", structured, 16000)
                for i in range(max(1, args.repeats))],
        }
    finally:
        judge.close()

    report = {
        "input_label": input_label,
        "input_sha256": input_sha,
        "observation_count": len(observations),
        "serving_config_probe": probe,
        "experiments": experiments,
        "interpretation_rules": {
            "length_stop_plus_higher_limit_success":
                "supports client-cap hypothesis",
            "normal_stop_invalid_syntax":
                "points to formatting/model behavior",
            "absent_finish_reason":
                "cause remains uncertain",
            "reconstruction_limit":
                "mechanism evidence only; original prompts/responses "
                "and finish reasons were not preserved",
        },
    }
    with open(args.out, "w") as handle:
        json.dump(report, handle, indent=1, default=str)
    print(json.dumps({
        "input": input_label, "observations": len(observations),
        "A": experiments["A_reconstruction_original_cap"]["outcome"],
        "B": [(r["requested_max_tokens"], r["outcome"],
               (r.get("diagnostics") or {}).get("finish_reason"))
              for r in experiments["B_vary_output"]],
        "C": {k: v["outcome"] for k, v in
              experiments["C_format_fixed_16000"].items()},
        "D": [r["outcome"] for r in
              experiments["D_clean_contract_repeats"]],
    }, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
