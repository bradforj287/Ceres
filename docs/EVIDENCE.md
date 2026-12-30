# Ceres Lite evidence and limits

This document separates four kinds of evidence that are easy to
conflate:

1. **Scripted execution** — deterministic decisions prove the store,
   contract, receipts, recovery, and workflow boundary work.
2. **Model agreement** — a model’s clustering is compared with frozen
   reference labels.
3. **Dispatch choices** — how many clusters the consolidator chose to
   dispatch or defer.
4. **Workflow outcomes** — whether dispatched work was useful.

Only the first three have meaningful measurements. Real workflow
outcome usefulness has not been measured.

Compact sanitized data: [`poc/lite/evidence.json`](../poc/lite/evidence.json).

## Headline result

On a frozen set of 31 independent observations, the clean structured
contract recognized all 23 reference issues in three repeated local
model runs, with no duplicates, false merges, false splits, collapsed
opposing claims, or outstanding work. (Pre-change evidence: that
run predates removal of the stored opposing-claim link.) Each run used 2 model calls
and about 15.4–15.9k tokens. Each dispatched 10 clusters and deferred
13.

That is **model agreement**, not independent human ground truth: the
23 reference labels were frozen prior model-generated labels. The
observation text and labels are private and withheld; hashes are
retained in the evidence data. The frozen-31 result is therefore not
externally reproducible from this checkout. The public substitutes
are the offline demo, acceptance fixtures, and behavior tests.

A raw one-prompt review of the same 31 observations also recognized
23/23, in 1 call and 7,082 tokens. At context-fitting scale, raw
review is cheaper. Ceres Lite’s value at that scale is durable state,
bounded resumable passes, dispatch identity, cooldowns, rationales,
and recovery — not token savings.

## Current evidence

All inference below used local model `glimmer_1_5`, reasoning effort
low, and temperature 0. Embeddings were `BAAI/bge-m3` unless a row
labels another mode; scripted rows are not inference.

| Evidence | Kind | Result | Dispatch |
|---|---|---|---|
| Clean-contract frozen 31, three repeats | Inference / model agreement | Each 23/23 recognized; 0 duplicates; 0 false merges/splits; 0 opposing collapsed (pre-change); 0 outstanding; 2 calls; 15,917 / 15,407 / 15,415 tokens | 10 dispatched, 13 deferred each |
| Raw one-prompt comparator | Inference / model agreement | 23/23; 0 duplicates; 1 call; 7,082 tokens | No dispatch policy |
| Small acceptance fixture | Inference | All checks pass; paraphrases grouped from complete summaries; zero semantic searches; 3 calls before cleanup, 2 calls in cleanup verification, 2 calls after opposing-link removal (hash embeddings) | Dispatched |
| Large acceptance fixture | Inference | All checks pass; buried match found by retrieval; opposing claim kept in a separate ordinary cluster; singleton dispatched; repeated weak signal deferred; 5 calls before cleanup, 4 calls in cleanup verification (pre-change link behavior), 5 calls after link removal (hash embeddings) | Mixed dispatch/defer as designed |
| Small/large acceptance fixtures | Scripted executor | All checks pass; small 2 scripted turns, large 10 scripted turns | As scripted |
| Offline demo | Scripted executor | Paraphrases grouped; linked key idempotent; keep/cosmetic/linked deferred; dummy outcomes recorded | 2 dispatched, 3 deferred |

Scripted “model calls” are deterministic turns, not inference.

## Output-format diagnosis

Earlier batch JSON failures were investigated because they had been
attributed to client output-token truncation. The evidence does not
support that explanation:

- failing replies were far below their requested caps;
- reconstructing the historical JSON prompt at the original cap
  parsed successfully;
- raising the cap did not change the parsed result;
- structured decisions parsed;
- native tool calls parsed after an adapter bug was fixed: prose had
  hidden the tool call, so native calls now take precedence;
- clean-contract repeats parsed 3/3.

The exact early-stop mechanism remains unknown because original raw
responses and finish reasons were not preserved. The important
cleanup consequence is that no legacy line decoder or local output
hack is needed in the active path. Supported formats are structured
decisions and native tool calls. Malformed supported-format input is
rejected before mutation and covered by tests.

## Historical comparisons

These results explain design evolution. They are not current
economics and their runners were removed from the current checkout.
Historical code and full result sets remain at commit
[`6025bcd4e4e63ae35588b2f2f80ea0363dbedf20`](https://github.com/bradforj287/Ceres/tree/6025bcd4e4e63ae35588b2f2f80ea0363dbedf20).

### Batching and recovery

A fair rerun of the frozen 31 compared raw review, a fixed pipeline,
single-decision agentic mode, and batch modes. All arms recognized
23/23 reference issues with no false merges. Batch-all-31 used 83
calls and 296,277 tokens, versus 135 calls and 513,161 tokens for
single-decision mode. Raw review remained far cheaper at 1 call and
7,082 tokens.

The clean contract later reduced the agentic cost to 2 calls and
about 15.5k tokens by supplying complete context and removing
self-imposed batch/output restrictions. It also dispatched more
conservatively: 10 of 23, versus 21 of 23 in the earlier batch arm.
That is a judgment difference, not evidence that either dispatch
rate is more useful. Dispatch policy was intentionally not
recalibrated during repository cleanup.

### Original Task D scoring flaw

An earlier run reported the agentic path at 15/23. That score
conflated recognition with prioritization and did not export deferred
or pending clusters. The fair rerun showed all arms recognized
23/23; the eight apparent misses were a scoring/recovery artifact.
Their exact identities are unrecoverable from the original report
and are marked unknown rather than reconstructed. Do not cite 15/23
as current performance.

### Fixed pipeline and standing simulations

The removed fixed pipeline scored 33/33 on a longitudinal simulation
and completed a planted-codebase simulation. Those were pipeline
results, not agentic-consolidator results, and the runner is no
longer in the checkout. They are historical evidence that the signal
model could work, not a current regression gate.

Pairwise arbitrary-observation evaluation, raytracer replay,
ablations, and a realistic-codebase trial similarly informed the
design but depended on removed pipeline/full-graph machinery or
private inputs. Their detailed artifacts remain in Git history.

## What is proven

Within the limits above, the reference implementation demonstrates:

- arbitrary observations can be recorded cheaply and independently;
- paraphrases can be grouped without structured predicates;
- opposing claims can be kept in separate ordinary clusters
  without a stored relationship;
- reinforcement and distinct authors are durable evidence;
- a consolidator can choose retrieval based on context completeness;
- structured decisions can be validated before mutation;
- batch receipts prevent duplicate replay;
- pending decisions and reserved dispatches recover after restart;
- one cluster epoch creates at most one workflow;
- external composite keys are active-scoped, refreshable by source
  confirmation, reusable after expiry, and traversable;
- active-only lifecycle, final expiry, evidence/workflow clocks,
  ownership protection, TTL/cooldown/suppression/recurrence;
- malformed structured/native input does not mutate state;
- idle passes make zero model calls.

## What is not proven

- **Workflow usefulness.** No arm measures `done` versus `no_action`
  rates, investigator time saved, duplicate work avoided in a real
  system, or whether the 10 dispatched frozen-31 clusters were the
  right 10.
- **Long-history economics.** The frozen set fits in context. The
  important unmeasured regime is many days of observations and more
  cluster history than fits in one prompt.
- **Stronger-model economics.** A hosted or stronger consolidator may
  change quality and cost; that experiment is held for review.
- **Dispatch calibration.** Dispatch is judgment with rationale, but
  the reference defaults and playbook bias have not been tuned
  against real outcomes.
- **Independence quality.** Distinct authors approximate independent
  agents. Shared prompts, shared context, or coordinated writers can
  still create correlated traces.
- **Trust and poisoning.** Malicious or low-quality observations,
  author spoofing, and reinforcement gaming are not addressed.
- **Distributed consistency.** SQLite transactions prove local
  atomicity, not multi-writer or multi-region behavior.
- **Retention and privacy.** Final expiry retains archive history;
  physical deletion, access control, and sensitive-observation
  handling are deployment policies.
- **Embedding generality.** Semantic retrieval was measured with one
  embedding model. Identifier blindness and opposite-claim similarity
  remain known retrieval hazards; agent inspection is required.

## Ordinary opposing-claim behavior

Current behavior tests cover opposing reports in both arrival orders,
repeats reinforcing only their own claim, exact identifier lookup
with ten repeated supporting reports plus a late pending Billing
reader report, simulated investigator refresh/pause, open and
`not_yet` workflow lifecycles without duplicate removal or automatic
cancellation, restart recovery, legacy competition rows left
untouched/unread, and external-key atomicity/orphan repair. These are
deterministic behavior tests, not new inference or workflow-outcome
evidence. Long-history and dispatch-calibration experiments remain
held.

## Active-only lifecycle behavior

Deterministic clock tests cover dated examples A/B/C, boundary
behavior before/at/after expiry without a sweep, stale join/dispatch
rejection without partial mutation, second-sweep idempotence,
reserved/open/`not_yet` ownership past TTL, terminal windows and
recurrence, expired exact-match filtering before ranking/limit/
totals/context, direct-ID unavailability, resumed-context exclusion,
pending-observation backlog expiry, external weekly refresh/silence/
late delivery/reuse, simultaneous imports, migrated-database key
reuse, receipt replay stripping expired identity from the entire
response and summary while preserving an active control ref,
recurrence counted from source confirmation strictly after closure,
and routine index/query-plan checks with many retired rows. These are
executor/store behavior tests, not inference or workflow-outcome
evidence. Local-model acceptance fixtures also passed after the
lifecycle change (small 3 calls, large 5 calls, hash embeddings).
Scale, hosted-model, and dispatch-calibration experiments remain
held.

## Reproducibility

Public offline checks:

```bash
python3 poc/lite/demo.py
python3 poc/lite/agentic_eval.py
python3 -m unittest poc.tests.test_ceres_lite
```

Model-mode fixtures require a configured OpenAI-compatible endpoint
and optional semantic embedding dependency:

```bash
python3 -m pip install -r requirements-optional.txt
CERES_LITE_BASE_URL=https://api.example.com/v1 \
CERES_LITE_MODEL=<served-model-id> \
python3 poc/lite/agentic_eval.py --mode model \
  --embedding-model BAAI/bge-m3
```

The frozen-31 inference result cannot be rerun from public data
because the observation text and reference labels are withheld. Its
input and label hashes, model settings, token counts, dispatch
counts, and caveats are retained so the claim remains auditable
without publishing private traces.
