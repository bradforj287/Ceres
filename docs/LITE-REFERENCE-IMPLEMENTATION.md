# Ceres Lite reference implementation walkthrough

Status: Dec 30, 2026 reference-implementation cleanup. This document
is the porting map. It distinguishes the transferable consolidation
design from local model-runtime accommodations.

## The three boundaries

| Boundary | Canonical files | What belongs there |
|---|---|---|
| Durable core | `poc/lite/core.py`, `poc/lite/agentic.py` (`ConsolidatorTools`, `AgenticConsolidator`) | Observations, cluster identity, reinforcement, decay, eligibility/scope checks, operation receipts, dispatch reservations, idempotency, restart recovery |
| Agent contract | `poc/lite/contract.py` | Playbook, prepared-context completeness, read-tool descriptions, structured decision schema, decision-to-operation translation, whole-envelope validation, truthful result/history compaction |
| Runtime adapter | `poc/lite/runtime_adapter.py` | Model endpoint, requested output-token limit, effort/sampling/stop settings, response decoding, native tool calls, finish/usage diagnostics, legacy line protocol |

Porting rule: **keep the core and contract; replace the adapter.**
A different model runtime should not change what it means to cluster
an observation, preserve a competing claim, dispatch, defer, or leave
evidence unresolved.

## Canonical decision contract

The agent submits one structured decision per issue:

```json
{
  "tool": "submit_decisions",
  "args": {
    "batch_id": "stable-submission-id",
    "decisions": [{
      "ref": "issue-1",
      "observation_ids": ["obs:1", "obs:2"],
      "action": "create",
      "summary": "legacy_status_code appears unread",
      "disposition": "dispatch",
      "title": "Investigate removing legacy_status_code",
      "rationale": "two independent traces agree; no prior workflow"
    }]
  },
  "reason": "complete context supplied"
}
```

Actions:

- `create` — new cluster from the listed observations.
- `join` — add observations to an existing cluster (`target`).
- `preserve_competing` — new separate cluster linked as competing
  with `competing_target`; opposing claims never merge.
- `existing` — disposition-only decision for a durable cluster, e.g.
  one awaiting judgment after restart.
- `unresolved` — explicitly leave evidence unclustered/awaiting
  rather than forcing a cluster.

Dispositions are `dispatch`, `defer`, or `unresolved`, each with a
specific rationale. `contract.decisions_to_operations` translates
decisions to the lower-level validated operations;
`contract.validate_operation_envelope` structurally validates the
whole batch before any mutation or receipt persistence. Semantic
failures (scope, eligibility, cooldown, workflow identity) still
produce per-operation receipts, and dependents of a failed create
are rejected explicitly.

## Prepared context

The runner prepares context once per pass:

- selected observations and whether they are all unclustered input;
- database/outstanding counts;
- clusters awaiting judgment and reserved dispatches;
- cluster-history state: `empty`, `complete`, or `partial`, with
  total/returned/next-cursor/complete;
- all cluster summaries and relevant prior outcomes when they fit
  the configured summary-context limit;
- configured resource budgets, stated outside the playbook.

Empty history is not partial history, and a partial page is never
reported as complete. Read-tool result formatting preserves every
item in the returned page. Action-history compaction keeps complete
records only, inserts an explicit omission marker, and allows a
repeated read after the prior result has been evicted.

## What was a hack, and where it went

| Earlier accommodation | Disposition |
|---|---|
| Playbook: batches ≤3 operations | Removed. Batch size is adaptive to evidence and the configured output budget. |
| Playbook: summaries/titles ≤8 words, reasons ≤6 words | Removed. Rationale quality is part of the contract. |
| Canonical line protocol (`create\|ref\|obs\|summary\|reason`) | Moved to `runtime_adapter.py` as a legacy decoder only. The canonical contract is structured JSON decisions. |
| Per-response `max_tokens` values scattered through trials/demo | Adapter/experiment configuration (`--output-tokens`, `--clean-output-tokens`), recorded in diagnostics. Not a consolidation requirement. |
| Parse retry saying “smaller batch (≤2 operations)” | Replaced with category/offset/correction delivered in the next prompt; splitting is adaptive, accepted work is never replayed. |
| 6,000-character slice through serialized history | Replaced with complete-record compaction plus omission markers. |
| Result formatter exposing 10 summaries while reporting complete | Fixed; pagination is truthful and final prompt completeness is regression-tested. |
| Duplicate-read guard blocking forever | Guard now applies only while the prior complete result remains visible. |
| Malformed partial batch mutating before `IndexError` | Whole-envelope structural validation before mutation; legacy lines are arity-validated in the adapter. |

Retained, with evidence required:

- The legacy line decoder remains in the adapter until diagnosis
  shows structured decisions are reliable enough on the local
  runtime to delete it. It is not part of the transferable contract.
- Bounded passes, pending-first recovery, cluster-owned dispatch
  reservations, and idempotency keys are core correctness, not
  workarounds.

## Runnable synthetic example

Scripted (deterministic, no inference):

```bash
python3 poc/lite/demo.py
python3 poc/lite/agentic_eval.py --judge scripted
python3 -m unittest poc.tests.test_lite.ReferenceImplementationContractTest
```

Local model through the removable adapter:

```bash
# On the machine serving the local model:
python3 poc/lite/demo.py --judge local --model BAAI/bge-m3 \
  --output-tokens 8000
python3 poc/lite/agentic_eval.py --judge local \
  --model BAAI/bge-m3 --output-tokens 8000
```

Scripted results prove executor/contract behavior only. Local-model
results are labelled separately and carry per-turn diagnostics:
prompt hash, requested/effective limits, usage, reasoning tokens if
reported, latency, HTTP status, finish reason, text/native-tool
shape, parse category/offset, operation count, retry decision, and
outstanding work before/after.

## Truncation diagnosis

```bash
python3 poc/lite/truncation_diagnosis.py \
  --observations <frozen-observations.json> \
  --out /tmp/truncation-diagnosis.json --repeats 3
```

Experiments: labeled reconstruction at the historical client cap;
same prompt at 8k/16k/32k requested output tokens; structured vs
legacy-line vs native-tool-schema at a fixed limit; clean-contract
repeats. The original failing prompts/responses and finish reasons
were not preserved, so a reconstruction can establish a mechanism
without proving every historical failure. Absent finish reasons,
the cause remains explicitly uncertain.

Frozen-31 clean-path comparison:

```bash
python3 poc/lite/taskd_trial.py \
  --observations <frozen-observations.json> \
  --gold-file <prior-report.json> \
  --out <out-dir> --judge local --model BAAI/bge-m3 \
  --only-agentic --arms clean31 --clean-output-tokens 16000 \
  --clean-repeats 2
```

The 23 reference labels are frozen model-generated labels; scores
measure model agreement, not independent human ground truth.
Recognition, dispatch, deferral, unresolved, and outstanding work
are reported separately.

## Dec 30 evidence summary

Full sanitized evidence:
`poc/lite/results-reference-implementation.json`.

- Historical batch failures were almost certainly not client-cap
  truncation: retained totals rule out cap hits in four failing
  arms and allow at most one in the others. Original finish
  reasons/raw responses were not preserved, so the exact early-stop
  mechanism remains unknown.
- Reconstruction at cap 5,000 parsed (finish `stop`, 2,540
  completion tokens). Same prompt at 8k/16k/32k parsed identically
  (2,618 completion tokens), so higher caps changed nothing.
- At fixed 16k: structured decisions parsed 23 decisions; legacy
  line parsed 44 operations; native tool schema parsed 23
  decisions after fixing an adapter bug where accompanying prose
  hid the native tool call. The initial native failure is retained
  in the evidence file.
- Clean-contract prompt repeats parsed 3/3. Frozen-31 clean arms
  each recognized 23/23 reference issues, 0 duplicates, 0 false
  merges, 10 dispatched / 13 deferred, 0 outstanding, in 2 model
  calls and 15,407-15,917 tokens.
- Local-model acceptance fixtures all checks pass (small 3 calls,
  large 5 calls). Scripted fixtures/demo are labelled executor
  evidence, not inference.
- Transferable behavior is the core + contract. Runtime-specific
  behavior is confined to the adapter: endpoint, requested output
  limit, effort/sampling/stop, native-tool decoding, diagnostics,
  and the legacy line decoder.
- Standing simulations: longitudinal 33/33, 75 calls; planted
  codebase full simulation 45 calls, working tests pass. These use
  the Lite pipeline runner; frozen clean31 and acceptance fixtures
  use `AgenticConsolidator`.
