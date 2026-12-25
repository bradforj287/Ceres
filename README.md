# Ceres

**Ceres: a memory layer for coordinating maintenance agents over a
codebase — entities, observations, a consolidation sweep, and mined
work items.**

Point a fleet of agents at a codebase and they rediscover the same
deprecated field, re-argue whether a flag is permanent, and propose
the same cleanup three times. Ceres is the shared memory that stops
that: agents write cheap, uncoordinated observations; an offline
consolidation sweep dedupes them, flags contradictions, and derives
maintenance work; resolutions become durable knowledge the next agent
finds instead of re-litigating.

Two lanes feed one graph:

- **Structured / golden path.** Feature flags (or any registry with
  canonical IDs) sync in deterministically: entities upserted by ID,
  removal work auto-created with preconditions (e.g. removable 30
  days after rollout completes). No judge, no dedup problem —
  identity is authoritative.
- **Fuzzy observation path.** Explorer and working agents drop
  observations ("`legacy_status_code` is deprecated, reporting still
  reads it") with provenance. Writes are cheap and never block. The
  sweep mines them: embedding shortlists + an LLM judge classify
  duplicate / contradicts / related, entity duplicates merge via
  `same_as`, work items are derived or proposed by a two-tier miner
  (cheap triage flips a `worth_mining` bit; a stronger agent proposes
  concrete work). Work itself is deduped — hard identity keys for
  structured work, fuzzy dedup for mined work.

Core ideas, each measured rather than asserted (see
[`docs/DESIGN.md`](docs/DESIGN.md) · [Database reference](docs/DATABASE.md) · [Test coverage](docs/TEST-COVERAGE.md)):

- **Embeddings are a candidate generator, not a dedup decider.**
  Similarity measures aboutness, not intent: "remove X" and "keep X"
  are near-identical vectors. Embeddings shortlist; a judge decides.
- **Edges are assertions.** Merges and contradictions are typed edges
  with provenance and temporal validity (`valid_from`/`valid_until`).
  Nothing is deleted; a wrong merge is a deletable edge, and "what did
  we believe in March?" is answerable.
- **Hybrid search.** Embedding similarity + BM25 keyword search,
  fused by reciprocal rank fusion — embeddings find paraphrases,
  BM25 is exact on identifiers, each covers the other's blind spot.
- **Authority split.** Deterministic sources auto-create work; judged
  claims only propose it. Contradicted work blocks until resolution.

## Quickstart

```sh
pip install -r requirements.txt

# Deterministic test suite (no model downloads, no LLM needed):
python3 poc/tests/test_suite.py

# Seeded demo, plumbing mode (lexical stub judge + hash embedder):
cd poc && python3 demo.py --judge stub --model hash && cd ..

# Similarity utility (downloads embedding models on first use):
python3 constellation-lab/sim.py "Remove the legacy field" "Keep the legacy field"
```

For the real pipeline you need an OpenAI-compatible LLM endpoint —
a local model via Ollama / llama.cpp / vLLM, or a cheap remote
model. Configure and run the numbered pipeline against the planted
test codebase:

```sh
export CERES_LLM_BASE_URL=http://127.0.0.1:11434/v1   # Ollama default
export CERES_LLM_MODEL=llama3.1                        # your model
python3 poc/scripts/run-all.py
```

Or drive each step yourself — `01-sync-flags` → `02-explore` →
`03-sweep` → `04-triage` → `05-mine` → `06-work` → `07-search`,
each with `--help`. See [`poc/TESTCODEBASE.md`](poc/TESTCODEBASE.md)
for the end-to-end test on a planted-issue codebase and its results.

## Layout

- [`docs/DESIGN.md`](docs/DESIGN.md) — full design: golden example,
  embedding evidence and model decision record, architecture, data
  model, work generation, dedup, open questions. Readable cold.
- `poc/` — working proof of concept: SQLite graph (`kg.py`), two-tier
  miner (`miner.py`), numbered pipeline scripts, planted test
  codebase, deterministic test suite, before/after graph UI.
  See [`poc/README.md`](poc/README.md).
- `constellation-lab/sim.py` — two-text cosine-similarity CLI for
  calibrating intuition about embedding scores.

## Status

Proof of concept. The end-to-end loop works (ingest → explore →
sweep → triage → mine → claim/complete real work, scored against
planted ground truth), and the design doc records what is proven,
what is measured, and what is still an open question — trust
weighting and contradiction-resolution policy chief among them.

## License

MIT — see [`LICENSE`](LICENSE).
