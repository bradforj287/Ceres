# Ceres Lite (`poc/lite/`)

Same repo as full Ceres, new clearly separated folder — not a new
repo (2026-12-29). Rationale: Lite is evaluated *against* full
Ceres on identical scenarios, sharing the judge, embedder, planted
codebase, longitudinal simulation, and external-trial harness in
`poc/`. A separate repo would fork that evidence base; a root-level
`lite/` would imply a product/library split that the mission
explicitly excludes. `poc/lite/` keeps the comparison honest and the
shared code shared.

- **Full Ceres** (`poc/kg.py`, `poc/miner.py`, …): exploratory
  reference implementation. General graph, six core edge types plus
  descriptive edges, splitter/triage/miner/sweep roles. It discovered
  the load-bearing invariants.
- **Ceres Lite** (this folder): arbitrary-observation-first
  simplified executable-spec candidate. Entities + atomic
  observations + candidate work + append-only event log;
  relationships as foreign keys / ID arrays / canonical pointers /
  status fields; explicit identity/aliases; one periodic
  consolidator; judge only for ambiguous duplicate / contradiction /
  linking / alias / work-duplicate cases; false splits biased over
  false merges. Work items are candidates for an external
  investigator/executor workflow, not executed by Ceres itself.

Design: `docs/LITE-DESIGN.md` (stigmergic core),
`docs/LITE.md` (implementation + comparison results), and
`docs/LITE-REFERENCE-IMPLEMENTATION.md` (porting walkthrough:
core / contract / runtime-adapter boundaries).

## Layout

| File | What |
|---|---|
| `core.py` | LiteKG storage + pipeline Consolidator baseline + dispatch/outcome/recall |
| `contract.py` | **Canonical agent contract:** playbook, structured decision schema, prepared-context completeness, envelope validation |
| `agentic.py` | **Primary path:** durable core tools + agent-controlled runner, cluster-owned dispatch reservation |
| `runtime_adapter.py` | Removable model-runtime adapter: endpoint, output limits, diagnostics, legacy line decoder |
| `truncation_diagnosis.py` | Sanitized A/B/C/D truncation diagnosis experiments |
| `agentic_eval.py` | Acceptance fixtures: agent-selected retrieval/dispatch/defer |
| `taskd_trial.py` | Overlapping-observer realistic trial, raw/pipeline/agentic replay, blind review |
| `results-batching-recovery.json` | Sanitized batching/recovery evidence: manifest, old vs fair rerun, per-issue rows, failures, token breakdown |
| `results-reference-implementation.json` | Sanitized Dec 30 diagnosis/clean-contract evidence: serving config, A/B/C/D experiments, per-turn diagnostics, frozen-31 repeats |
| `demo.py` | Agentic demo (`--path pipeline` for baseline) |
| `longitudinal.py` | 90-day / 33-checkpoint sim, Lite swapped in |
| `full_sim.py` | Standing planted-codebase full simulation, Lite |
| `external.py` | Raytracer external trial / replay, Lite |
| `ablation.py` | No-judge ablation + stateless single-agent baseline |
| `arbitrary_eval.py` | 30 labeled arbitrary-observation pairs |
| `../tests/test_lite.py` | Lite invariant tests |

Run from repo root, e.g.
`python3 poc/lite/longitudinal.py --out /tmp/lite-long`,
`python3 poc/lite/arbitrary_eval.py --judge local`.


Batching/recovery reproduction (private frozen inputs identified by
SHA-256 in the evidence manifest):

```bash
python3 -m unittest poc.tests.test_lite
python3 poc/lite/demo.py
python3 poc/lite/agentic_eval.py --judge scripted
python3 -m unittest poc.tests.test_lite.ReferenceImplementationContractTest
python3 poc/lite/taskd_trial.py   --observations <frozen-observations.json>   --gold-file <prior-report.json>   --out <out-dir> --judge local --model BAAI/bge-m3 --repeat-batch
```
