#!/usr/bin/env python3
"""Knowledge-graph proof of concept.

Three node kinds + typed edges:
  entities      durable things with identity (knob, service, schema field, ...)
  observations  immutable, append-only claims (text, author, provenance, embedding)
  work_items    derived, disposable units of actionable work with a lifecycle
  edges         typed, directed assertions with provenance + confidence

Write path is cheap (embed + store, no judge). The offline sweep is the
garbage collector: embedding shortlists -> judge -> typed edges. A wrong
merge is a deletable edge, never destroyed data.

Structured ingestion (sync-flags) is a separate deterministic write path:
a structured source of truth upserts entities by canonical ID and creates
work items by rule, no judge involved.

Usage: python kg.py --help ; python kg.py demo
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

# --------------------------------------------------------------------------
# Embeddings (pluggable). Default: MiniLM via sentence-transformers, CPU.
# A deterministic hashing embedder exists ONLY so the code can be exercised
# where sentence-transformers is unavailable; it is not a semantic model.
# --------------------------------------------------------------------------

DEFAULT_MODEL = "BAAI/bge-m3"  # chosen 2026-12-24: 8192-token window covers 500-word cap

# the maintainer's decision (Dec 24, 2026): 500-word cap on ALL free-form text that
# gets embedded — observation text, entity name+description, work-item
# title+description. ~500 words ≈ 670 tokens, so the embedding model must
# natively cover that window (no silent truncation, ever: reject at write).
# Rationale: atomicity (one claim per observation), dilution (long texts
# average away the signal), truncation (text past the model window is
# invisible to similarity search). Structured fields (IDs, status,
# timestamps, provenance refs) are exempt — they are not embedded.
MAX_FREE_FORM_WORDS = 500


def check_word_cap(text: str, what: str) -> None:
    n = len(text.split())
    if n > MAX_FREE_FORM_WORDS:
        raise ValueError(
            f"{what} is {n} words, over the {MAX_FREE_FORM_WORDS}-word cap for "
            f"embedded free-form text. Split it into atomic observations or "
            f"shorten it; text is never silently truncated.")


class Embedder:
    name = "abstract"

    def encode(self, texts: list[str]):
        raise NotImplementedError


class STEmbedder(Embedder):
    def __init__(self, model: str = DEFAULT_MODEL):
        # Project-local HF cache so runs are self-contained / offline-capable.
        here = os.path.dirname(os.path.abspath(__file__))
        os.environ.setdefault("HF_HOME", os.path.join(here, ".hf-cache"))
        # Reuse constellation-lab's cache if present (weights already there).
        sibling = os.path.join(here, "..", "constellation-lab", ".hf-cache")
        if not os.path.isdir(os.environ["HF_HOME"]) and os.path.isdir(sibling):
            os.environ["HF_HOME"] = os.path.abspath(sibling)
        from sentence_transformers import SentenceTransformer

        self.name = model
        self.model = SentenceTransformer(model, device="cpu")

    def encode(self, texts):
        import numpy as np

        v = self.model.encode(texts, normalize_embeddings=True)
        return np.asarray(v, dtype="float32")


class HashEmbedder(Embedder):
    """Bag-of-words hashing vectors. Test scaffolding, NOT semantic."""

    name = "hash-bow (non-semantic test embedder)"
    dim = 384

    def encode(self, texts):
        import numpy as np

        out = np.zeros((len(texts), self.dim), dtype="float32")
        for i, t in enumerate(texts):
            for tok in re.findall(r"[a-z0-9_]+", t.lower()):
                h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
                out[i, h % self.dim] += 1.0
            n = float((out[i] ** 2).sum() ** 0.5)
            if n:
                out[i] /= n
        return out


def get_embedder(model: str) -> Embedder:
    if model == "hash":
        return HashEmbedder()
    return STEmbedder(model)


def vec_to_blob(v) -> bytes:
    import numpy as np

    return np.asarray(v, dtype="float32").tobytes()


def blob_to_vec(b: bytes):
    import numpy as np

    return np.frombuffer(b, dtype="float32")


# --------------------------------------------------------------------------
# Judge (pluggable). Interface: classify(text_a, text_b, kind) -> dict with
# verdict in {duplicate, contradicts, related, unrelated} for observations,
# {duplicate, related, unrelated} for entities; plus confidence, raw, latency.
# --------------------------------------------------------------------------

PROMPT_VERSION = "2026-12-29-arbitrary-first-v4"

JUDGE_PROMPT = """You are the dedup judge for a knowledge graph. Two {kind} records follow.
Classify their relationship. Definitions:
- duplicate: they assert the same fact / call for the same change, same target, same conditions, just worded differently.
- contradicts: they are about the same target but assert incompatible facts or opposite recommendations (e.g. remove X vs keep X).
- related: same topic/target area but different facts; neither duplicates nor contradicts.
Scope matters: if one record covers a subset, a different condition, a different environment, or only part of the other's claim, they are "related", NOT "duplicate", even if the wording is close. Different numeric values, thresholds, or identifiers are different facts unless the records clearly describe the same defect with a derived-detail disagreement. When unsure between duplicate and related, choose related: a false split is cheaper than a false merge.
For contradicts, also set blocks_work: true only if resolving the disagreement could change what maintenance action should be taken (opposite recommendations, or one record negates the other's reason to act). Set blocks_work false when both records identify the same defect/remedy and disagree only on a derived detail, magnitude, or consequence; record the dispute without freezing the shared remedy.
Records may carry [observed DATE] prefixes. A later state change (migrated, removed, reintroduced, zero readers) superseding an earlier state description is "related", NOT "contradicts": the world changed. Opposite recommendations (remove X vs keep X / do not remove X) are ALWAYS "contradicts", whatever the dates.
- unrelated: different topics.

Record A: {a}
Record B: {b}

Reply with ONLY a JSON object, no other text:
{{"verdict": "duplicate|contradicts|related|unrelated", "confidence": 0.0-1.0, "blocks_work": true, "reason": "one short sentence"}}"""

ENTITY_PROMPT = """You are the entity-resolution judge for a knowledge graph. Two entity records follow.
Classify: "duplicate" only if they denote the very same real-world thing (same field/service/flag/class/method, possibly renamed). Similar purpose, similar name, or similar description is NOT identity: distinct classes/methods with different exact identifiers are "related" unless the records explicitly support a rename/alias. "unrelated" otherwise.

Entity A: {a}
Entity B: {b}

Reply with ONLY a JSON object, no other text:
{{"verdict": "duplicate|related|unrelated", "confidence": 0.0-1.0, "reason": "one short sentence"}}"""

LINK_PROMPT = """You are the entity-linking judge for a knowledge graph. An observation arrived without a link to the entity it is about. Decide whether it refers to the candidate entity (possibly by description rather than by exact identifier).
- link: the observation is about this entity.
- no_link: it is about something else, or too vague to attach.

Observation: {a}
Candidate entity: {b}

Reply with ONLY a JSON object, no other text:
{{"verdict": "link|no_link", "confidence": 0.0-1.0, "reason": "one short sentence"}}"""

SPLIT_PROMPT = """You are the claim splitter for a knowledge graph. Observations must be atomic: one fact or one recommendation about one target. Explorer agents often bundle several claims into one observation, which defeats duplicate detection and contradiction flagging (a bundle is judged "related" to everything).

Split the observation below into its atomic claims:
- One claim = one independently actionable or independently contradictable fact/recommendation about one target. "X is deprecated" and "Y still reads X" are two claims. "Remove X once Y migrates" is ONE claim (the condition qualifies the recommendation; do not split it off).
- A single defect with its mechanism, evidence, and consequence is ONE claim, even if it has several clauses. Do not split subject, evidence, mechanism, or consequence into fragments.
- Split only when claims could separately be duplicate, contradicted, resolved, or acted on (different targets, different recommendations, or a factual claim plus a normative keep/remove claim).
- Keep exact identifiers verbatim in every claim; every returned claim must name its target identifier. Never invent identifiers, facts, or recommendations.
- Return at most 4 claims. If the observation is already atomic, return it unchanged as a single claim.

Observation: {text}

Reply with ONLY a JSON object, no other text:
{{"claims": ["atomic claim 1", "atomic claim 2"]}}"""

WORK_PROMPT = """You are the work-item dedup judge for a knowledge graph. Record A is a proposed work item; Record B is an existing open work item.
Classify:
- duplicate: they call for the same change to the same target; doing one makes the other moot.
- depends_on: distinct work, but A cannot start until B is done (B is a true prerequisite that unblocks A). Mutually exclusive alternatives (remove X vs genericize/reuse X; implement X vs delete X) are NOT depends_on; classify them related.
- related: same target area but distinct, independently doable work.
- unrelated: different work.

Proposed work A: {a}
Existing work B: {b}

Reply with ONLY a JSON object, no other text:
{{"verdict": "duplicate|depends_on|related|unrelated", "confidence": 0.0-1.0, "reason": "one short sentence"}}"""


def parse_verdict(raw: str, allowed: set[str]) -> dict | None:
    """Robustly extract the JSON verdict; None on parse failure."""
    if not raw:
        return None
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except Exception:
        # try trimming to first balanced object
        try:
            d = json.loads(m.group(0)[: m.group(0).rindex("}") + 1])
        except Exception:
            return None
    v = str(d.get("verdict", "")).strip().lower()
    if v not in allowed:
        return None
    try:
        conf = float(d.get("confidence", 0.5))
    except Exception:
        conf = 0.5
    blocks = d.get("blocks_work", True)
    if isinstance(blocks, str):
        blocks = blocks.strip().lower() not in ("false", "no", "0")
    return {"verdict": v, "confidence": max(0.0, min(1.0, conf)),
            "blocks_work": bool(blocks),
            "reason": str(d.get("reason", ""))[:300]}


def parse_claims(raw: str) -> list[str] | None:
    """Extract the splitter's claim list; None on parse failure."""
    if not raw:
        return None
    text = re.sub(r"```(?:json)?", "", raw)
    m = re.search(r"\{.*\}|\[.*\]", text, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except Exception:
        return None
    claims = d.get("claims") if isinstance(d, dict) else d
    if not isinstance(claims, list) or not claims:
        return None
    out = [str(c).strip() for c in claims if str(c).strip()]
    return out or None


_IDENT_RE = re.compile(
    r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?:\.[a-z][a-z0-9_]*)?"
    r"|[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")


class ModelUnavailable(RuntimeError):
    """The model endpoint cannot answer now (transport, server-start,
    or protocol failure). This is NOT a verdict and NOT a parse
    failure: callers must defer the operation, preserve its pending
    state, and retry on a later sweep. ``retryable`` marks transient
    transport failures worth one immediate retry; configuration and
    protocol failures are not retried inside the same sweep.
    ``output_failure`` marks a reachable model whose output could
    not be parsed — bounded-retry territory, unlike an outage."""

    def __init__(self, message, retryable=False, output_failure=False):
        super().__init__(message)
        self.retryable = retryable
        self.output_failure = output_failure


def _normalized_claim_text(text: str) -> str:
    """Exact-duplicate key: drop the sweep's [observed DATE] prefix,
    then case/punctuation/whitespace. Two claims with the same key
    assert the same words; no judge is needed to call them duplicates
    (entity partitioning has already run before pair judging)."""
    text = re.sub(r"^\[observed [^\]]+\]\s*", "", text or "")
    # Preserve signed/decimal numeric tokens: dropping punctuation
    # made "cosi is always -1" an exact duplicate of "cosi is always
    # 1" and bypassed the judge entirely (external trial).
    return " ".join(re.findall(
        r"-?\d+(?:\.\d+)?|[a-z][a-z0-9_]*", text.lower()))


def obviously_atomic(text: str) -> bool:
    """Deterministic splitter pre-filter (economics, 2026-12-29).

    The model splitter was paid for every new observation, including
    short single-clause claims it returned unchanged. Skip the call
    only when the text cannot plausibly bundle claims: one sentence,
    no semicolon/comma/colon clause joins, no coordinating
    conjunction, <= 24 words. Anything with clause structure still
    goes to the model — a missed bundle defeats dedup/contradiction
    detection, which is exactly what G4 fixed, so this filter is
    deliberately narrow and every skip is counted in the summary."""
    t = (text or "").strip()
    if not t or len(t.split()) > 24:
        return False
    if any(c in t for c in ";\n,:"):
        return False
    if len(re.findall(r"[.!?](?:\s|$)", t)) > 1:
        return False
    if re.search(r"\b(and|but|so|while|whereas|also|additionally|"
                 r"plus|because|although)\b", t.lower()):
        return False
    return True


def validate_claims(parent_text: str, claims: list[str]) -> list[str] | None:
    """Grounding guard for splitter output (G4): bounded count, word
    cap per claim, no invented identifiers, no wild expansion beyond
    the parent. Returns deduped claims, or None if untrustworthy —
    the observation then stays bundled rather than acquiring
    hallucinated sub-claims."""
    if not claims or len(claims) > 8:
        return None
    parent_idents = {m.group(0).lower()
                     for m in _IDENT_RE.finditer(parent_text.lower())}
    # CamelCase class/method names are identifiers too.
    parent_idents |= {m.group(0).lower() for m in re.finditer(
        r"\b[A-Z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*)?\b", parent_text)}
    if len(claims) > 4:
        return None
    out, seen = [], set()
    for c in claims:
        if len(c.split()) < 2 or len(c.split()) > MAX_FREE_FORM_WORDS:
            return None
        idents = {m.group(0).lower()
                  for m in _IDENT_RE.finditer(c.lower())}
        idents |= {m.group(0).lower() for m in re.finditer(
            r"\b[A-Z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*)?\b", c)}
        code_idents = {m.group(0).lower()
                       for m in _IDENT_RE.finditer(c.lower())}
        if not code_idents <= parent_idents:
            return None
        # Context guard (external trial 2026-12-29): fragments such
        # as "it is dead code again" lose their target and then
        # duplicate/contradict the wrong claims. If the parent names
        # identifiers, every child must carry at least one.
        if parent_idents and not idents and re.match(
                r"^(it|this|that|they|these|those)\b", c.lower()):
            return None
        if c.lower() not in seen:
            seen.add(c.lower())
            out.append(c)
    if sum(len(c.split()) for c in out) > 2 * len(parent_text.split()) + 20:
        return None
    return out


class LocalModelJudge:
    """Local model locally, via its loopback OpenAI-style API.

    Starts local-inference once for the whole sweep (ask-local would restart
    it per call), judges all pairs, then shuts it down if we started it —
    the server wires ~19 GB, so it must not be left running.
    """

    name = "local-model (local)"
    BASE = "http://127.0.0.1:8000/v1"

    def __init__(self, effort: str = "low"):
        self.effort = effort
        self.proc = None
        self.parse_failures = 0
        self.calls = 0
        self.usage = []

    def _up(self) -> bool:
        try:
            urllib.request.urlopen(self.BASE + "/models", timeout=2)
            return True
        except Exception:
            return False

    def start(self):
        if self._up():
            return
        local_dir = os.path.expanduser("~/local-model-test")
        exe = os.path.join(local_dir, ".venv/bin/local-inference")
        if not os.path.exists(exe):
            raise ModelUnavailable(
                f"local-inference not found at {exe}")
        log = open("/tmp/kg-local-serve.log", "ab")
        self.proc = subprocess.Popen(
            [exe, "serve"], cwd=local_dir, stdout=log, stderr=log,
            start_new_session=True)
        for _ in range(120):
            if self._up():
                return
            if self.proc.poll() is not None:
                raise ModelUnavailable(
                    "local-inference exited early; "
                    "see /tmp/kg-local-serve.log")
            time.sleep(1)
        raise ModelUnavailable(
            "local model server did not come up within 120s")

    def close(self):
        if self.proc is not None:
            import signal

            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=20)
            except Exception:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except Exception:
                    pass
            self.proc = None

    def _ask(self, prompt: str, max_tokens: int = 400) -> str:
        body = json.dumps({
            "model": "local-model",
            "messages": [{"role": "user", "content": prompt}],
            "reasoning_effort": self.effort,
            "max_tokens": max_tokens,
        }).encode()
        req = urllib.request.Request(
            self.BASE + "/chat/completions", data=body,
            headers={"Content-Type": "application/json"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                d = json.load(r)
            usage = d.get("usage") or {}
            self.usage.append({
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "max_tokens": max_tokens,
                "elapsed_s": round(time.time() - t0, 3)})
            return d["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            raise ModelUnavailable(
                f"model endpoint HTTP {e.code}",
                retryable=e.code == 429 or e.code >= 500) from e
        except (urllib.error.URLError, TimeoutError,
                ConnectionError) as e:
            raise ModelUnavailable(
                f"model endpoint unreachable: {e}",
                retryable=True) from e
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ModelUnavailable(
                f"model endpoint protocol error: {e!r}") from e

    def classify(self, a: str, b: str, kind: str = "observation") -> dict:
        if kind == "entity":
            prompt = ENTITY_PROMPT.format(a=a, b=b)
            allowed = {"duplicate", "same_as", "related", "unrelated"}  # same_as: legacy cached verdicts
        elif kind == "work_item":
            prompt = WORK_PROMPT.format(a=a, b=b)
            allowed = {"duplicate", "depends_on", "related", "unrelated"}
        elif kind == "entity_link":
            prompt = LINK_PROMPT.format(a=a, b=b)
            allowed = {"link", "no_link"}
        else:
            prompt = JUDGE_PROMPT.format(kind="observation", a=a, b=b)
            allowed = {"duplicate", "contradicts", "related", "unrelated"}
        t0 = time.time()
        self.calls += 1  # attempted calls count in economics
        raw = self._ask(prompt)
        latency = time.time() - t0
        parsed = parse_verdict(raw, allowed)
        if parsed is None:
            self.parse_failures += 1
            return {"verdict": "unrelated", "confidence": 0.0, "reason": "parse failure",
                    "raw": raw, "latency_s": latency, "parse_failure": True}
        parsed.update(raw=raw, latency_s=latency, parse_failure=False)
        return parsed

    def split_claims(self, text: str) -> dict:
        """G4 splitter role: decompose a bundled observation into
        atomic claims. Same server lifecycle as the judge; counted
        separately by callers that account inference by role."""
        t0 = time.time()
        self.splitter_calls = getattr(self, "splitter_calls", 0) + 1
        raw = self._ask(SPLIT_PROMPT.format(text=text), max_tokens=900)
        latency = time.time() - t0
        claims = parse_claims(raw)
        if claims is None:
            self.parse_failures += 1
            return {"claims": None, "raw": raw, "latency_s": latency,
                    "parse_failure": True}
        return {"claims": claims, "raw": raw, "latency_s": latency,
                "parse_failure": False}


class StubJudge:
    """Deterministic lexical stub with the real interface. Fallback only —
    used if Local model is unavailable; results with it prove plumbing, not
    judge quality."""

    name = "stub (lexical, fallback)"

    def __init__(self):
        self.parse_failures = 0
        self.calls = 0
        self.usage = []
        self.splitter_calls = 0

    def start(self):
        pass

    def close(self):
        pass

    def classify(self, a, b, kind="observation"):
        t0 = time.time()
        self.calls += 1
        ta = set(re.findall(r"[a-z0-9_]+", a.lower()))
        tb = set(re.findall(r"[a-z0-9_]+", b.lower()))
        jac = len(ta & tb) / max(1, len(ta | tb))
        # Opposite-recommendation markers only: "still reads" vs
        # "exports monthly" agree, and a flip on "still" edged them
        # as contradicts in the 2026-12-29 stub sim.
        neg = {"keep", "retain", "never", "not", "permanent"}
        flip = bool((ta ^ tb) & neg) and jac > 0.25
        if kind == "entity":
            verdict = "duplicate" if jac > 0.45 else ("related" if jac > 0.15 else "unrelated")
        elif kind == "work_item":
            verdict = "duplicate" if jac > 0.45 else ("related" if jac > 0.15 else "unrelated")
        elif kind == "entity_link":
            verdict = "link" if jac > 0.2 else "no_link"
        elif flip:
            verdict = "contradicts"
        elif jac > 0.45:
            verdict = "duplicate"
        elif jac > 0.15:
            verdict = "related"
        else:
            verdict = "unrelated"
        return {"verdict": verdict, "confidence": round(min(0.95, jac + 0.2), 2),
                "blocks_work": verdict == "contradicts",
                "reason": f"jaccard={jac:.2f}", "raw": "", "latency_s": time.time() - t0,
                "parse_failure": False}

    def split_claims(self, text):
        """Deterministic sentence/semicolon splitter. Plumbing-grade:
        it cannot split a single-sentence bundle ("X deprecated and
        Y still reads it, so wait") — that is what the model
        splitter is for; stub results prove the machinery, not
        decomposition quality."""
        t0 = time.time()
        self.splitter_calls += 1
        parts = [p.strip() for p in re.split(
            r"(?<=[.!?])\s+(?=[A-Z]|[a-z][a-z0-9]*_)|;\s*", text)
            if p.strip()]
        return {"claims": parts or [text], "raw": "",
                "latency_s": time.time() - t0, "parse_failure": False}


def get_judge(name: str):
    if name == "local":
        return LocalModelJudge()
    if name == "stub":
        return StubJudge()
    raise ValueError(f"unknown judge {name}")


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities(
  id TEXT PRIMARY KEY, kind TEXT, name TEXT, description TEXT,
  canonical_id TEXT, attrs TEXT, embedding BLOB, embedding_model TEXT,
  source TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS observations(
  id TEXT PRIMARY KEY, text TEXT, author TEXT, author_kind TEXT,
  provenance TEXT, embedding BLOB, embedding_model TEXT,
  canonical_id TEXT, status TEXT DEFAULT 'active', created_at TEXT,
  valid_from TEXT, valid_until TEXT,
  parent_id TEXT, split_state TEXT, split_attempts INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS work_items(
  id TEXT PRIMARY KEY, type TEXT, title TEXT, description TEXT DEFAULT '',
  status TEXT, claimer TEXT,
  preconditions TEXT, entity_id TEXT, created_by TEXT,
  resolution_obs_id TEXT, created_at TEXT, updated_at TEXT,
  embedding BLOB, embedding_model TEXT, canonical_id TEXT,
  generation INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS edges(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  src_kind TEXT, src_id TEXT, dst_kind TEXT, dst_id TEXT, type TEXT,
  asserted_by TEXT, confidence REAL, evidence TEXT, created_at TEXT,
  valid_from TEXT, valid_until TEXT,
  UNIQUE(src_kind, src_id, dst_kind, dst_id, type));
CREATE TABLE IF NOT EXISTS judge_cache(
  pair_hash TEXT PRIMARY KEY, kind TEXT, a_id TEXT, b_id TEXT,
  verdict TEXT, confidence REAL, judge TEXT, raw TEXT,
  latency_s REAL, created_at TEXT,
  attempts INTEGER DEFAULT 1, last_attempt TEXT);
CREATE TABLE IF NOT EXISTS sweep_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts TEXT,
  action TEXT, detail TEXT);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# Edge vocabulary: 6 CORE types code branches on + free-form DESCRIPTIVE
# types agents may invent (owned_by, part_of, introduced_in, ...).
# Descriptive edges are stored with provenance/validity, searchable and
# visible in the UI, but NO code path branches on a descriptive type
# string. A descriptive type that proves load-bearing is promoted to
# core deliberately (add it here + branch on it + test it).
# Core endpoint kinds are validated so descriptive writes cannot spoof
# a core type with wrong endpoint kinds.
CORE_EDGES = {
    "about": {("observation", "entity"), ("work_item", "entity")},
    "justifies": {("observation", "work_item")},
    "duplicates": {("observation", "observation"),
                   ("entity", "entity"), ("work_item", "work_item")},
    "contradicts": {("observation", "observation")},
    "depends_on": {("work_item", "work_item")},
    # State-change edge: observation changed a work item's state.
    # Evidence carries {"effect": "abandoned"|"unblocked", "reason": ...}
    # so why-abandoned vs what-unblocked stays queryable.
    "affects": {("observation", "work_item")},
}


def normalize_edge_type(type_):
    """Lowercase, separators -> underscore. 'Contradicts' / 'depends-on'
    normalize onto the core names (and are then endpoint-validated);
    anything else is a descriptive type, kept as asserted."""
    t = re.sub(r"[\s\-]+", "_", (type_ or "").strip().lower())
    t = re.sub(r"[^a-z0-9_]", "", t).strip("_")
    if not t:
        raise ValueError("edge type must be non-empty")
    return t


class KG:
    def __init__(self, db_path: str, embedder: Embedder, now=None):
        """now: optional simulated clock (ISO string or callable -> ISO
        string). Longitudinal simulations inject it so work/edge/entity
        timestamps live in simulated time, not wall-clock time
        (2026-12-28 90-day sim audit). Default: wall clock."""
        self.db = sqlite3.connect(db_path, timeout=30.0)
        self.db.row_factory = sqlite3.Row
        # Multi-writer agents share one SQLite graph in the external
        # trial. WAL + busy timeout make concurrent observation
        # writes wait instead of failing with "database is locked";
        # atomic UPDATEs still decide claims.
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self._migrate()
        self.embedder = embedder
        self._clock = now
        self.fts5 = self._init_fts()
        # Embedding-model mixing guard (G10): silently mixing vectors
        # from two models corrupts every similarity downstream.
        models = {r[0] for r in self.db.execute(
            "SELECT DISTINCT embedding_model FROM observations "
            "WHERE embedding_model IS NOT NULL")}
        models |= {r[0] for r in self.db.execute(
            "SELECT DISTINCT embedding_model FROM entities "
            "WHERE embedding_model IS NOT NULL")}
        foreign = models - {embedder.name}
        if foreign:
            raise ValueError(
                f"DB contains embeddings from {sorted(foreign)}, "
                f"configured embedder is {embedder.name!r}; refusing "
                "to mix embedding models in one graph")

    def set_clock(self, ts):
        """Pin the simulated clock (ISO string) or clear with None."""
        self._clock = ts

    def now(self) -> str:
        c = self._clock
        if c is None:
            return now_iso()
        return c() if callable(c) else c

    def _migrate(self):
        """Additive migrations so older PoC DBs keep working. Temporal
        validity: edges/observations carry valid_from/valid_until;
        contradictions invalidate (valid_until set) rather than delete."""
        cols = {}
        for t in ("edges", "observations", "work_items"):
            cols[t] = {r[1] for r in self.db.execute(f"PRAGMA table_info({t})")}
        adds = [("edges", "valid_from"), ("edges", "valid_until"),
                ("observations", "valid_from"), ("observations", "valid_until"),
                # G4 claim splitting (2026-12-29): parent_id links an
                # atomic child to the bundled observation it came
                # from; split_state NULL=unchecked, 'atomic',
                # 'split'; split_attempts bounds splitter retries.
                ("observations", "parent_id"),
                ("observations", "split_state"),
                ("observations", "split_attempts"),
                ("work_items", "embedding"), ("work_items", "embedding_model"),
                ("work_items", "canonical_id"),
                ("work_items", "claimed_at"),
                ("work_items", "claim_expires_at"),
                # External trial: work identity is per entity
                # generation; a reintroduced entity must not merge
                # into blocked work from its previous epoch.
                ("work_items", "generation")]
        for t, c in adds:
            if c not in cols[t]:
                typ = ("BLOB" if c == "embedding"
                       else "INTEGER DEFAULT 1" if c == "generation"
                       else "INTEGER DEFAULT 0" if c == "split_attempts"
                       else "TEXT")
                self.db.execute(f"ALTER TABLE {t} ADD COLUMN {c} {typ}")
        self.db.execute("UPDATE observations SET valid_from=created_at "
                        "WHERE valid_from IS NULL")
        self.db.execute("UPDATE edges SET valid_from=created_at "
                        "WHERE valid_from IS NULL")
        self._migrate_edge_types()
        self.db.commit()

    def _migrate_edge_types(self):
        """2026-12-25 edge-vocabulary reduction (9 types -> 6 core +
        free-form descriptive). Legacy DBs convert in place:
        same_as -> duplicates (entity alias), resolved_by/unblocks ->
        affects with evidence effect abandoned/unblocked, supersedes
        folds into the closed contradicts edge's evidence as the
        resolution record (created closed if none exists)."""
        def evidence_of(row):
            try:
                return json.loads(row["evidence"] or "{}")
            except (ValueError, TypeError):
                return {}
        # same_as -> duplicates (drop if a duplicates edge already exists)
        self.db.execute("UPDATE OR IGNORE edges SET type='duplicates' "
                        "WHERE type='same_as'")
        self.db.execute("DELETE FROM edges WHERE type='same_as'")
        # resolved_by / unblocks -> affects + effect in evidence
        for legacy, effect in (("resolved_by", "abandoned"),
                               ("unblocks", "unblocked")):
            for r in self.db.execute(
                    "SELECT id,evidence FROM edges WHERE type=?",
                    (legacy,)).fetchall():
                ev = evidence_of(r)
                ev.setdefault("effect", effect)
                ev.setdefault("legacy_type", legacy)
                self.db.execute(
                    "UPDATE OR IGNORE edges SET type='affects',evidence=? "
                    "WHERE id=?", (json.dumps(ev), r["id"]))
            self.db.execute("DELETE FROM edges WHERE type=?", (legacy,))
        # supersedes -> resolution record on the contradicts edge
        for r in self.db.execute(
                "SELECT * FROM edges WHERE type='supersedes'").fetchall():
            resolution = {"winner": r["src_id"], "loser": r["dst_id"],
                          "resolved_by": r["asserted_by"],
                          "resolved_at": r["valid_from"] or r["created_at"]}
            contra = self.db.execute(
                "SELECT id,evidence FROM edges WHERE type='contradicts' "
                "AND ((src_id=? AND dst_id=?) OR (src_id=? AND dst_id=?))",
                (r["src_id"], r["dst_id"], r["dst_id"], r["src_id"])).fetchone()
            if contra:
                ev = evidence_of(contra)
                ev.setdefault("resolution", resolution)
                self.db.execute("UPDATE edges SET evidence=? WHERE id=?",
                                (json.dumps(ev), contra["id"]))
            else:
                self.db.execute(
                    "INSERT OR IGNORE INTO edges(src_kind,src_id,dst_kind,"
                    "dst_id,type,asserted_by,confidence,evidence,created_at,"
                    "valid_from,valid_until) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (r["src_kind"], r["src_id"], r["dst_kind"], r["dst_id"],
                     "contradicts", r["asserted_by"], r["confidence"],
                     json.dumps({"resolution": resolution}),
                     r["created_at"], r["created_at"],
                     resolution["resolved_at"]))
        self.db.execute("DELETE FROM edges WHERE type='supersedes'")

    def _init_fts(self) -> bool:
        """Derived BM25 index (SQLite FTS5). Rebuildable from stored text;
        never source of truth. tokenchars '_' keeps identifiers like
        legacy_status_code as single tokens (exact-identifier search)."""
        try:
            self.db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5("
                "kind, ref_id, text, tokenize=\"unicode61 tokenchars '_'\")")
            self.db.commit()
            return True
        except sqlite3.OperationalError:
            return False

    # -- helpers -----------------------------------------------------------
    def _embed(self, text: str) -> bytes:
        return vec_to_blob(self.embedder.encode([text])[0])

    def add_edge(self, src_kind, src_id, dst_kind, dst_id, type_,
                 asserted_by, confidence=1.0, evidence=None,
                 valid_from=None) -> bool:
        type_ = normalize_edge_type(type_)
        if type_ in CORE_EDGES and \
                (src_kind, dst_kind) not in CORE_EDGES[type_]:
            raise ValueError(
                f"core edge '{type_}' requires endpoints "
                f"{sorted(CORE_EDGES[type_])}, got {(src_kind, dst_kind)}; "
                "use a descriptive type name for other relationships")
        # Reopen a closed edge of the same type/endpoints as a new
        # validity interval (longitudinal: relationships recur across
        # epochs; UNIQUE would otherwise silently swallow reassertion).
        closed = self.db.execute(
            "SELECT id FROM edges WHERE src_kind=? AND src_id=? "
            "AND dst_kind=? AND dst_id=? AND type=? "
            "AND valid_until IS NOT NULL",
            (src_kind, src_id, dst_kind, dst_id, type_)).fetchone()
        if closed:
            self.db.execute(
                "UPDATE edges SET valid_until=NULL, valid_from=?, "
                "asserted_by=?, confidence=?, evidence=? WHERE id=?",
                (valid_from or self.now(), asserted_by, confidence,
                 json.dumps(evidence or {}), closed["id"]))
            self.db.commit()
            return True
        cur = self.db.execute(
            "INSERT OR IGNORE INTO edges(src_kind,src_id,dst_kind,dst_id,type,"
            "asserted_by,confidence,evidence,created_at,valid_from) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (src_kind, src_id, dst_kind, dst_id, type_, asserted_by, confidence,
             json.dumps(evidence or {}), self.now(), valid_from or self.now()))
        self.db.commit()
        return cur.rowcount > 0

    def assert_edge(self, src_kind, src_id, dst_kind, dst_id, type_,
                    asserted_by, confidence=1.0, evidence=None) -> bool:
        """Public write path for agent-asserted edges, core or
        descriptive (e.g. owned_by, part_of). Descriptive types are
        accepted as asserted; core types are endpoint-validated."""
        return self.add_edge(src_kind, src_id, dst_kind, dst_id, type_,
                             asserted_by, confidence, evidence)

    def list_edges(self, type_=None, src_id=None, dst_id=None) -> list:
        sql, args = "SELECT * FROM edges WHERE 1=1", []
        if type_ is not None:
            sql += " AND type=?"; args.append(normalize_edge_type(type_))
        if src_id is not None:
            sql += " AND src_id=?"; args.append(src_id)
        if dst_id is not None:
            sql += " AND dst_id=?"; args.append(dst_id)
        return [dict(r) for r in self.db.execute(sql + " ORDER BY id", args)]

    # -- entities ----------------------------------------------------------
    def add_entity(self, id, kind, name, description="", attrs=None,
                   source="agent", upsert=False) -> str:
        check_word_cap(f"{name} {description}", f"entity {id} name+description")
        text = f"{kind}: {name}. {description}".strip()
        emb = self._embed(text)
        row = self.db.execute("SELECT id,attrs FROM entities WHERE id=?",
                              (id,)).fetchone()
        if row and not upsert:
            return id
        if row:
            # Upsert must not erase lifecycle/triage state the caller
            # doesn't know about (sync overwriting generation/removed
            # would resurrect tombstoned entities).
            merged = {}
            try:
                merged = json.loads(row["attrs"] or "{}")
            except (ValueError, TypeError):
                pass
            merged.update(attrs or {})
            self.db.execute(
                "UPDATE entities SET kind=?,name=?,description=?,attrs=?,"
                "embedding=?,embedding_model=?,source=?,updated_at=? WHERE id=?",
                (kind, name, description, json.dumps(merged), emb,
                 self.embedder.name, source, self.now(), id))
        else:
            # Atomic under concurrent writers: two agents creating the
            # same entity must not race check-then-insert.
            self.db.execute(
                "INSERT OR IGNORE INTO entities(id,kind,name,description,canonical_id,attrs,"
                "embedding,embedding_model,source,created_at,updated_at) "
                "VALUES(?,?,?,?,NULL,?,?,?,?,?,?)",
                (id, kind, name, description, json.dumps(attrs or {}), emb,
                 self.embedder.name, source, self.now(), self.now()))
        self.db.commit()
        return id

    # -- entity lifecycle (epochs) ----------------------------------------
    # Longitudinal identity: an entity can be removed (tombstoned) and
    # later reintroduced as a new generation. Work identity and claim
    # validity are per-generation; without this, stale evidence
    # resurrects done work and genuine recurrence is suppressed as a
    # duplicate (90-day sim, 2026-12-28).
    def entity_attrs(self, entity_id) -> dict:
        r = self.db.execute("SELECT attrs FROM entities WHERE id=?",
                            (entity_id,)).fetchone()
        if not r:
            return {}
        try:
            return json.loads(r["attrs"] or "{}")
        except (ValueError, TypeError):
            return {}

    def _set_entity_attrs(self, entity_id, **kw):
        attrs = self.entity_attrs(entity_id)
        attrs.update(kw)
        self.db.execute("UPDATE entities SET attrs=?,updated_at=? "
                        "WHERE id=?",
                        (json.dumps(attrs), self.now(), entity_id))
        self.db.commit()
        return attrs

    def entity_state(self, entity_id) -> dict:
        # Lifecycle lives on the canonical entity; asking about an
        # alias must not report a removed entity as present.
        entity_id = self.canonical_entity_id(entity_id)
        attrs = self.entity_attrs(entity_id)
        return {"state": attrs.get("lifecycle_state", "present"),
                "generation": int(attrs.get("generation", 1)),
                "removed_at": attrs.get("removed_at"),
                "reintroduced_at": attrs.get("reintroduced_at")}

    def mark_entity_removed(self, entity_id, at=None,
                            resolution_obs_id=None) -> dict:
        """Tombstone an entity: current claims about it close their
        validity (historical, not deleted); the resolution observation
        itself stays active as the record of removal."""
        at = at or self.now()
        entity_id = self.canonical_entity_id(entity_id)
        st = self.entity_state(entity_id)
        closed = []
        for o in self.db.execute(
                "SELECT o.id FROM observations o JOIN edges e "
                "ON e.src_kind='observation' AND e.src_id=o.id "
                "AND e.type='about' AND e.dst_id=? "
                "WHERE o.status='active'", (entity_id,)).fetchall():
            if o["id"] == resolution_obs_id:
                continue
            self.db.execute(
                "UPDATE observations SET status='superseded', "
                "valid_until=? WHERE id=?", (at, o["id"]))
            closed.append(o["id"])
        self._set_entity_attrs(entity_id, lifecycle_state="removed",
                               removed_at=at, worth_mining=False)
        self.db.commit()
        return {"entity": entity_id, "generation": st["generation"],
                "removed_at": at, "claims_closed": closed}

    def mark_entity_reintroduced(self, entity_id, at=None,
                                 evidence_obs_id=None) -> dict:
        at = at or self.now()
        entity_id = self.canonical_entity_id(entity_id)
        st = self.entity_state(entity_id)
        gen = st["generation"] + 1 if st["state"] == "removed" \
            else st["generation"]
        self._set_entity_attrs(entity_id, lifecycle_state="present",
                               generation=gen, reintroduced_at=at,
                               removed_at=None)
        return {"entity": entity_id, "generation": gen,
                "reintroduced_at": at, "evidence": evidence_obs_id}

    # -- observations ------------------------------------------------------
    def observe(self, id, text, author, author_kind="agent", provenance=None,
                about=(), created_at=None, hint_threshold=0.85) -> dict:
        """Cheap write path: embed + store, no judge. Returns a possible-
        duplicate hint if the nearest neighbor is very similar; the write
        is accepted regardless."""
        check_word_cap(text, f"observation {id}")
        existing = self.db.execute(
            "SELECT text,author,status FROM observations WHERE id=?",
            (id,)).fetchone()
        if existing:
            # Observation IDs are immutable claim identities. Exact
            # replay is idempotent; reuse with different text/author
            # is a writer bug and must not silently reset canonical/
            # status state while old edges remain (external trial).
            if existing["text"] == text and existing["author"] == author:
                return {"id": id, "hint": None, "idempotent_replay": True}
            raise ValueError(
                f"observation id {id} already exists with different "
                "text/author; observations are immutable, use a new id")
        emb_vec = self.embedder.encode([text])[0]
        hint = None
        rows = self.db.execute(
            "SELECT id, embedding FROM observations WHERE embedding IS NOT NULL").fetchall()
        if rows:
            import numpy as np

            mat = np.stack([blob_to_vec(r["embedding"]) for r in rows])
            sims = mat @ emb_vec
            i = int(sims.argmax())
            if float(sims[i]) >= hint_threshold:
                hint = {"possible_duplicate_of": rows[i]["id"],
                        "similarity": round(float(sims[i]), 3)}
        self.db.execute(
            "INSERT INTO observations(id,text,author,author_kind,"
            "provenance,embedding,embedding_model,canonical_id,status,created_at,"
            "valid_from) VALUES(?,?,?,?,?,?,?,NULL,'active',?,?)",
            (id, text, author, author_kind, json.dumps(provenance or {}),
             vec_to_blob(emb_vec), self.embedder.name, created_at or self.now(),
             created_at or self.now()))
        self.db.commit()
        for ent in about:
            self.add_edge("observation", id, "entity", ent, "about", author,
                          valid_from=created_at or self.now())
        return {"id": id, "hint": hint}

    # -- work items --------------------------------------------------------
    def propose_work(self, id, type_, title, entity_id=None, created_by="sweep",
                     preconditions=None, status="proposed", justified_by=(),
                     description="") -> str:
        check_word_cap(f"{title} {description}", f"work item {id} title+description")
        existing = self.db.execute("SELECT id FROM work_items WHERE id=?", (id,)).fetchone()
        if existing:
            return id
        generation = (self.entity_state(entity_id)["generation"]
                      if entity_id else 1)
        self.db.execute(
            "INSERT INTO work_items(id,type,title,description,status,claimer,"
            "preconditions,entity_id,created_by,resolution_obs_id,created_at,"
            "updated_at,embedding,embedding_model,generation) "
            "VALUES(?,?,?,?,?,NULL,?,?,?,?,?,?,?,?,?)",
            (id, type_, title, description, status,
             json.dumps(preconditions or []),
             entity_id, created_by, None, self.now(), self.now(),
             self._embed(f"{title}. {description}".strip()), self.embedder.name,
             generation))
        self.db.commit()
        if entity_id:
            self.add_edge("work_item", id, "entity", entity_id, "about", created_by)
        for obs in justified_by:
            self.add_edge("observation", obs, "work_item", id, "justifies", created_by)
        return id

    def claim_work(self, id, claimer, at=None, lease_days=14) -> dict:
        """Atomic claim: only from ready, one claimer, with a lease.
        Double-claim and claiming blocked/proposed/done work raise
        (G5; 90-day sim day 18). Sweep expires stale leases."""
        at = at or self.now()
        expires = (datetime.fromisoformat(at.replace("Z", "+00:00"))
                   + timedelta(days=lease_days)).isoformat(
                       timespec="seconds")
        cur = self.db.execute(
            "UPDATE work_items SET status='claimed', claimer=?, "
            "claimed_at=?, claim_expires_at=?, updated_at=? "
            "WHERE id=? AND status='ready'",
            (claimer, at, expires, at, id))
        self.db.commit()
        if cur.rowcount == 0:
            r = self.db.execute(
                "SELECT status,claimer FROM work_items WHERE id=?",
                (id,)).fetchone()
            raise ValueError(
                f"cannot claim {id}: status="
                f"{r['status'] if r else 'missing'} "
                f"claimer={r['claimer'] if r else None}")
        return {"work_item": id, "claimer": claimer, "claimed_at": at,
                "claim_expires_at": expires}

    def set_work_status(self, id, status, claimer=None, resolution_obs_id=None):
        if status == "claimed":
            # Route through the guarded claim path; legacy callers get
            # the same protection as claim_work callers.
            return self.claim_work(id, claimer or "agent")
        prev = self.db.execute(
            "SELECT type,entity_id,status FROM work_items WHERE id=?",
            (id,)).fetchone()
        self.db.execute(
            "UPDATE work_items SET status=?, claimer=COALESCE(?,claimer), "
            "resolution_obs_id=COALESCE(?,resolution_obs_id), updated_at=? WHERE id=?",
            (status, claimer, resolution_obs_id, self.now(), id))
        self.db.commit()
        if status == "abandoned":
            self._resurface_duplicates(id)
        if (status == "done" and prev and prev["entity_id"]
                and (prev["type"] or "").endswith("removal")):
            # Completion tombstone: the target no longer exists, so
            # its current claims close and stale rediscovery has a
            # state to be checked against.
            self.mark_entity_removed(
                self.canonical_entity_id(prev["entity_id"]),
                at=self.now(), resolution_obs_id=resolution_obs_id)

    def _resurface_duplicates(self, canonical_id):
        """If a canonical work item is abandoned, duplicates merged into
        it resurface as proposed for revalidation instead of being
        silently lost with it. The duplicates edge closes (valid_until);
        nothing was deleted, so unmerging is exact."""
        for r in self.db.execute(
                "SELECT id FROM work_items WHERE canonical_id=? "
                "AND status='duplicate'", (canonical_id,)).fetchall():
            self.db.execute(
                "UPDATE work_items SET status='proposed', canonical_id=NULL, "
                "updated_at=? WHERE id=?", (self.now(), r["id"]))
            self.db.execute(
                "UPDATE edges SET valid_until=? WHERE type='duplicates' "
                "AND src_kind='work_item' AND src_id=? AND dst_id=? "
                "AND valid_until IS NULL", (self.now(), r["id"], canonical_id))
        self.db.commit()

    # -- work-item dedup ---------------------------------------------------
    # Uniform dedup principle: every text-bearing object (entities,
    # observations, work items) gets the same treatment — shortlist,
    # judge, merge-by-pointer, nothing deleted. Work items differ only
    # in identity: structured-lane work carries a HARD identity key
    # (type + canonical target entity); mined work arrives SOFT
    # (own-words title, maybe vague type, maybe alias/missing entity
    # link). Exact check first (deterministic, no judge), fuzzy
    # search+judge second.
    OPEN_WORK_STATUSES = ("proposed", "ready", "blocked", "claimed")

    def canonical_entity_id(self, entity_id):
        """Resolve an entity id through duplicates aliases to canonical."""
        seen = set()
        cur = entity_id
        while cur and cur not in seen:
            seen.add(cur)
            row = self.db.execute(
                "SELECT canonical_id FROM entities WHERE id=?", (cur,)).fetchone()
            if not row or not row["canonical_id"]:
                return cur
            cur = row["canonical_id"]
        return cur

    @staticmethod
    def normalize_work_type(type_, entity_kind=None, title=""):
        t = re.sub(r"[\s_]+", "-", (type_ or "cleanup").strip().lower())
        aliases = {"remove-flag": "flag-removal", "flag-remove": "flag-removal",
                   "remove-field": "field-removal", "field-remove": "field-removal",
                   "deletion": "cleanup", "delete": "cleanup"}
        t = aliases.get(t, t)
        # A miner that calls flag/field removal "cleanup" still means
        # removal; normalize from target kind + title verb so the exact
        # identity key can fire deterministically.
        if t not in ("flag-removal", "field-removal") and re.search(
                r"\b(remove|delete|drop)\b", title.lower()):
            if entity_kind == "knob":
                t = "flag-removal"
            elif entity_kind == "field":
                t = "field-removal"
            elif entity_kind in ("class", "method", "module",
                                 "dependency", "function"):
                # External trial: miner called class removal
                # "cleanup", so tombstone/generation logic keyed on
                # *removal never fired for real code entities.
                t = "entity-removal"
        return t

    def _entity_kind(self, entity_id):
        if not entity_id:
            return None
        r = self.db.execute("SELECT kind FROM entities WHERE id=?",
                            (entity_id,)).fetchone()
        return r["kind"] if r else None

    def work_identity_key(self, type_, entity_id, title="",
                          generation=None):
        """(normalized type, canonical entity, generation) or None if
        no entity link (soft identity too soft for an exact check).
        Generation is part of identity: work from a removed epoch
        must not absorb work for a reintroduced entity."""
        if not entity_id:
            return None
        canon = self.canonical_entity_id(entity_id)
        if generation is None:
            generation = self.entity_state(canon)["generation"]
        return (self.normalize_work_type(type_, self._entity_kind(canon), title),
                canon, int(generation or 1))

    def find_exact_work_duplicate(self, type_, entity_id, title="",
                                  exclude_id=None):
        key = self.work_identity_key(type_, entity_id, title)
        if key is None:
            return None
        ph = ",".join("?" * len(self.OPEN_WORK_STATUSES))
        for w in self.db.execute(
                f"SELECT * FROM work_items WHERE status IN ({ph})",
                self.OPEN_WORK_STATUSES):
            if w["id"] == exclude_id:
                continue
            if self.work_identity_key(
                    w["type"], w["entity_id"], w["title"],
                    generation=w["generation"] if "generation" in w.keys()
                    else 1) == key:
                return dict(w)
        return None

    def _attach_justifications(self, work_id, obs_ids, asserted_by):
        for obs in obs_ids or ():
            self.add_edge("observation", obs, "work_item", work_id,
                          "justifies", asserted_by)

    def merge_work_items(self, canonical_id, loser_id, asserted_by,
                         reason="", confidence=1.0) -> dict:
        """Merge loser into canonical: duplicates edge loser->canonical,
        justification observations reattach, loser's preconditions carry
        over (a blocked duplicate must not unblock the canonical),
        loser leaves default views (status='duplicate'). Reversible:
        abandoning the canonical resurfaces the loser (see
        _resurface_duplicates)."""
        if canonical_id == loser_id:
            return {"canonical": canonical_id, "duplicate": loser_id,
                    "merged": False}
        loser = self.db.execute("SELECT * FROM work_items WHERE id=?",
                                (loser_id,)).fetchone()
        canon = self.db.execute("SELECT * FROM work_items WHERE id=?",
                                (canonical_id,)).fetchone()
        if not loser or not canon or loser["status"] == "duplicate":
            return {"canonical": canonical_id, "duplicate": loser_id,
                    "merged": False}
        justifying = [r[0] for r in self.db.execute(
            "SELECT src_id FROM edges WHERE type='justifies' "
            "AND dst_kind='work_item' AND dst_id=?", (loser_id,))]
        self._attach_justifications(canonical_id, justifying, asserted_by)
        cpre = json.loads(canon["preconditions"] or "[]")
        seen = {json.dumps(p, sort_keys=True) for p in cpre}
        for p in json.loads(loser["preconditions"] or "[]"):
            if json.dumps(p, sort_keys=True) not in seen:
                cpre.append(p)
        status = canon["status"]
        if cpre and status in ("proposed", "ready"):
            status = "blocked"
        self.db.execute(
            "UPDATE work_items SET preconditions=?, status=?, updated_at=? "
            "WHERE id=?", (json.dumps(cpre), status, self.now(), canonical_id))
        self.db.execute(
            "UPDATE work_items SET status='duplicate', canonical_id=?, "
            "updated_at=? WHERE id=?", (canonical_id, self.now(), loser_id))
        self.db.commit()
        self.add_edge("work_item", loser_id, "work_item", canonical_id,
                      "duplicates", asserted_by, confidence,
                      {"reason": reason, "prior_status": loser["status"]})
        return {"canonical": canonical_id, "duplicate": loser_id,
                "merged": True, "justifications_moved": justifying}

    @staticmethod
    def work_canonical_rank(w):
        """Canonical selection: structured lane beats mined/rule,
        claimed beats blocked/ready beats proposed, older beats newer."""
        created_by = w["created_by"] or ""
        lane = 0 if created_by.startswith("structured-sync") else 1
        status_rank = {"claimed": 0, "blocked": 1, "ready": 1,
                       "proposed": 2}.get(w["status"], 3)
        return (lane, status_rank, w["created_at"] or "", w["id"])

    def propose_work_deduped(self, id, type_, title, entity_id=None,
                             created_by="miner", preconditions=None,
                             status="proposed", justified_by=(),
                             description="", judge=None) -> dict:
        """Miner entry point: exact check, then fuzzy search+judge,
        then create. Returns an action record; on merge the proposal
        is NOT created and its evidence attaches to the canonical."""
        entity_id = self.canonical_entity_id(entity_id) if entity_id else None
        type_ = self.normalize_work_type(
            type_, self._entity_kind(entity_id), title)
        # Tombstone suppression: removal work for a removed entity is
        # stale rediscovery unless justified by post-removal evidence
        # of reintroduction (which flips lifecycle state first, in the
        # sweep). Done work is a tombstone, not an absence of work.
        if entity_id and type_.endswith("removal"):
            st = self.entity_state(entity_id)
            if st["state"] == "removed":
                return {"action": "suppressed_tombstone",
                        "work_item": None, "proposed_id": id,
                        "title": title,
                        "skipped": f"{entity_id} removed at "
                                   f"{st['removed_at']} "
                                   f"(generation {st['generation']})"}
        exact = self.find_exact_work_duplicate(type_, entity_id, title,
                                               exclude_id=id)
        if exact:
            self._attach_justifications(exact["id"], justified_by, created_by)
            # Carry blocking preconditions onto the canonical so a
            # blocked proposal cannot leave canonical work claimable.
            if preconditions:
                cpre = json.loads(exact["preconditions"] or "[]")
                seen = {json.dumps(p, sort_keys=True) for p in cpre}
                cpre += [p for p in preconditions
                         if json.dumps(p, sort_keys=True) not in seen]
                st = exact["status"]
                if st in ("proposed", "ready"):
                    st = "blocked"
                self.db.execute(
                    "UPDATE work_items SET preconditions=?, status=?, "
                    "updated_at=? WHERE id=?",
                    (json.dumps(cpre), st, self.now(), exact["id"]))
                self.db.commit()
            return {"action": "merged_exact", "work_item": exact["id"],
                    "proposed_id": id, "title": title,
                    "identity_key": [type_, entity_id],
                    "skipped": f"exact duplicate of {exact['id']}"}
        related = []
        if judge is not None:
            draft = f"{type_}: {title}. {description}".strip()
            for hit in self.search(draft, k=5, kinds=("work_item",)):
                w = self.db.execute("SELECT * FROM work_items WHERE id=?",
                                    (hit["id"],)).fetchone()
                if (not w or w["id"] == id
                        or w["status"] not in self.OPEN_WORK_STATUSES):
                    continue
                # Different canonical target entities are never the same
                # work, however similar the titles (templated titles
                # like "Remove knob X (JK-n)" collide). Entity links
                # partition dedup; the judge does not override them.
                if (entity_id and w["entity_id"] and
                        self.canonical_entity_id(w["entity_id"]) != entity_id):
                    continue
                if entity_id and int(w["generation"] or 1) != \
                        self.entity_state(entity_id)["generation"]:
                    continue
                try:
                    v = judge.classify(
                        draft,
                        f"{w['type']}: {w['title']}. {w['description']}",
                        kind="work_item")
                except ModelUnavailable as e:
                    # Fuzzy dedup cannot run: defer creation rather
                    # than risk a duplicate the exact lane missed.
                    # The miner leaves its dirty hash unset, so the
                    # proposal is retried next cycle (G6).
                    return {"action": "deferred_model_unavailable",
                            "work_item": None, "proposed_id": id,
                            "title": title,
                            "skipped": f"model unavailable: {e}"}
                if v["verdict"] == "duplicate":
                    self._attach_justifications(w["id"], justified_by,
                                                created_by)
                    return {"action": "merged_fuzzy", "work_item": w["id"],
                            "proposed_id": id, "title": title,
                            "confidence": v["confidence"],
                            "reason": v.get("reason", ""),
                            "skipped": f"fuzzy duplicate of {w['id']}"}
                if v["verdict"] in ("depends_on", "related"):
                    related.append((dict(w), v))
                    if v["verdict"] == "depends_on":
                        break
        self.propose_work(id, type_, title, entity_id=entity_id,
                          created_by=created_by, preconditions=preconditions,
                          status=status, justified_by=justified_by,
                          description=description)
        deps = []
        for w, v in related:
            if v["verdict"] == "depends_on":
                # Proposal cannot start until existing work is done.
                pre = json.loads(self.db.execute(
                    "SELECT preconditions FROM work_items WHERE id=?",
                    (id,)).fetchone()[0] or "[]")
                if not any(p.get("kind") == "depends_on"
                           and p.get("work_item") == w["id"] for p in pre):
                    pre.append({"kind": "depends_on", "work_item": w["id"],
                                "rule": v.get("reason", "judge: blocking")})
                    self.db.execute(
                        "UPDATE work_items SET preconditions=?, "
                        "status='blocked', updated_at=? WHERE id=?",
                        (json.dumps(pre), self.now(), id))
                    self.db.commit()
                self.add_edge("work_item", id, "work_item", w["id"],
                              "depends_on", created_by, v["confidence"],
                              {"reason": v.get("reason", "")})
                deps.append(w["id"])
            else:
                self.add_edge("work_item", id, "work_item", w["id"],
                              "related", created_by, v["confidence"],
                              {"reason": v.get("reason", "")})
        return {"action": "created", "work_item": id, "title": title,
                "status": "blocked" if deps else status,
                "depends_on": deps,
                "related": [w["id"] for w, v in related
                            if v["verdict"] == "related"]}

    # -- queries -----------------------------------------------------------
    def observations_about(self, entity_id: str, as_of: str | None = None) -> list[dict]:
        """Observations about an entity. With as_of (ISO date/datetime),
        returns what was believed then: asserted on/before as_of and not
        yet invalidated (valid_until is null or after as_of)."""
        # Alias union (G3): canonical view includes observations
        # attached to duplicate aliases of this entity.
        canon = self.canonical_entity_id(entity_id)
        ids = [canon] + [r[0] for r in self.db.execute(
            "SELECT id FROM entities WHERE canonical_id=?", (canon,))]
        ph = ",".join("?" * len(ids))
        rows = self.db.execute(
            "SELECT o.id,o.text,o.author,o.status,o.created_at,o.valid_from,"
            "o.valid_until,o.canonical_id,o.parent_id,o.split_state "
            "FROM observations o "
            "JOIN edges e ON e.src_kind='observation' AND e.src_id=o.id "
            "AND e.type='about' AND e.dst_kind='entity' "
            f"AND e.dst_id IN ({ph}) "
            "ORDER BY o.created_at", ids).fetchall()
        out, seen = [], set()
        for r in rows:
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            d = dict(r)
            if as_of:
                vf = (d["valid_from"] or d["created_at"] or "")[:len(as_of)]
                vu = (d["valid_until"] or "")[:len(as_of)]
                if vf > as_of or (vu and vu <= as_of):
                    continue
                d["live_as_of"] = True
            out.append(d)
        return out

    def query_entity(self, entity_id: str, as_of: str | None = None) -> dict:
        ent = self.db.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        if not ent:
            return {"error": f"no entity {entity_id}"}
        canon = self.canonical_entity_id(entity_id)
        ids = [canon] + [r[0] for r in self.db.execute(
            "SELECT id FROM entities WHERE canonical_id=?", (canon,))]
        ph = ",".join("?" * len(ids))
        work = self.db.execute(
            "SELECT id,type,title,status,claimer,canonical_id FROM work_items "
            f"WHERE entity_id IN ({ph}) AND status!='duplicate'", ids).fetchall()
        contradictions = [dict(r) for r in self.db.execute(
            "SELECT src_id,dst_id,valid_from,valid_until FROM edges "
            "WHERE type='contradicts' AND (src_id IN (SELECT src_id FROM edges "
            "WHERE type='about' AND dst_id=?) OR dst_id IN (SELECT src_id FROM "
            "edges WHERE type='about' AND dst_id=?))", (entity_id, entity_id))]
        return {"entity": {k: ent[k] for k in ("id", "kind", "name", "description",
                                               "canonical_id", "source")},
                "as_of": as_of,
                "observations": self.observations_about(entity_id, as_of=as_of),
                "contradictions": contradictions,
                "work_items": [dict(r) for r in work]}

    def observation_family(self, oid: str) -> list[str]:
        """[oid] + atomic children split from it (G4). A bundled
        observation and its children are one claim family: humans
        resolve families, the graph invalidates only the children
        that actually contradicted."""
        kids = [r[0] for r in self.db.execute(
            "SELECT id FROM observations WHERE parent_id=? ORDER BY id",
            (oid,))]
        return [oid] + kids

    def resolve_contradiction(self, winner_id: str, loser_id: str,
                              resolved_by: str = "human", at: str | None = None) -> dict:
        """Resolve a flagged contradiction. The loser is invalidated, not
        deleted: its valid_until closes at `at`, the contradicts edge
        closes too, carrying the resolution record in its evidence
        (winner/loser/resolved_by/at — no separate supersedes edge). Open work
        justified only by invalidated claims is abandoned with a reason
        edge from the winner; work justified by the winner that was
        blocked on this contradiction has that precondition lifted.

        Family-aware (G4): winner/loser may name bundled parents.
        Only loser-family children participating in a live contradicts
        edge against the winner family are invalidated — true factual
        siblings bundled with a losing keep-claim survive."""
        at = at or self.now()
        fam_w = self.observation_family(winner_id)
        fam_l = self.observation_family(loser_id)
        ph_w = ",".join("?" * len(fam_w))
        ph_l = ",".join("?" * len(fam_l))
        edges = self.db.execute(
            "SELECT id,src_id,dst_id,evidence FROM edges "
            "WHERE type='contradicts' AND valid_until IS NULL AND "
            f"((src_id IN ({ph_w}) AND dst_id IN ({ph_l})) OR "
            f"(src_id IN ({ph_l}) AND dst_id IN ({ph_w})))",
            (*fam_w, *fam_l, *fam_l, *fam_w)).fetchall()
        if edges:
            loser_nodes = sorted({e["src_id"] if e["src_id"] in fam_l
                                  else e["dst_id"] for e in edges})
            winner_nodes = sorted({e["src_id"] if e["src_id"] in fam_w
                                   else e["dst_id"] for e in edges})
            # The human resolved family vs family: normative sibling
            # claims in the losing bundle ("do not remove it" next
            # to the edged keep-claim) lose too, or the textual
            # dispute guard keeps work blocked after resolution.
            # Factual siblings survive — that is the point of G4.
            normative = ("keep", "kept", "do not remove",
                         "not be removed", "must not", "indefinitely")
            for node in fam_l:
                if node in loser_nodes:
                    continue
                r = self.db.execute(
                    "SELECT text,status FROM observations WHERE id=?",
                    (node,)).fetchone()
                if r and r[1] == "active" and any(
                        m in r[0].lower() for m in normative):
                    loser_nodes.append(node)
            loser_nodes.sort()
        else:
            # Textual dispute: judge missed the contradiction (bundled
            # claims / prompt variance) but a human resolution still
            # needs a path. Allow when both observations exist and the
            # loser is active; record resolution without an edge.
            loser = self.db.execute(
                "SELECT status FROM observations WHERE id=?",
                (loser_id,)).fetchone()
            winner = self.db.execute(
                "SELECT status FROM observations WHERE id=?",
                (winner_id,)).fetchone()
            if not loser or not winner or loser[0] != "active":
                raise ValueError(
                    f"no live contradicts edge between {winner_id} and {loser_id}")
            loser_nodes, winner_nodes = [loser_id], [winner_id]
        for node in loser_nodes:
            self.db.execute(
                "UPDATE observations SET valid_until=?, "
                "status='invalidated' WHERE id=?", (at, node))
        for e in edges:
            try:
                ev = json.loads(e["evidence"] or "{}")
            except (ValueError, TypeError):
                ev = {}
            ev["resolution"] = {"winner": winner_id, "loser": loser_id,
                                "resolved_by": resolved_by,
                                "resolved_at": at}
            self.db.execute(
                "UPDATE edges SET valid_until=?, evidence=? WHERE id=?",
                (at, json.dumps(ev), e["id"]))
        # An invalidated claim may contradict several claims;
        # invalidating it closes every live contradicts edge touching it.
        for node in loser_nodes:
            self.db.execute(
                "UPDATE edges SET valid_until=? WHERE type='contradicts' "
                "AND valid_until IS NULL AND (src_id=? OR dst_id=?)",
                (at, node, node))
        self.db.commit()
        abandoned, unblocked = [], []
        # Abandon open work whose justification is now entirely
        # inactive. Work also justified by a surviving sibling claim
        # (G4) or another live claim is not abandoned.
        ph_loser = ",".join("?" * len(loser_nodes))
        for w in self.db.execute(
                "SELECT w.id,w.status FROM work_items w "
                "JOIN edges e ON e.type='justifies' "
                "AND e.dst_kind='work_item' AND e.dst_id=w.id "
                f"WHERE e.src_id IN ({ph_loser}) AND w.status IN "
                "('proposed','ready','blocked')",
                loser_nodes).fetchall():
            justifying = [r[0] for r in self.db.execute(
                "SELECT src_id FROM edges WHERE type='justifies' "
                "AND dst_id=?", (w["id"],))]
            statuses = {r[0]: r[1] for r in self.db.execute(
                "SELECT id,status FROM observations WHERE id IN (%s)"
                % ",".join("?" * len(justifying)), justifying)} \
                if justifying else {}
            # Group by family: a factual sibling inside the losing
            # bundle does not keep loser-justified work alive; an
            # independent active justifier from another family does.
            if justifying and all(
                    j in fam_l or statuses.get(j) != "active"
                    for j in justifying):
                self.set_work_status(w["id"], "abandoned",
                                     resolution_obs_id=winner_id)
                self.add_edge(
                    "observation", winner_nodes[0], "work_item", w["id"],
                    "affects", resolved_by, 1.0,
                    {"effect": "abandoned",
                     "reason": f"justifying observation(s) "
                               f"{loser_nodes} invalidated"},
                    valid_from=at)
                abandoned.append(w["id"])
        ph_winner = ",".join("?" * len(winner_nodes + [winner_id]))
        for w in self.db.execute(
                "SELECT w.id,w.status,w.preconditions FROM work_items w "
                "JOIN edges e ON e.type='justifies' "
                "AND e.dst_kind='work_item' AND e.dst_id=w.id "
                f"WHERE e.src_id IN ({ph_winner})",
                winner_nodes + [winner_id]).fetchall():
            pre = json.loads(w["preconditions"] or "[]")
            kept = [x for x in pre if not (
                x.get("kind") == "contradiction"
                and ({x.get("observation"), x.get("with")}
                     & set(loser_nodes))
                and ({x.get("observation"), x.get("with"), None}
                     & (set(fam_w) | {None})))]
            if len(kept) != len(pre):
                self.db.execute(
                    "UPDATE work_items SET preconditions=? WHERE id=?",
                    (json.dumps(kept), w["id"]))
                self.db.commit()
                if w["status"] == "blocked" and not kept:
                    self.set_work_status(w["id"], "ready")
                unblocked.append(w["id"])
        return {"winner": winner_id, "loser": loser_id, "resolved_at": at,
                "loser_valid_until": at, "invalidated": loser_nodes,
                "work_abandoned": abandoned,
                "work_unblocked": unblocked}

    # -- hybrid search (embeddings + BM25, reciprocal rank fusion) ---------
    def _search_docs(self, kinds, include_historical=False):
        docs = []
        if "observation" in kinds:
            sql = "SELECT id,text,embedding,status FROM observations"
            if not include_historical:
                # Current-state search: duplicate/invalidated/stale/
                # superseded claims are history, not present belief.
                sql += " WHERE status='active'"
            else:
                # Historical/audit search returns observations as
                # written: split parents, not their atomic children
                # (children crowd the parent out of top-k; Local model
                # 2026-12-29 day-30). Claim-level history stays in
                # the DB / family views.
                sql += " WHERE parent_id IS NULL"
            for r in self.db.execute(sql):
                docs.append(("observation", r["id"], r["text"], r["embedding"],
                             r["status"]))
        if "entity" in kinds:
            for r in self.db.execute(
                    "SELECT id,kind,name,description,embedding FROM entities"):
                docs.append(("entity", r["id"],
                             f"{r['kind']}: {r['name']}. {r['description']}",
                             r["embedding"], None))
        if "work_item" in kinds:
            for r in self.db.execute(
                    "SELECT id,title,description,embedding,status FROM work_items "
                    "WHERE status!='duplicate'"):
                docs.append(("work_item", r["id"],
                             f"{r['title']}. {r['description']}".strip(),
                             r["embedding"], r["status"]))
        if "edge" in kinds:
            # Edges (core + descriptive) are searchable assertions:
            # "owned_by billing" finds the edge, not just its endpoints.
            for r in self.db.execute("SELECT * FROM edges"):
                docs.append(("edge", str(r["id"]),
                             f"{r['type']} {r['src_kind']} {r['src_id']} "
                             f"{r['dst_kind']} {r['dst_id']} "
                             f"{r['evidence'] or ''}".strip(),
                             None, r["type"]))
        return docs

    def rebuild_search_index(self) -> dict:
        """Rebuild the derived FTS5/BM25 index from stored text."""
        docs = self._search_docs(("observation", "entity", "work_item", "edge"))
        if self.fts5:
            self.db.execute("DELETE FROM search_index")
            self.db.executemany("INSERT INTO search_index(kind,ref_id,text) "
                                "VALUES(?,?,?)",
                                [(k, i, t) for k, i, t, _, _ in docs])
            self.db.commit()
        return {"indexed": len(docs), "backend": "fts5-bm25" if self.fts5
                else "python-bm25"}

    def _bm25_ranks(self, query: str, docs) -> dict:
        """{(kind,id): (rank, score)} from BM25. FTS5 if available, else
        pure-Python BM25 over the same docs (no extra dependencies)."""
        terms = re.findall(r"[A-Za-z0-9_]+", query.lower())
        if not terms:
            return {}
        if self.fts5:
            self.rebuild_search_index()
            match = " OR ".join(f'"{t}"' for t in terms)
            kinds = sorted({d[0] for d in docs})
            ph = ",".join("?" * len(kinds))
            rows = self.db.execute(
                "SELECT kind,ref_id,bm25(search_index) s FROM search_index "
                f"WHERE search_index MATCH ? AND kind IN ({ph}) ORDER BY s",
                (match, *kinds)).fetchall()
            return {(r["kind"], r["ref_id"]): (i + 1, round(-r["s"], 3))
                    for i, r in enumerate(rows)}
        import math
        toks = {d[1]: re.findall(r"[a-z0-9_]+", d[2].lower()) for d in docs}
        kind_of = {d[1]: d[0] for d in docs}
        n = len(docs)
        avgdl = sum(len(v) for v in toks.values()) / max(1, n)
        df = {t: sum(1 for v in toks.values() if t in v) for t in terms}
        scores = {}
        for did, words in toks.items():
            sc = 0.0
            for t in terms:
                tf = words.count(t)
                if not tf:
                    continue
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                sc += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(words) / avgdl))
            if sc > 0:
                scores[(kind_of[did], did)] = sc
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        return {k: (i + 1, round(v, 3)) for i, (k, v) in enumerate(ranked)}

    def search(self, query: str, k: int = 10,
               kinds=("observation", "entity", "work_item"),
               include_historical=False) -> list[dict]:
        """Hybrid search: embedding similarity + BM25 keyword, fused by
        reciprocal rank fusion (RRF, k=60). Embeddings find paraphrases
        but are nearly blind to identifiers; BM25 is exact on identifiers
        and blind to paraphrase. Each covers the other's blind spot.
        Read-path only; indexes are derived and rebuildable."""
        import numpy as np

        docs = self._search_docs(kinds, include_historical)
        if not docs:
            return []
        q = self.embedder.encode([query])[0]
        vecs, keys = [], []
        for kind, did, text, emb, status in docs:
            vecs.append(blob_to_vec(emb) if emb else
                        self.embedder.encode([text])[0])
            keys.append((kind, did))
        sims = np.stack(vecs) @ q
        emb_order = sims.argsort()[::-1]
        emb_rank = {keys[i]: (r + 1, round(float(sims[i]), 3))
                    for r, i in enumerate(emb_order)}
        doc_keys = {(d[0], d[1]) for d in docs}
        bm_rank = {k: v for k, v in self._bm25_ranks(query, docs).items()
                   if k in doc_keys}
        text_of = {(d[0], d[1]): d[2] for d in docs}
        status_of = {(d[0], d[1]): d[4] for d in docs}
        fused = {}
        for key in set(emb_rank) | set(bm_rank):
            score = 0.0
            if key in emb_rank:
                score += 1.0 / (60 + emb_rank[key][0])
            if key in bm_rank:
                score += 1.0 / (60 + bm_rank[key][0])
            fused[key] = score
        out = []
        for key, score in sorted(fused.items(), key=lambda kv: -kv[1])[:k]:
            out.append({
                "kind": key[0], "id": key[1], "rrf_score": round(score, 5),
                "embedding_rank": emb_rank.get(key, (None, None))[0],
                "embedding_similarity": emb_rank.get(key, (None, None))[1],
                "bm25_rank": bm_rank.get(key, (None, None))[0],
                "bm25_score": bm_rank.get(key, (None, None))[1],
                "status": status_of.get(key), "text": text_of[key]})
        return out

    def query_text(self, text: str, k: int = 10) -> list[dict]:
        import numpy as np

        q = self.embedder.encode([text])[0]
        rows = self.db.execute(
            "SELECT id,text,author,status,embedding FROM observations "
            "WHERE status='active'").fetchall()
        if not rows:
            return []
        mat = np.stack([blob_to_vec(r["embedding"]) for r in rows])
        sims = mat @ q
        order = sims.argsort()[::-1][:k]
        return [{"id": rows[i]["id"], "similarity": round(float(sims[i]), 3),
                 "author": rows[i]["author"], "status": rows[i]["status"],
                 "text": rows[i]["text"]} for i in order]

    def stats(self) -> dict:
        out = {}
        for t in ("entities", "observations", "work_items", "edges", "judge_cache"):
            out[t] = self.db.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
        out["work_by_status"] = {r["status"]: r["c"] for r in self.db.execute(
            "SELECT status, COUNT(*) c FROM work_items GROUP BY status")}
        out["observations_by_status"] = {
            r["status"]: r["c"] for r in self.db.execute(
                "SELECT status, COUNT(*) c FROM observations "
                "GROUP BY status")}
        out["edges_by_type"] = {r["type"]: r["c"] for r in self.db.execute(
            "SELECT type, COUNT(*) c FROM edges GROUP BY type")}
        return out

    def snapshot(self) -> dict:
        """Full graph as JSON-able dict (for the UI)."""
        def rows(sql):
            return [dict(r) for r in self.db.execute(sql).fetchall()]

        ents = rows("SELECT id,kind,name,description,canonical_id,source FROM entities")
        obs = rows("SELECT id,text,author,author_kind,status,canonical_id,created_at,valid_from,valid_until,parent_id,split_state "
                   "FROM observations")
        work = rows("SELECT id,type,title,description,status,claimer,preconditions,entity_id,"
                    "created_by FROM work_items")
        edges = rows("SELECT src_kind,src_id,dst_kind,dst_id,type,asserted_by,"
                     "confidence,evidence,valid_from,valid_until FROM edges")
        return {"entities": ents, "observations": obs, "work_items": work, "edges": edges}


# --------------------------------------------------------------------------
# Structured ingestion: deterministic sync from a structured source of truth.
# No judge: canonical IDs mean no dedup problem. Idempotent by construction.
# --------------------------------------------------------------------------

def sync_flags(kg: KG, flags: list[dict], today: str) -> dict:
    """Upsert knob entities + removal work items from a flag registry,
    propagating registry state changes to existing work (G1).

    Registry rows: {id, name, owner, rollout_state, rollout_completed
    (date|null), created}. Rules (policy as data, applied uniformly):
      - entity knob:<id> upserted by canonical ID
      - rollout complete -> removal work blocked until completed+30d
        (not_before precondition); ready if that date has passed.
        If work already exists from the ramping era, its preconditions
        are rewritten to the not_before rule (state propagation).
      - rollout in progress -> removal work blocked on rollout-complete;
        existing ready work is demoted back to blocked.
      - permanent -> no work created; existing open removal work is
        abandoned with a state-change observation as evidence (the
        golden path is the authority lane: a flag that became a kill
        switch must not stay removable).
    Re-running with the same registry is a no-op. Claimed/done work is
    never rewritten by sync (a human/agent owns it by then).
    """
    created_entities = created_work = updated_work = abandoned_work = 0
    today_d = datetime.fromisoformat(today).date()
    kg.set_clock(today + "T12:00:00+00:00")
    for f in flags:
        eid = f"knob:{f['id']}"
        existed = kg.db.execute("SELECT id FROM entities WHERE id=?",
                                (eid,)).fetchone()
        kg.add_entity(eid, "knob", f["name"],
                      f"Rollout flag owned by {f['owner']}. "
                      f"State: {f['rollout_state']}.",
                      attrs=f, source="structured-sync:flag-registry",
                      upsert=True)
        if not existed:
            created_entities += 1
        wid = f"work:remove-{f['id']}"
        existing = kg.db.execute("SELECT * FROM work_items WHERE id=?",
                                 (wid,)).fetchone()
        if f["rollout_state"] == "permanent":
            if existing and existing["status"] in (
                    "proposed", "ready", "blocked"):
                oid = f"obs:sync-{f['id']}-permanent-{today}"
                if not kg.db.execute(
                        "SELECT id FROM observations WHERE id=?",
                        (oid,)).fetchone():
                    kg.observe(
                        oid,
                        f"Flag registry: {f['id']} {f['name']} is now "
                        "permanent; do not remove it.",
                        author="structured-sync:flag-registry",
                        author_kind="system",
                        provenance={"registry_state": "permanent",
                                    "source_date": today},
                        about=(eid,), created_at=kg.now())
                kg.set_work_status(wid, "abandoned",
                                   resolution_obs_id=oid)
                kg.add_edge("observation", oid, "work_item", wid,
                            "affects", "structured-sync:flag-registry",
                            1.0, {"effect": "abandoned",
                                  "reason": "registry state permanent"})
                abandoned_work += 1
            continue
        if f["rollout_state"] == "complete" and f.get("rollout_completed"):
            done_d = datetime.fromisoformat(f["rollout_completed"]).date()
            not_before = done_d + timedelta(days=30)
            status = "ready" if today_d >= not_before else "blocked"
            pre = [{"kind": "not_before", "date": not_before.isoformat(),
                    "rule": "removable 30 days after rollout completes",
                    "rollout_completed": f["rollout_completed"]}]
        else:
            status = "blocked"
            pre = [{"kind": "observation_condition",
                    "condition": f"rollout of knob {f['id']} complete",
                    "rule": "removable 30 days after rollout completes",
                    "entity_id": eid,
                    "satisfied_by_keywords": ["rollout complete",
                                              "rollout completed"]}]
        if existing:
            if existing["status"] in ("proposed", "ready", "blocked"):
                old_pre = json.loads(existing["preconditions"] or "[]")
                # Preserve non-sync preconditions (contradictions etc).
                kept = [p for p in old_pre
                        if p.get("kind") == "contradiction"]
                new_pre = kept + pre
                new_status = "blocked" if kept else status
                if (new_pre != old_pre
                        or new_status != existing["status"]):
                    kg.db.execute(
                        "UPDATE work_items SET preconditions=?, "
                        "status=?, updated_at=? WHERE id=?",
                        (json.dumps(new_pre), new_status, kg.now(), wid))
                    kg.db.commit()
                    updated_work += 1
            continue
        kg.propose_work(wid, "flag-removal",
                        f"Remove knob {f['name']} ({f['id']})",
                        entity_id=eid,
                        created_by="structured-sync:flag-registry",
                        preconditions=pre, status=status)
        created_work += 1
    return {"entities_created": created_entities,
            "work_created": created_work, "work_updated": updated_work,
            "work_abandoned": abandoned_work, "flags_seen": len(flags)}


# --------------------------------------------------------------------------
# Sweep: the offline garbage collector.
# --------------------------------------------------------------------------

def _pair_hash(kind, a_id, b_id, a_text, b_text, judge_name):
    # Prompt/model version is part of verdict identity: a cached
    # verdict from an older prompt must not silently govern after a
    # prompt change (verdict versioning gap, external trial).
    h = hashlib.sha256()
    h.update(f"{PROMPT_VERSION}|{kind}|{judge_name}|{a_id}|{b_id}|"
             f"{a_text}|{b_text}".encode())
    return h.hexdigest()



def _entity_alias_plausible(a, b) -> bool:
    """Conservative identity guard for entity merges.

    External trial: templated descriptions ("Java class X") made
    distinct classes look identical to a lexical judge, and one false
    entity merge cascaded into observation/work/lifecycle errors.
    Semantic similarity is not identity. A merge needs lexical alias
    evidence (case/punctuation variant, token reorder, small edit,
    Impl/old/new qualifier) or an explicit rename/alias mention in
    either description. False splits are recoverable; false merges
    suppress distinct work.
    """
    def norm(x):
        return re.sub(r"[^a-z0-9]", "", (x or "").lower())
    def tokens(x):
        return re.findall(r"[a-z0-9]+", re.sub(
            r"(?<=[a-z0-9])(?=[A-Z])", " ", x or "").lower())
    na, nb = norm(a["name"]), norm(b["name"])
    if na and na == nb:
        return True
    # Qualified vs unqualified identifier: legacy_status_code vs
    # orders.legacy_status_code is the same field named with and
    # without its table qualifier. Require one side to be exactly
    # the dot-suffix of the other; two differently qualified names
    # (orders.status vs users.status) remain distinct.
    qa = [norm(x) for x in (a["name"] or "").split(".") if norm(x)]
    qb = [norm(x) for x in (b["name"] or "").split(".") if norm(x)]
    if qa and qb and (qa == qb[-len(qa):] or qb == qa[-len(qb):]):
        return True
    ta, tb = tokens(a["name"]), tokens(b["name"])
    if ta and sorted(ta) == sorted(tb):
        return True
    # Qualifier variants: KDTreeImpl/KDTree, FooOld/Foo, Foo2/Foo.
    qualifiers = {"impl", "old", "new", "legacy", "v1", "v2", "2"}
    if set(ta) ^ set(tb) and (set(ta) ^ set(tb)) <= qualifiers:
        return True
    # Small edit distance on long identifiers (getCoordiate ->
    # getCoordinate), computed with a bounded Levenshtein.
    if min(len(na), len(nb)) >= 6 and abs(len(na) - len(nb)) <= 2:
        prev = list(range(len(nb) + 1))
        for i, ca in enumerate(na, 1):
            cur = [i]
            for j, cb in enumerate(nb, 1):
                cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                               prev[j - 1] + (ca != cb)))
            prev = cur
        if prev[-1] <= 2:
            return True
    text_a = f"{a['name']} {a['description']}".lower()
    text_b = f"{b['name']} {b['description']}".lower()
    alias_words = ("renamed", "formerly", "previously known", "alias",
                   "pre-rename", "historical name", "after rename")
    if any(w in text_a or w in text_b for w in alias_words) and (
            b["name"].lower() in text_a or a["name"].lower() in text_b
            or na in norm(text_b) or nb in norm(text_a)):
        return True
    return False

class Sweep:
    # floor: shortlist similarity threshold, embedder-calibrated.
    # 0.6 for semantic embedders, calibrated on the Local model+BGE-M3
    # 2026-12-29 longitudinal run: every duplicate verdict had
    # sim >= 0.726 and every contradicts >= 0.617, while pairs below
    # 0.6 were 11/18 unrelated and 7/18 related (related edges are
    # descriptive; no code branches on them). The old 0.35 floor
    # paid 158 judge calls for 26 actionable verdicts. The hash test
    # embedder's sparse sims need the old 0.35.
    def __init__(self, kg: KG, judge, top_k=6, floor=None,
                 entity_floor=0.55, today=None, run_id=None):
        self.kg = kg
        self.judge = judge
        self.top_k = top_k
        if floor is None:
            floor = 0.35 if "hash" in (kg.embedder.name or "") else 0.6
        self.floor = floor
        self.entity_floor = entity_floor
        self.today = today or datetime.now(timezone.utc).date().isoformat()
        self.run_id = run_id or f"sweep-{int(time.time())}"
        self.decisions = []
        self.judged_pairs = []  # (kind, a_id, b_id, verdict, from_cache)
        self.splitter_calls = 0
        # Economics + resilience accounting (2026-12-29): every
        # skipped/pruned/deferred model operation is counted and
        # surfaced in the summary — a skip path that is not auditable
        # is a silent failure mode.
        self.verdict_counts = {}
        self.deterministic_verdicts = 0
        self.skipped_inactive_pairs = 0
        self.splitter_prefiltered = 0
        self.pending_model_operations = 0
        self.model_available = True
        self.model_error = None
        self.degraded_phases = []
        # Sweep date drives the graph clock: all writes this sweep make
        # carry simulated time when a simulation provides `today`.
        if today:
            kg.set_clock(today + "T12:00:00+00:00")

    def now(self) -> str:
        return self.kg.now()

    def log(self, action, detail):
        self.decisions.append({"action": action, **detail})
        self.kg.db.execute(
            "INSERT INTO sweep_log(run_id,ts,action,detail) VALUES(?,?,?,?)",
            (self.run_id, self.now(), action, json.dumps(detail)))
        self.kg.db.commit()

    def _model_failed(self, error, context):
        """Open the sweep's model circuit breaker (G6): after a
        transport failure, stop paying for calls to a dead endpoint,
        log loudly, and leave every pending operation in its
        pre-sweep state for the next sweep. Never cache the failure
        as a verdict; never mark work checked."""
        if self.model_available:
            self.model_available = False
            self.model_error = str(error)
            self.log("model_unavailable",
                     {"error": str(error), "context": context})

    def _pending_verdict(self, kind, a_id, b_id):
        self.pending_model_operations += 1
        self.judged_pairs.append((kind, a_id, b_id, "pending", False))
        return {"verdict": "unrelated", "confidence": 0.0,
                "reason": "model unavailable (deferred)",
                "from_cache": False, "latency_s": 0.0,
                "parse_failure": False, "model_unavailable": True,
                "pending": True}

    def judge_pair(self, kind, a_id, b_id, a_text, b_text) -> dict:
        # Deterministic exact-duplicate shortcut (economics): same
        # normalized words = same claim. Entity partitioning has
        # already run, so this cannot merge across targets.
        if kind != "entity_link":
            na, nb = (_normalized_claim_text(a_text),
                      _normalized_claim_text(b_text))
            if na and na == nb:
                self.deterministic_verdicts += 1
                self.verdict_counts["duplicate"] = \
                    self.verdict_counts.get("duplicate", 0) + 1
                self.judged_pairs.append(
                    (kind, a_id, b_id, "duplicate", False))
                return {"verdict": "duplicate", "confidence": 1.0,
                        "reason": "exact normalized text",
                        "from_cache": False, "latency_s": 0.0,
                        "parse_failure": False, "deterministic": True}
        if not self.model_available:
            return self._pending_verdict(kind, a_id, b_id)
        ph = _pair_hash(kind, a_id, b_id, a_text, b_text, self.judge.name)
        cached = self.kg.db.execute(
            "SELECT verdict,confidence,attempts,last_attempt,raw FROM judge_cache "
            "WHERE pair_hash=?", (ph,)).fetchone()
        if cached and cached["verdict"] == "parse_failure":
            # Bounded retry: a pair the judge persistently cannot
            # answer must not burn a call every sweep forever
            # (Local model 90-day run: 1 call/sweep at day 88/90).
            # Retry up to 2 attempts, then cool down 30 days.
            last = (cached["last_attempt"] or "")[:10]
            age = ((datetime.fromisoformat(self.today).date()
                    - datetime.fromisoformat(last).date()).days
                   if last else 999)
            if (cached["attempts"] or 1) >= 2 and age < 30:
                v = {"verdict": "unrelated", "confidence": 0.0,
                     "reason": "parse failure (cooldown)",
                     "from_cache": True, "latency_s": 0.0,
                     "parse_failure": True}
                self.judged_pairs.append(
                    (kind, a_id, b_id, v["verdict"], True))
                return v
            cached = None
        if cached:
            parsed = parse_verdict(cached["raw"] or "",
                                   {cached["verdict"]}) or {}
            v = {"verdict": cached["verdict"], "confidence": cached["confidence"],
                 # Legacy cached contradictions have no materiality
                 # field; default to blocking (safe) until re-judged
                 # under a prompt version that records it.
                 "blocks_work": parsed.get("blocks_work", True),
                 "reason": parsed.get("reason", ""),
                 "from_cache": True, "latency_s": 0.0, "parse_failure": False}
        else:
            try:
                try:
                    v = self.judge.classify(a_text, b_text, kind=kind)
                except ModelUnavailable as e:
                    if not e.retryable:
                        raise
                    # One immediate retry for transient transport
                    # failure; a second failure opens the circuit.
                    v = self.judge.classify(a_text, b_text, kind=kind)
            except Exception as e:
                # Judge endpoint failure (G6): defer, log, open the
                # circuit, and NEVER cache the failure — the old code
                # recorded transport errors as parse failures, so two
                # sweeps during an outage put the pair into a 30-day
                # cooldown as if the judge had answered "unrelated".
                self._model_failed(e, f"judge_pair:{kind}:{a_id}:{b_id}")
                return self._pending_verdict(kind, a_id, b_id)
            v["from_cache"] = False
            # Parse failures are not verdicts, but they are attempts:
            # record them with a bounded-retry counter instead of
            # either caching a permanent "unrelated" or re-paying a
            # judge call every sweep forever.
            if v.get("parse_failure"):
                self.kg.db.execute(
                    "INSERT INTO judge_cache(pair_hash,kind,a_id,b_id,verdict,"
                    "confidence,judge,raw,latency_s,created_at,attempts,"
                    "last_attempt) VALUES(?,?,?,?,?,?,?,?,?,?,1,?) "
                    "ON CONFLICT(pair_hash) DO UPDATE SET "
                    "attempts=judge_cache.attempts+1, last_attempt=excluded.last_attempt",
                    (ph, kind, a_id, b_id, "parse_failure", 0.0,
                     self.judge.name, v.get("raw", ""),
                     v.get("latency_s", 0.0), self.now(), self.now()))
            else:
                self.kg.db.execute(
                    "INSERT OR REPLACE INTO judge_cache(pair_hash,kind,a_id,b_id,verdict,"
                    "confidence,judge,raw,latency_s,created_at,attempts,"
                    "last_attempt) VALUES(?,?,?,?,?,?,?,?,?,?,1,?)",
                    (ph, kind, a_id, b_id, v["verdict"], v["confidence"], self.judge.name,
                     v.get("raw", ""), v.get("latency_s", 0.0), self.now(),
                     self.now()))
            self.kg.db.commit()
        self.verdict_counts[v["verdict"]] = \
            self.verdict_counts.get(v["verdict"], 0) + 1
        self.judged_pairs.append((kind, a_id, b_id, v["verdict"], v["from_cache"]))
        return v

    def shortlist_pairs(self, rows, floor):
        """rows: list of (id, text, embedding_blob). Returns set of (a,b,sim)
        with a<b, each row's top-k neighbors above floor."""
        import numpy as np

        if len(rows) < 2:
            return set(), {}
        mat = np.stack([blob_to_vec(r[2]) for r in rows])
        sims = mat @ mat.T
        pairs = {}
        neighbors = {}
        for i in range(len(rows)):
            order = [j for j in sims[i].argsort()[::-1] if j != i][: self.top_k]
            neighbors[rows[i][0]] = [rows[j][0] for j in order
                                     if float(sims[i][j]) >= floor]
            for j in order:
                s = float(sims[i][j])
                if s < floor:
                    continue
                a, b = sorted((rows[i][0], rows[j][0]))
                pairs[(a, b)] = max(s, pairs.get((a, b), 0.0))
        return {(a, b, s) for (a, b), s in pairs.items()}, neighbors

    def run(self) -> dict:
        t0 = time.time()
        calls0 = getattr(self.judge, "calls", 0)
        fails0 = getattr(self.judge, "parse_failures", 0)
        try:
            self.judge.start()
        except Exception as e:
            # G6 server-start failure: the sweep still runs its
            # deterministic passes and reports degraded, instead of
            # raising and leaving operators to guess what state the
            # graph is in. Model-dependent work stays pending.
            self._model_failed(e, "judge_start")
        cand = {"pairs": 0, "neighbors": {}}
        ent_cand = {"pairs": 0}
        work_cand = {"pairs": 0, "merged": []}
        split, linked, derived, transitions, abandoned = [], [], [], [], []
        try:
            lifecycle = self._lifecycle_pass()
            expired = self._expire_claims()
            split_ran = self.model_available
            if self.model_available:
                split = self._split_pass()
            if self.model_available:
                linked = self._link_unlinked_pass()
            if self.model_available:
                cand = self._observation_pass()
            if self.model_available:
                ent_cand = self._entity_pass()
            if self.model_available:
                work_cand = self._work_dedup_pass()
            if self.model_available:
                derived = self._derive_work()
            # Blocking on existing/textual contradictions is
            # deterministic and safe during an outage.
            blocked = self._block_contradicted_work()
            if self.model_available:
                transitions = self._evaluate_preconditions()
                abandoned = self._abandon_superseded()
            else:
                # Do not promote or abandon work while consolidation
                # is pending: an unjudged contradiction may be
                # sitting in the pending pairs.
                self.degraded_phases = [
                    "split", "link", "observation", "entity",
                    "work_dedup", "derive", "evaluate", "abandon"]
                if not split_ran:
                    # Split pass never ran (startup outage): count
                    # unchecked claims as pending. If it ran and
                    # died mid-pass it already counted the rest —
                    # counting again would double-report.
                    self.pending_model_operations += self.kg.db.execute(
                        "SELECT COUNT(*) FROM observations "
                        "WHERE status='active' AND split_state IS NULL "
                        "AND parent_id IS NULL").fetchone()[0]
        finally:
            try:
                self.judge.close()
            except Exception:
                pass
        summary = {
            "run_id": self.run_id, "judge": self.judge.name,
            "observation_candidate_pairs": cand["pairs"],
            "entity_candidate_pairs": ent_cand["pairs"],
            "work_candidate_pairs": work_cand["pairs"],
            "work_merged": work_cand["merged"],
            "abandon_deferred": getattr(self, "abandon_deferred", []),
            "shortlists": cand["neighbors"],
            "decisions": self.decisions,
            "judge_calls": getattr(self.judge, "calls", 0) - calls0,
            "splitter_calls": self.splitter_calls,
            "splitter_prefiltered": self.splitter_prefiltered,
            "deterministic_verdicts": self.deterministic_verdicts,
            "skipped_inactive_pairs": self.skipped_inactive_pairs,
            "verdict_counts": dict(self.verdict_counts),
            "model_status": "ok" if self.model_available else "degraded",
            "model_error": self.model_error,
            "pending_model_operations": self.pending_model_operations,
            "degraded_phases": self.degraded_phases,
            "parse_failures": getattr(self.judge, "parse_failures", 0) - fails0,
            "lifecycle": lifecycle, "split_observations": split,
            "linked_observations": linked,
            "claims_expired": expired,
            "derived_work": derived, "contradiction_blocked": blocked,
            "transitions": transitions,
            "abandoned": abandoned,
            "sweep_seconds": round(time.time() - t0, 2),
        }
        return summary

    def _lifecycle_pass(self):
        """Stale-vs-reintroduced classification for claims about removed
        entities. The distinguishing evidence is provenance time vs
        removal time, not text similarity: a claim whose source
        predates removal is stale on arrival; a current-source claim
        asserting the entity is back reintroduces it as a new
        generation. Runs before judging/derivation/mining so stale
        claims never reach them as active evidence."""
        actions = []
        for ent in self.kg.db.execute(
                "SELECT id,attrs FROM entities WHERE canonical_id IS NULL"):
            st = self.kg.entity_state(ent["id"])
            if st["state"] != "removed" or not st["removed_at"]:
                continue
            for o in self.kg.db.execute(
                    "SELECT o.id,o.text,o.provenance,o.created_at "
                    "FROM observations o JOIN edges e "
                    "ON e.src_kind='observation' AND e.src_id=o.id "
                    "AND e.type='about' AND e.dst_id=? "
                    "WHERE o.status='active'", (ent["id"],)).fetchall():
                try:
                    prov = json.loads(o["provenance"] or "{}")
                except (ValueError, TypeError):
                    prov = {}
                source_date = prov.get("source_date") or \
                    (o["created_at"] or "")[:10]
                removed_date = st["removed_at"][:10]
                text = o["text"].lower()
                reintro = any(p in text for p in (
                    "reintroduced", "regression", "is back",
                    "reads again", "exists again"))
                if source_date > removed_date and reintro:
                    res = self.kg.mark_entity_reintroduced(
                        ent["id"], at=self.now(), evidence_obs_id=o["id"])
                    actions.append({"action": "entity_reintroduced",
                                    **res})
                    self.log("entity_reintroduced", actions[-1])
                    break
                if source_date <= removed_date:
                    # Resolution observations themselves are about the
                    # entity and postdate/eq removal; keep them.
                    if any(p in text for p in ("removed", "no longer "
                                               "exists")) and \
                            source_date == removed_date:
                        continue
                    self.kg.db.execute(
                        "UPDATE observations SET status='stale', "
                        "valid_until=? WHERE id=?",
                        (st["removed_at"], o["id"]))
                    self.kg.db.commit()
                    actions.append(
                        {"action": "stale_observation_suppressed",
                         "observation": o["id"], "entity": ent["id"],
                         "source_date": source_date,
                         "removed_at": st["removed_at"]})
                    self.log("stale_observation_suppressed", actions[-1])
        return actions

    def _split_pass(self):
        """G4 claim decomposition: bundled observations are split into
        atomic child claims before linking/judging/derivation, so
        dedup, contradiction, temporal supersession, and resolution
        all operate at claim granularity with the existing machinery.

        Why sweep-time, not write-time: the write path stays cheap
        (embed + store, no model); decomposition is garbage
        collection, like dedup. Why materialized children, not
        pairwise sub-claim verdicts: a partial contradiction must be
        resolvable without invalidating true sibling claims, which
        requires the sub-claims to be nodes.

        Children inherit author, provenance (+split_from), about and
        justifies edges, and the parent's created_at (claim date —
        temporal semantics are about when the claim was made, not
        when it was split). The parent closes as status='split' with
        valid_until=now; nothing is deleted and the split_from
        descriptive edge keeps the family visible in the graph.
        Split-checked observations are marked, so no-change sweeps
        pay zero splitter calls. Obviously-atomic claims are
        pre-filtered deterministically (counted, see
        ``obviously_atomic``). Splitter output failure is
        bounded-retry (2 attempts, then marked atomic and logged
        loudly); transport failure is different — the observation
        stays unchecked (split_state NULL) and pending, however many
        sweeps the outage spans."""
        split = []
        splitter = getattr(self.judge, "split_claims", None)
        if splitter is None:
            return split
        rows = self.kg.db.execute(
            "SELECT * FROM observations WHERE status='active' "
            "AND split_state IS NULL AND parent_id IS NULL "
            "ORDER BY created_at,id").fetchall()
        for idx, o in enumerate(rows):
            about = [r[0] for r in self.kg.db.execute(
                "SELECT dst_id FROM edges WHERE src_kind='observation' "
                "AND src_id=? AND type='about' AND dst_kind='entity'",
                (o["id"],))]
            if about and all(
                    self.kg.entity_state(e)["state"] == "removed"
                    for e in about):
                # Historical record about a tombstoned entity:
                # atomicity no longer matters, do not pay to split.
                self.kg.db.execute(
                    "UPDATE observations SET split_state='atomic' "
                    "WHERE id=?", (o["id"],))
                self.kg.db.commit()
                continue
            if obviously_atomic(o["text"]):
                self.splitter_prefiltered += 1
                self.kg.db.execute(
                    "UPDATE observations SET split_state='atomic' "
                    "WHERE id=?", (o["id"],))
                self.kg.db.commit()
                self.log("splitter_prefiltered_atomic",
                         {"observation": o["id"]})
                continue
            self.splitter_calls += 1
            try:
                try:
                    res = splitter(o["text"])
                except ModelUnavailable as e:
                    if not e.retryable:
                        raise
                    self.splitter_calls += 1
                    res = splitter(o["text"])
            except Exception as e:
                # Transport failure: leave split_state NULL and
                # split_attempts untouched, open the circuit, and
                # count this + remaining rows as pending. The old
                # code counted outages toward the 2-attempt output
                # bound and then marked the claim atomic — a bundle
                # silently never split because the server was down.
                self._model_failed(e, f"split:{o['id']}")
                self.pending_model_operations += len(rows) - idx
                break
            claims = (validate_claims(o["text"], res["claims"])
                      if res.get("claims") else None)
            if claims is None:
                attempts = (o["split_attempts"] or 0) + 1
                if attempts >= 2:
                    self.kg.db.execute(
                        "UPDATE observations SET split_state='atomic', "
                        "split_attempts=? WHERE id=?",
                        (attempts, o["id"]))
                    self.kg.db.commit()
                    self.log("split_failed_giving_up",
                             {"observation": o["id"],
                              "attempts": attempts})
                else:
                    self.kg.db.execute(
                        "UPDATE observations SET split_attempts=? "
                        "WHERE id=?", (attempts, o["id"]))
                    self.kg.db.commit()
                    self.log("split_failed_retry",
                             {"observation": o["id"],
                              "attempts": attempts})
                continue
            if len(claims) == 1:
                # Already atomic. Keep the original text verbatim;
                # never silently rewrite a claim.
                self.kg.db.execute(
                    "UPDATE observations SET split_state='atomic' "
                    "WHERE id=?", (o["id"],))
                self.kg.db.commit()
                continue
            try:
                prov = json.loads(o["provenance"] or "{}")
            except (ValueError, TypeError):
                prov = {}
            child_ids = []
            for i, claim in enumerate(claims, 1):
                cid = f"{o['id']}#{i}"
                child_prov = {**prov, "split_from": o["id"],
                              "split_by": self.judge.name,
                              "split_run": self.run_id}
                self.kg.db.execute(
                    "INSERT OR REPLACE INTO observations(id,text,author,"
                    "author_kind,provenance,embedding,embedding_model,"
                    "canonical_id,status,created_at,valid_from,"
                    "parent_id,split_state,split_attempts) "
                    "VALUES(?,?,?,?,?,?,?,NULL,'active',?,?,?,?,0)",
                    (cid, claim, o["author"], o["author_kind"],
                     json.dumps(child_prov), self.kg._embed(claim),
                     self.kg.embedder.name, o["created_at"],
                     self.now(), o["id"], "atomic"))
                child_ids.append(cid)
            self.kg.db.commit()
            for cid in child_ids:
                for ent in about:
                    self.kg.add_edge(
                        "observation", cid, "entity", ent, "about",
                        o["author"], 1.0,
                        {"inherited_from_split": o["id"],
                         "run": self.run_id},
                        valid_from=o["created_at"])
                self.kg.add_edge(
                    "observation", cid, "observation", o["id"],
                    "split_from", f"sweep:{self.judge.name}", 1.0,
                    {"run": self.run_id}, valid_from=self.now())
            # Work justified by the bundle is justified by its claims.
            for w in self.kg.db.execute(
                    "SELECT dst_id FROM edges WHERE type='justifies' "
                    "AND src_id=?", (o["id"],)).fetchall():
                for cid in child_ids:
                    self.kg.add_edge(
                        "observation", cid, "work_item", w[0],
                        "justifies", f"sweep:{self.judge.name}", 1.0,
                        {"inherited_from_split": o["id"],
                         "run": self.run_id},
                        valid_from=self.now())
            # Contradictions against the bundle close and re-form at
            # claim level in this sweep's observation pass; inheriting
            # them onto every child would block on the wrong claim.
            for e in self.kg.db.execute(
                    "SELECT id,evidence FROM edges WHERE "
                    "type='contradicts' AND valid_until IS NULL AND "
                    "(src_id=? OR dst_id=?)",
                    (o["id"], o["id"])).fetchall():
                try:
                    ev = json.loads(e["evidence"] or "{}")
                except (ValueError, TypeError):
                    ev = {}
                ev["split_superseded"] = {"parent": o["id"],
                                          "children": child_ids,
                                          "at": self.now()}
                self.kg.db.execute(
                    "UPDATE edges SET valid_until=?, evidence=? "
                    "WHERE id=?", (self.now(), json.dumps(ev), e["id"]))
            self.kg.db.execute(
                "UPDATE observations SET status='split', "
                "split_state='split', valid_until=? WHERE id=?",
                (self.now(), o["id"]))
            self.kg.db.commit()
            rec = {"observation": o["id"], "children": child_ids,
                   "claims": claims}
            split.append(rec)
            self.log("observation_split", rec)
        return split

    def _link_unlinked_pass(self):
        """G2: link unlinked active observations to entities they name.
        Deterministic identifier lane first (entity id suffix / name
        appears verbatim in the claim); that is the common explorer
        failure mode and needs no inference. Claims that refer to an
        entity only by description ("the old discount column") go
        through the fuzzy lane: embedding shortlist + judge verdict,
        cached like every other judge pair so repeat sweeps are free."""
        linked = []
        entities = self.kg.db.execute(
            "SELECT id,name FROM entities WHERE canonical_id IS NULL"
        ).fetchall()
        # Identifier lane runs over ALL active claims, not only
        # unlinked ones: a claim linked to the reader service but
        # naming the field verbatim must also link to the field, or
        # derivation never sees the reader claim and field-removal
        # work goes ready while still read (Local model full sim
        # 2026-12-29: legacy_user_id ready, billing still reading).
        # Only distinctive identifiers (underscore/hyphen) qualify
        # for this widening; generic names stay unlinked-lane only.
        existing = {}
        for r in self.kg.db.execute(
                "SELECT src_id,dst_id FROM edges WHERE "
                "src_kind='observation' AND type='about'"):
            existing.setdefault(r[0], set()).add(r[1])
        for o in self.kg.db.execute(
                "SELECT id,text,author FROM observations "
                "WHERE status='active'").fetchall():
            text = o["text"].lower()
            already = existing.get(o["id"], set())
            for e in entities:
                if e["id"] in already:
                    continue
                suffix = e["id"].split(":", 1)[-1].lower()
                ident = suffix.split(".")[-1]
                if not ident or len(ident) < 4 or ident not in text:
                    continue
                if already and "_" not in ident and "-" not in ident:
                    continue
                if self.kg.add_edge(
                        "observation", o["id"], "entity", e["id"],
                        "about", "sweep:linking", 0.9,
                        {"how": "identifier match",
                         "identifier": ident, "run": self.run_id},
                        valid_from=self.today):
                    linked.append({"observation": o["id"],
                                   "entity": e["id"],
                                   "identifier": ident})
                    self.log("observation_linked", linked[-1])
                if not already:
                    break
        # Fuzzy lane (G2, 2026-12-29): still-unlinked claims get an
        # embedding shortlist of candidate entities and a judge
        # verdict per candidate. Link only the best confident match;
        # a wrong link partitions dedup wrongly, so no_link is the
        # safe default and the decoy case must stay unlinked.
        import numpy as np

        ent_rows = self.kg.db.execute(
            "SELECT id,kind,name,description,embedding FROM entities "
            "WHERE canonical_id IS NULL AND embedding IS NOT NULL"
        ).fetchall()
        if ent_rows:
            ent_mat = np.stack([blob_to_vec(r["embedding"])
                                for r in ent_rows])
            for o in self.kg.db.execute(
                    "SELECT id,text,embedding FROM observations "
                    "WHERE status='active' AND embedding IS NOT NULL "
                    "AND id NOT IN (SELECT src_id FROM edges "
                    "WHERE type='about' AND src_kind='observation')"
                    ).fetchall():
                sims = ent_mat @ blob_to_vec(o["embedding"])
                order = [int(i) for i in sims.argsort()[::-1][:3]
                         if float(sims[i]) >= 0.25]
                best = None
                for i in order:
                    e = ent_rows[i]
                    v = self.judge_pair(
                        "entity_link", o["id"], e["id"], o["text"],
                        f"{e['kind']}: {e['name']}. {e['description']}")
                    if (v["verdict"] == "link"
                            and v["confidence"] >= 0.6
                            and (best is None
                                 or v["confidence"] > best[0])):
                        best = (v["confidence"], e["id"],
                                round(float(sims[i]), 3),
                                v.get("reason", ""))
                    if v.get("pending"):
                        break
                    # Economics: candidates are similarity-ordered;
                    # a confident link on the top candidate makes
                    # judging the runners-up pure waste.
                    if best and best[0] >= 0.85:
                        break
                if best:
                    conf, eid, sim, reason = best
                    if self.kg.add_edge(
                            "observation", o["id"], "entity", eid,
                            "about", "sweep:linking-fuzzy", conf,
                            {"how": "fuzzy judge link",
                             "similarity": sim, "reason": reason,
                             "run": self.run_id},
                            valid_from=self.today):
                        linked.append({"observation": o["id"],
                                       "entity": eid, "how": "fuzzy",
                                       "similarity": sim,
                                       "confidence": conf})
                        self.log("observation_linked_fuzzy", linked[-1])
        return linked

    def _expire_claims(self):
        """Stale claim leases return work to ready (G5)."""
        expired = []
        for w in self.kg.db.execute(
                "SELECT id,claimer,claim_expires_at FROM work_items "
                "WHERE status='claimed' AND claim_expires_at IS NOT NULL "
                "AND claim_expires_at<=?", (self.now(),)).fetchall():
            self.kg.db.execute(
                "UPDATE work_items SET status='ready', claimer=NULL, "
                "claimed_at=NULL, claim_expires_at=NULL, updated_at=? "
                "WHERE id=?", (self.now(), w["id"]))
            self.kg.db.commit()
            expired.append({"work_item": w["id"],
                            "previous_claimer": w["claimer"],
                            "expired_at": w["claim_expires_at"]})
            self.log("claim_expired", expired[-1])
        return expired

    def _observation_pass(self):
        # Active claims only: duplicate/invalidated/stale/superseded
        # observations are history. Judging them against new claims
        # merges across epoch boundaries (Day-60 reintroduction into
        # the Day-1 canonical) and wastes inference.
        rows = [(r["id"], f"[observed {(r['created_at'] or '')[:10]}] "
                 + r["text"], r["embedding"])
                for r in self.kg.db.execute(
                    "SELECT id,text,embedding,created_at,parent_id "
                    "FROM observations "
                    "WHERE status='active' ORDER BY id")]
        text_of = {r[0]: r[1] for r in rows}
        parent_of = {r["id"]: r["parent_id"] for r in self.kg.db.execute(
            "SELECT id,parent_id FROM observations")}
        pairs, neighbors = self.shortlist_pairs(rows, self.floor)
        # Sibling claims split from one bundled observation are
        # coherent by construction (one author, one source): never
        # judge them against each other. Local model 2026-12-29: the
        # day-60 bundle's "deprecated again" child was judged to
        # contradict its own "reintroduced" sibling, and the
        # resulting contradiction precondition blocked the fresh
        # removal work past its migration (days 75/80).
        pairs = {(a, b, s) for a, b, s in pairs
                 if not (parent_of.get(a)
                         and parent_of.get(a) == parent_of.get(b))}
        # Entity links partition dedup (design rule, enforced
        # 2026-12-29): claims about disjoint canonical entities are
        # never duplicates or contradictions of each other, however
        # templated their wording ("X is deprecated, superseded by Y"
        # for two different fields merged under the stub judge and
        # silently ate the second field's derivation). Unlinked
        # claims still pair against everything.
        about = {}
        for r in self.kg.db.execute(
                "SELECT src_id,dst_id FROM edges WHERE "
                "src_kind='observation' AND type='about' "
                "AND dst_kind='entity'"):
            about.setdefault(r[0], set()).add(
                self.kg.canonical_entity_id(r[1]))
        pairs = {(a, b, s) for a, b, s in pairs
                 if not about.get(a) or not about.get(b)
                 or about[a] & about[b]}
        # Highest similarity first (economics): duplicate merges
        # happen early, and pairs touching a claim that merged or
        # was superseded earlier in this pass are then skipped
        # without a judge call — the canonical claim's pairs carry
        # the same information. The old lexicographic order paid
        # for every pair in the precomputed shortlist.
        for a, b, sim in sorted(pairs, key=lambda p: (-p[2], p[0], p[1])):
            statuses = {r[0]: r[1] for r in self.kg.db.execute(
                "SELECT id,status FROM observations WHERE id IN (?,?)",
                (a, b))}
            if statuses.get(a) != "active" or statuses.get(b) != "active":
                self.skipped_inactive_pairs += 1
                continue
            v = self.judge_pair("observation", a, b, text_of[a], text_of[b])
            verdict, conf = v["verdict"], v["confidence"]
            if verdict == "duplicate" and (
                    self._is_normative(text_of[a])
                    != self._is_normative(text_of[b])):
                # A keep/do-not-remove recommendation is never a
                # duplicate of a factual claim, however similar the
                # wording: merging it away silently deletes the
                # normative position (Local model 2026-12-29: day-12
                # "Do not remove..., billing audit still reads it"
                # merged into the factual billing-reads claim).
                verdict = "related"
            if verdict == "duplicate":
                # Canonical = earlier observation (by created_at, then id).
                ca = self.kg.db.execute(
                    "SELECT created_at FROM observations WHERE id=?", (a,)).fetchone()[0]
                cb = self.kg.db.execute(
                    "SELECT created_at FROM observations WHERE id=?", (b,)).fetchone()[0]
                canon, dup = (a, b) if (ca, a) <= (cb, b) else (b, a)
                if self.kg.add_edge("observation", dup, "observation", canon,
                                    "duplicates", f"sweep:{self.judge.name}", conf,
                                    {"similarity": round(sim, 3), "run": self.run_id},
                                    valid_from=self.today):
                    self.kg.db.execute(
                        "UPDATE observations SET canonical_id=?, "
                        "status='duplicate', valid_until=? "
                        "WHERE id=? AND canonical_id IS NULL",
                        (canon, self.today, dup))
                    self.kg.db.commit()
                    self.log("duplicate_merged", {"duplicate": dup, "canonical": canon,
                                                  "similarity": round(sim, 3),
                                                  "confidence": conf})
            elif verdict == "contradicts" and self._temporal_supersession(a, b):
                pass  # world changed; earlier claim superseded, no block
            elif verdict == "contradicts":
                blocks_work = bool(v.get("blocks_work", True))
                if self.kg.add_edge("observation", a, "observation", b,
                                    "contradicts", f"sweep:{self.judge.name}", conf,
                                    {"similarity": round(sim, 3), "run": self.run_id,
                                     "blocks_work": blocks_work,
                                     "reason": v.get("reason", "")},
                                    valid_from=self.today):
                    self.log("contradiction_flagged", {"a": a, "b": b,
                                                       "similarity": round(sim, 3),
                                                       "confidence": conf,
                                                       "blocks_work": blocks_work})
            elif verdict == "related":
                self.kg.add_edge("observation", a, "observation", b, "related",
                                 f"sweep:{self.judge.name}", conf,
                                 {"similarity": round(sim, 3), "run": self.run_id},
                                    valid_from=self.today)
        return {"pairs": len(pairs), "neighbors": neighbors}

    _STATE_CHANGE = ("migrated", "zero readers", "no longer reads",
                     "reintroduced", "no longer exists", "removed",
                     "reads again", "back to")
    _NORMATIVE = ("keep", "do not remove", "must not", "indefinitely",
                  "should not", "not be removed", "never remove")

    @classmethod
    def _is_normative(cls, text):
        t = text.lower()
        return any(m in t for m in cls._NORMATIVE)

    def _temporal_supersession(self, a, b) -> bool:
        """A later state-change claim superseding an earlier state
        description is temporal progression, not contradiction
        (Local model 90-day run: "billing still reads" vs "billing
        migrated" judged contradicts and blocked cleanup forever).
        Normative claims (keep/do-not-remove) are never superseded
        this way; those need explicit resolution."""
        rows = {}
        for oid in (a, b):
            r = self.kg.db.execute(
                "SELECT text,created_at FROM observations WHERE id=?",
                (oid,)).fetchone()
            rows[oid] = (r["text"].lower(), (r["created_at"] or "")[:10])
        (ta, da), (tb, db) = rows[a], rows[b]
        if da == db:
            return False
        earlier, later = (a, b) if da < db else (b, a)
        etext, ltext = rows[earlier][0], rows[later][0]
        if any(m in etext for m in self._NORMATIVE):
            return False
        # A normative later claim ("should not be removed") is a
        # recommendation, not a state change — its "removed" must
        # not supersede the removal claim it opposes (2026-12-29
        # G4 sim: claim-level contradicts verdict swallowed here).
        if any(m in ltext for m in self._NORMATIVE) or \
                "not be removed" in ltext:
            return False
        if not any(m in ltext for m in self._STATE_CHANGE):
            return False
        self.kg.db.execute(
            "UPDATE observations SET status='superseded', valid_until=? "
            "WHERE id=? AND status='active'", (self.today, earlier))
        self.kg.db.commit()
        self.log("temporal_supersession",
                 {"superseded": earlier, "by": later})
        return True

    def _entity_pass(self):
        rows = [(r["id"], f"{r['id']} ({r['kind']}): {r['name']}. {r['description']}", r["embedding"])
                for r in self.kg.db.execute(
                    "SELECT id,kind,name,description,embedding FROM entities "
                    "WHERE canonical_id IS NULL ORDER BY id")]
        text_of = {r[0]: r[1] for r in rows}
        pairs, _ = self.shortlist_pairs(rows, self.entity_floor)
        for a, b, sim in sorted(pairs, key=lambda p: (-p[2], p[0], p[1])):
            if any(r[0] for r in self.kg.db.execute(
                    "SELECT canonical_id FROM entities WHERE id IN (?,?)",
                    (a, b))):
                self.skipped_inactive_pairs += 1
                continue
            # Never merge two structured-sync entities with canonical IDs:
            # identity there is authoritative, not fuzzy.
            srcs = {r[0]: r[1] for r in self.kg.db.execute(
                "SELECT id,source FROM entities WHERE id IN (?,?)", (a, b))}
            if all(s and s.startswith("structured-sync") for s in srcs.values()):
                continue
            v = self.judge_pair("entity", a, b, text_of[a], text_of[b])
            if v["verdict"] in ("duplicate", "same_as"):  # same_as = legacy cache
                ea = dict(self.kg.db.execute(
                    "SELECT * FROM entities WHERE id=?", (a,)).fetchone())
                eb = dict(self.kg.db.execute(
                    "SELECT * FROM entities WHERE id=?", (b,)).fetchone())
                if not _entity_alias_plausible(ea, eb):
                    self.log("entity_merge_rejected_distinct_ids",
                             {"a": a, "b": b,
                              "similarity": round(sim, 3),
                              "confidence": v["confidence"],
                              "reason": "distinct exact identifiers "
                                        "without rename/alias evidence"})
                    continue
                # Canonical = current identity, not oldest identity.
                # External trial merged Vector3d into pre-rename
                # Vector3D and getCoordinateByName into the misspelling,
                # then the miner proposed the already-done rename as
                # new work. Prefer structured source, then latest
                # active evidence, then more active observations/work,
                # then non-historical description.
                def rank(eid):
                    r = self.kg.db.execute(
                        "SELECT source,description FROM entities WHERE id=?",
                        (eid,)).fetchone()
                    latest = self.kg.db.execute(
                        "SELECT MAX(o.created_at) FROM observations o "
                        "JOIN edges e ON e.src_kind='observation' "
                        "AND e.src_id=o.id AND e.type='about' "
                        "AND e.dst_id=? WHERE o.status='active'",
                        (eid,)).fetchone()[0] or ""
                    nobs = self.kg.db.execute(
                        "SELECT COUNT(*) FROM observations o "
                        "JOIN edges e ON e.src_kind='observation' "
                        "AND e.src_id=o.id AND e.type='about' "
                        "AND e.dst_id=? WHERE o.status='active'",
                        (eid,)).fetchone()[0]
                    nwork = self.kg.db.execute(
                        "SELECT COUNT(*) FROM work_items WHERE entity_id=? "
                        "AND status IN ('proposed','ready','blocked','claimed')",
                        (eid,)).fetchone()[0]
                    desc = (r[1] or "").lower()
                    historical = any(w in desc for w in
                                     ("pre-rename", "historical",
                                      "formerly", "old name"))
                    current_rename = any(w in desc for w in
                                         ("after rename", "renamed to",
                                          "current name", "new name"))
                    # Explicit current/historical identity evidence
                    # outranks raw observation volume: the old
                    # misspelled method had more same-day explorer
                    # observations than its renamed replacement and
                    # incorrectly remained canonical.
                    identity = 2 if current_rename else (0 if historical else 1)
                    return (1 if (r[0] or "").startswith("structured") else 0,
                            identity, latest, nobs + nwork)

                canon, dup = sorted((a, b), key=rank, reverse=True)
                if self.kg.add_edge("entity", dup, "entity", canon, "duplicates",
                                    f"sweep:{self.judge.name}", v["confidence"],
                                    {"similarity": round(sim, 3), "run": self.run_id},
                                    valid_from=self.today):
                    self.kg.db.execute(
                        "UPDATE entities SET canonical_id=? WHERE id=? AND canonical_id IS NULL",
                        (canon, dup))
                    self.kg.db.commit()
                    self.log("entity_duplicate_merged", {"duplicate": dup, "canonical": canon,
                                                "similarity": round(sim, 3),
                                                "confidence": v["confidence"]})
        return {"pairs": len(pairs)}

    def _work_dedup_pass(self):
        """Work-dedup lane (cure; miner checks are prevention). Exact
        identity-key collisions merge deterministically; remaining
        open-work pairs are shortlisted by embedding and judged
        duplicate / depends_on / related / unrelated."""
        merged = []
        ph = ",".join("?" * len(self.kg.OPEN_WORK_STATUSES))
        def open_work():
            return [dict(r) for r in self.kg.db.execute(
                f"SELECT * FROM work_items WHERE status IN ({ph}) "
                "ORDER BY created_at,id", self.kg.OPEN_WORK_STATUSES)]
        # Exact-key collisions first.
        by_key = {}
        for w in open_work():
            key = self.kg.work_identity_key(
                w["type"], w["entity_id"], w["title"],
                generation=w["generation"] if "generation" in w else 1)
            if key:
                by_key.setdefault(key, []).append(w)
        exact_pairs = set()
        for key, group in by_key.items():
            if len(group) < 2:
                continue
            group.sort(key=self.kg.work_canonical_rank)
            canon = group[0]
            for loser in group[1:]:
                exact_pairs.add(tuple(sorted((canon["id"], loser["id"]))))
                res = self.kg.merge_work_items(
                    canon["id"], loser["id"], f"sweep:{self.judge.name}",
                    reason=f"exact identity key {key}")
                if res["merged"]:
                    merged.append({"duplicate": loser["id"],
                                   "canonical": canon["id"],
                                   "how": "exact", "key": list(key)})
                    self.log("work_duplicate_merged", merged[-1])
        # Fuzzy pairs over remaining open work.
        rows = [(w["id"], f"{w['type']}: {w['title']}. {w['description']}",
                 w["embedding"]) for w in open_work() if w["embedding"]]
        text_of = {r[0]: r[1] for r in rows}
        pairs, _ = self.shortlist_pairs(rows, self.floor)
        judged = 0
        for a, b, sim in sorted(pairs, key=lambda p: (-p[2], p[0], p[1])):
            if (a, b) in exact_pairs:
                continue
            wa = self.kg.db.execute("SELECT * FROM work_items WHERE id=?",
                                    (a,)).fetchone()
            wb = self.kg.db.execute("SELECT * FROM work_items WHERE id=?",
                                    (b,)).fetchone()
            if (not wa or not wb
                    or wa["status"] not in self.kg.OPEN_WORK_STATUSES
                    or wb["status"] not in self.kg.OPEN_WORK_STATUSES):
                continue
            # Different canonical target entities: never fuzzy-merge
            # (see propose_work_deduped). Exact-key lane already ran.
            if (wa["entity_id"] and wb["entity_id"] and
                    self.kg.canonical_entity_id(wa["entity_id"]) !=
                    self.kg.canonical_entity_id(wb["entity_id"])):
                continue
            if int(wa["generation"] or 1) != int(wb["generation"] or 1):
                continue
            judged += 1
            v = self.judge_pair("work_item", a, b, text_of[a], text_of[b])
            if v["verdict"] == "duplicate":
                canon, loser = sorted((dict(wa), dict(wb)),
                                      key=self.kg.work_canonical_rank)
                res = self.kg.merge_work_items(
                    canon["id"], loser["id"], f"sweep:{self.judge.name}",
                    reason=v.get("reason", "judge: duplicate"),
                    confidence=v["confidence"])
                if res["merged"]:
                    merged.append({"duplicate": loser["id"],
                                   "canonical": canon["id"], "how": "fuzzy",
                                   "similarity": round(sim, 3),
                                   "confidence": v["confidence"]})
                    self.log("work_duplicate_merged", merged[-1])
            elif v["verdict"] == "depends_on":
                # a cannot start until b is done (judge prompt order).
                if self.kg.add_edge("work_item", a, "work_item", b,
                                    "depends_on", f"sweep:{self.judge.name}",
                                    v["confidence"],
                                    {"similarity": round(sim, 3),
                                     "run": self.run_id},
                                    valid_from=self.today):
                    pre = json.loads(wa["preconditions"] or "[]")
                    if not any(p.get("kind") == "depends_on"
                               and p.get("work_item") == b for p in pre):
                        pre.append({"kind": "depends_on", "work_item": b,
                                    "rule": "judge: blocking relationship"})
                        self.kg.db.execute(
                            "UPDATE work_items SET preconditions=?, "
                            "status='blocked' WHERE id=? AND status!='claimed'",
                            (json.dumps(pre), a))
                        self.kg.db.commit()
                    self.log("work_depends_on", {"work_item": a,
                                                 "depends_on": b,
                                                 "confidence": v["confidence"]})
            elif v["verdict"] == "related":
                self.kg.add_edge("work_item", a, "work_item", b, "related",
                                 f"sweep:{self.judge.name}", v["confidence"],
                                 {"similarity": round(sim, 3),
                                  "run": self.run_id},
                                 valid_from=self.today)
        return {"pairs": len(exact_pairs) + judged, "merged": merged}

    def _derive_work(self):
        """Rules that derive work items from entities + canonical observations.
        PoC rules:
          R1 deprecated-field: canonical observation about a field entity
             saying deprecated + removable-after-condition -> propose
             field-removal work, born blocked on that condition.
        (Knob removal work comes from structured sync, not derivation.)"""
        derived = []
        obs = self.kg.db.execute(
            "SELECT o.id,o.text FROM observations o WHERE o.status='active'").fetchall()
        for o in obs:
            text = o["text"].lower()
            if "deprecat" not in text:
                continue
            # Negation guard (2026-12-25 sim): "explicitly not
            # deprecated" is evidence FOR keeping the field; keyword
            # matching alone derived removal work for the trap field
            # legacy_region_code. Skip when every deprecation mention
            # is negated.
            mentions = [m.start() for m in re.finditer(r"deprecat", text)]
            if all(re.search(r"\b(not|never|isn't|isnt|aren't|no)\b[^.]{0,30}$",
                             text[max(0, i - 40):i]) for i in mentions):
                continue
            # A removal record ("removed X; the deprecated field no
            # longer exists") is not a deprecation claim about a
            # present field; deriving from it resurrects work in the
            # next generation.
            if any(p in text for p in ("no longer exists",
                                       "field was removed",
                                       "has been removed")):
                continue
            ents = self.kg.db.execute(
                "SELECT e.id,e.kind,e.name FROM edges ed JOIN entities e "
                "ON e.id=ed.dst_id WHERE ed.src_kind='observation' AND ed.src_id=? "
                "AND ed.type='about' AND e.kind='field'", (o["id"],)).fetchall()
            for e in ents:
                # Episode identity: generation 1 keeps the canonical
                # id; a reintroduced field (generation >= 2) derives a
                # fresh work item instead of colliding with the done
                # episode. Removed entities derive nothing (stale
                # claims were already suppressed in lifecycle pass).
                st = self.kg.entity_state(e["id"])
                if st["state"] == "removed":
                    continue
                wid = f"work:remove-{e['id'].split(':',1)[-1]}"
                if st["generation"] > 1:
                    wid = f"{wid}-g{st['generation']}"
                if self.kg.db.execute("SELECT id FROM work_items WHERE id=?",
                                       (wid,)).fetchone():
                    continue
                exact = self.kg.find_exact_work_duplicate(
                    "field-removal", e["id"],
                    f"Remove deprecated field {e['name']}")
                if exact:
                    self.kg._attach_justifications(
                        exact["id"], (o["id"],), "sweep:rule-R1")
                    continue
                # Extract the blocking condition heuristically for the PoC:
                # look for a service entity also linked from this observation.
                svc = self.kg.db.execute(
                    "SELECT e.id,e.name FROM edges ed JOIN entities e ON e.id=ed.dst_id "
                    "WHERE ed.src_kind='observation' AND ed.src_id=? AND ed.type='about' "
                    "AND e.kind='service'", (o["id"],)).fetchone()
                pre = []
                status = "proposed"
                # Reader evidence may live in a SEPARATE claim about
                # the field (claim splitting makes this the norm:
                # "deprecated" and "billing still reads it" are
                # siblings/neighbors, not one observation). Scan all
                # active claims about the field, not just this one
                # (Local model full sim 2026-12-29).
                reader_markers = ("still read", "still reads",
                                  "remaining reader", "only reader",
                                  "pending migration", "still keys",
                                  "still consumed")
                reader_elsewhere = any(
                    any(m in r[0].lower() for m in reader_markers)
                    for r in self.kg.db.execute(
                        "SELECT o2.text FROM observations o2 "
                        "JOIN edges ed ON ed.src_kind='observation' "
                        "AND ed.src_id=o2.id AND ed.type='about' "
                        "AND ed.dst_id=? WHERE o2.status='active'",
                        (e["id"],)))
                if not svc and (reader_elsewhere or any(
                        m in o["text"].lower()
                        for m in reader_markers)):
                    # Reader named in text but not linked as a service
                    # entity (full sim 2026-12-28: legacy_user_id work
                    # went ready while billing still read it).
                    pre = [{"kind": "observation_condition",
                            "condition": f"readers migrated off {e['name']}",
                            "entity_id": e["id"],
                            "satisfied_by_keywords": ["migrated",
                                                      "zero readers",
                                                      "no longer reads"]}]
                    status = "blocked"
                if svc:
                    pre = [{"kind": "observation_condition",
                            "condition": f"{svc['name']} migrated off {e['name']}",
                            "entity_id": svc["id"],
                            "satisfied_by_keywords": ["migrated", "zero readers",
                                                      "no longer reads"]}]
                    status = "blocked"
                self.kg.propose_work(
                    wid, "field-removal", f"Remove deprecated field {e['name']}",
                    entity_id=e["id"], created_by="sweep:rule-R1",
                    preconditions=pre, status=status, justified_by=(o["id"],))
                derived.append({"work_item": wid, "status": status,
                                "justified_by": o["id"]})
                self.log("work_derived", derived[-1])
        return derived

    def _block_contradicted_work(self):
        """Work justified by an observation under a live (unresolved)
        contradiction blocks until resolution: no agent claims work whose
        justification is actively disputed. Adds a contradiction
        precondition (idempotent) and forces status blocked."""
        blocked = []
        for w in self.kg.db.execute(
                "SELECT * FROM work_items WHERE status IN "
                "('proposed','ready','blocked')").fetchall():
            # A remove-vs-keep contradiction disputes removal, not
            # every work item that cites the disputed observations.
            # Miner justification attaches the entity's evidence set,
            # so blocking migrations/investigations froze the very
            # prerequisite work that could resolve the dispute
            # (full sim: nightly_export migration blocked by the
            # audit keep-claim). Removal work still blocks.
            if not (w["type"] or "").endswith("removal"):
                continue
            justifying = [r[0] for r in self.kg.db.execute(
                "SELECT src_id FROM edges WHERE type='justifies' "
                "AND dst_kind='work_item' AND dst_id=?", (w["id"],))]
            # Removal work on an entity whose removal is actively
            # disputed blocks too, even if structured sync created it
            # with no justifying observation (JK-2001 lesson).
            if w["entity_id"] and (w["type"] or "").endswith("removal"):
                for r in self.kg.db.execute(
                        "SELECT src_id FROM edges WHERE type='about' "
                        "AND dst_kind='entity' AND dst_id=?",
                        (self.kg.canonical_entity_id(w["entity_id"]),)):
                    if r[0] not in justifying:
                        justifying.append(r[0])
            pre = json.loads(w["preconditions"] or "[]")
            changed = False
            for obs in justifying:
                for e in self.kg.db.execute(
                        "SELECT src_id,dst_id,evidence FROM edges "
                        "WHERE type='contradicts' "
                        "AND valid_until IS NULL AND (src_id=? OR dst_id=?)",
                        (obs, obs)):
                    try:
                        evidence = json.loads(e["evidence"] or "{}")
                    except (ValueError, TypeError):
                        evidence = {}
                    if evidence.get("blocks_work") is False:
                        # Same defect/remedy, disputed derived detail:
                        # keep the dispute visible, do not freeze work.
                        continue
                    other = e["dst_id"] if e["src_id"] == obs else e["src_id"]
                    ost = self.kg.db.execute(
                        "SELECT status FROM observations WHERE id=?",
                        (other,)).fetchone()
                    if not ost or ost[0] != "active":
                        continue
                    if any(x.get("kind") == "contradiction"
                           and {x.get("observation"), x.get("with")}
                           == {obs, other} for x in pre):
                        continue
                    pre.append({"kind": "contradiction", "observation": obs,
                                "with": other,
                                "rule": "blocked until contradiction resolved"})
                    changed = True
                    blocked.append({"work_item": w["id"], "observation": obs,
                                    "contradicted_by": other})
                    self.log("work_blocked_contradiction", blocked[-1])
            # Textual normative dispute: an active keep/do-not-remove
            # claim about the target blocks removal work even when
            # the judge missed the contradicts edge (Local model attempt
            # 2: temporal prompt guidance suppressed remove-vs-keep).
            if w["entity_id"] and (w["type"] or "").endswith("removal"):
                for o in self.kg.db.execute(
                        "SELECT o.id,o.text FROM observations o "
                        "JOIN edges e ON e.src_kind='observation' "
                        "AND e.src_id=o.id AND e.type='about' "
                        "AND e.dst_id=? WHERE o.status='active'",
                        (self.kg.canonical_entity_id(w["entity_id"]),)):
                    t = o["text"].lower()
                    if not (("keep" in t or "do not remove" in t)
                            and "permanent" not in t):
                        continue
                    if any(x.get("kind") == "contradiction"
                           and x.get("with") == o["id"] for x in pre):
                        continue
                    pre.append({"kind": "contradiction",
                                "observation": None, "with": o["id"],
                                "textual": True,
                                "rule": "blocked until keep-claim resolved"})
                    changed = True
                    blocked.append({"work_item": w["id"],
                                    "observation": None,
                                    "contradicted_by": o["id"],
                                    "textual": True})
                    self.log("work_blocked_contradiction", blocked[-1])
            if changed:
                self.kg.db.execute(
                    "UPDATE work_items SET preconditions=?, status='blocked', "
                    "updated_at=? WHERE id=?",
                    (json.dumps(pre), self.now(), w["id"]))
                self.kg.db.commit()
        return blocked

    def _evaluate_preconditions(self):
        """Flip blocked -> ready when preconditions are satisfied:
        not_before date reached, depends_on work done, or an active
        observation satisfies an observation_condition (keyword match on
        observations about the condition entity, PoC-grade)."""
        transitions = []
        today_d = datetime.fromisoformat(self.today).date()
        for w in self.kg.db.execute(
                "SELECT * FROM work_items WHERE status IN ('blocked','proposed')").fetchall():
            pre = json.loads(w["preconditions"] or "[]")
            if not pre:
                if w["status"] == "proposed":
                    self.kg.set_work_status(w["id"], "ready")
                    transitions.append({"work_item": w["id"], "to": "ready",
                                        "why": "no preconditions"})
                continue
            satisfied, whys = True, []
            for p in pre:
                if p["kind"] == "contradiction":
                    live = self.kg.db.execute(
                        "SELECT id FROM edges WHERE type='contradicts' "
                        "AND valid_until IS NULL AND ((src_id=? AND dst_id=?) "
                        "OR (src_id=? AND dst_id=?))",
                        (p.get("observation"), p.get("with"),
                         p.get("with"), p.get("observation"))).fetchone()
                    inactive = any(
                        (self.kg.db.execute(
                            "SELECT status FROM observations WHERE id=?",
                            (oid,)).fetchone() or ["active"])[0] != "active"
                        for oid in (p.get("observation"), p.get("with")))
                    if (live and not inactive) or (
                            not p.get("observation")
                            and not p.get("textual")):
                        satisfied = False
                    elif p.get("textual"):
                        # Textual dispute (no edge): satisfied only
                        # when the removal claim is no longer active
                        # (resolved/superseded), not merely edgeless.
                        row = self.kg.db.execute(
                            "SELECT status FROM observations WHERE id=?",
                            (p.get("with"),)).fetchone()
                        if row and row[0] == "active":
                            satisfied = False
                        else:
                            whys.append("textual dispute resolved")
                    else:
                        whys.append("contradiction resolved")
                elif p["kind"] == "not_before":
                    if today_d >= datetime.fromisoformat(p["date"]).date():
                        whys.append(f"not_before {p['date']} reached")
                    else:
                        satisfied = False
                elif p["kind"] == "depends_on":
                    dep = self.kg.db.execute(
                        "SELECT status FROM work_items WHERE id=?",
                        (p["work_item"],)).fetchone()
                    if dep and dep["status"] == "done":
                        whys.append(f"dependency {p['work_item']} done")
                    else:
                        satisfied = False
                elif p["kind"] == "observation_condition":
                    kws = p.get("satisfied_by_keywords", [])
                    hit = None
                    justifying = {r[0] for r in self.kg.db.execute(
                        "SELECT src_id FROM edges WHERE type='justifies' "
                        "AND dst_id=?", (w["id"],))}
                    for o in self.kg.db.execute(
                            "SELECT id,text,created_at FROM observations "
                            "WHERE status='active'"):
                        # Evidence must postdate the work it unblocks
                        # and cannot be the claim that created it:
                        # "wait until billing has migrated" must not
                        # satisfy its own precondition (audit finding).
                        if o["id"] in justifying:
                            continue
                        if (o["created_at"] or "") < (w["created_at"] or ""):
                            continue
                        t = o["text"].lower()
                        if any(p in t for p in (
                                "must wait", "wait until", "once ",
                                "after billing migrates",
                                "removable after", "remove after")):
                            continue
                        if kws and any(k in t for k in kws):
                            # must be about the condition entity or the work entity
                            about = {r[0] for r in self.kg.db.execute(
                                "SELECT dst_id FROM edges WHERE src_kind='observation' "
                                "AND src_id=? AND type='about'", (o["id"],))}
                            if p.get("entity_id") in about or w["entity_id"] in about:
                                hit = o["id"]
                                break
                    if hit:
                        whys.append(f"condition satisfied by {hit}")
                        self.kg.add_edge("observation", hit, "work_item", w["id"],
                                         "affects", "sweep:preconditions", 1.0,
                                         {"effect": "unblocked",
                                          "reason": "observation condition satisfied"})
                    else:
                        satisfied = False
            if satisfied and w["status"] != "ready":
                self.kg.set_work_status(w["id"], "ready")
                transitions.append({"work_item": w["id"], "to": "ready",
                                    "why": "; ".join(whys)})
                self.log("work_ready", transitions[-1])
        return transitions

    def _abandon_superseded(self):
        """Abandon removal work when a permanent determination observation
        about the same entity supersedes the removal intent.

        Policy fix (JK-2001, 2026-12-24): abandon-on-permanent must NOT
        fire while a live contradicts edge involves the permanence
        observation or any active observation about the target entity.
        A disputed permanence claim is not a determination; the work
        stays blocked-on-contradiction until resolution, after which
        this rule may fire on the next sweep."""
        abandoned = []
        self.abandon_deferred = []
        for w in self.kg.db.execute(
                "SELECT * FROM work_items WHERE status IN "
                "('proposed','ready','blocked') AND type LIKE '%removal'").fetchall():
            if not w["entity_id"]:
                continue
            for o in self.kg.db.execute(
                    "SELECT o.id,o.text FROM observations o JOIN edges e "
                    "ON e.src_kind='observation' AND e.src_id=o.id AND e.type='about' "
                    "AND e.dst_id=? WHERE o.status='active'", (w["entity_id"],)):
                t = o["text"].lower()
                if "permanent" in t and ("do not remove" in t or "keep" in t
                                         or "kill switch" in t):
                    live = self.kg.db.execute(
                        "SELECT e.src_id,e.dst_id FROM edges e WHERE "
                        "e.type='contradicts' AND e.valid_until IS NULL AND "
                        "(e.src_id=? OR e.dst_id=? OR e.src_id IN "
                        "(SELECT src_id FROM edges WHERE type='about' "
                        "AND dst_id=?) OR e.dst_id IN "
                        "(SELECT src_id FROM edges WHERE type='about' "
                        "AND dst_id=?))",
                        (o["id"], o["id"], w["entity_id"],
                         w["entity_id"])).fetchall()
                    # Only count contradictions between active observations.
                    live = [e for e in live if all(
                        (self.kg.db.execute(
                            "SELECT status FROM observations WHERE id=?",
                            (x,)).fetchone() or [None])[0] == "active"
                        for x in (e["src_id"], e["dst_id"]))]
                    # Textual dispute guard (2026-12-25 sim): explorers
                    # bundled both sides into single observations, so
                    # the judge saw agreement ("related"), no
                    # contradicts edge existed, and abandon fired on a
                    # disputed permanence claim. A live removal
                    # assertion about the same entity is a dispute
                    # whether or not an edge records it.
                    removal_claims = [
                        r["id"] for r in self.kg.db.execute(
                            "SELECT o.id,o.text FROM observations o "
                            "JOIN edges e ON e.src_kind='observation' "
                            "AND e.src_id=o.id AND e.type='about' "
                            "AND e.dst_id=? WHERE o.status='active'",
                            (w["entity_id"],))
                        if any(p in r["text"].lower() for p in (
                            "should be removed", "ready to remove",
                            "ready for removal", "routine cleanup",
                            "no operational purpose"))]
                    if live or removal_claims:
                        deferral = {"work_item": w["id"],
                                    "permanence_observation": o["id"],
                                    "live_contradictions":
                                        [[e["src_id"], e["dst_id"]]
                                         for e in live],
                                    "removal_claims": removal_claims}
                        self.abandon_deferred.append(deferral)
                        pre = json.loads(w["preconditions"] or "[]")
                        if not any(p.get("kind") == "contradiction"
                                   for p in pre):
                            pre.append({"kind": "contradiction",
                                        "observation": o["id"],
                                        "with": (removal_claims or [o["id"]])[0],
                                        "textual": bool(removal_claims),
                                        "condition": "permanence disputed "
                                                     "by removal claim",
                                        "entity_id": w["entity_id"]})
                            self.kg.db.execute(
                                "UPDATE work_items SET preconditions=? "
                                "WHERE id=?", (json.dumps(pre), w["id"]))
                            self.kg.db.commit()
                            self.log("work_abandon_deferred_contradiction",
                                     deferral)
                        if w["status"] != "blocked":
                            self.kg.set_work_status(w["id"], "blocked")
                        break
                    self.kg.set_work_status(w["id"], "abandoned",
                                            resolution_obs_id=o["id"])
                    self.kg.add_edge("observation", o["id"], "work_item", w["id"],
                                     "affects", "sweep:permanent-determination", 1.0,
                                     {"effect": "abandoned",
                                      "reason": "permanent determination"})
                    abandoned.append({"work_item": w["id"], "because": o["id"]})
                    self.log("work_abandoned", abandoned[-1])
                    break
        return abandoned


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Knowledge graph PoC")
    ap.add_argument("--db", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                 "kg.db"))
    ap.add_argument("--model", default=DEFAULT_MODEL,
                    help="embedding model HF id, or 'hash' for the non-semantic test embedder")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add-entity")
    p.add_argument("id"); p.add_argument("kind"); p.add_argument("name")
    p.add_argument("--description", default="")

    p = sub.add_parser("observe")
    p.add_argument("id"); p.add_argument("text")
    p.add_argument("--author", default="agent"); p.add_argument("--about", default="")

    p = sub.add_parser("query-entity"); p.add_argument("id")
    p.add_argument("--as-of", default=None,
                   help="ISO date: show observations believed live then")
    p = sub.add_parser("search"); p.add_argument("text")
    p.add_argument("-k", type=int, default=10)
    p.add_argument("--kinds", default="observation,entity,work_item",
                   help="comma list; add 'edge' to search edge assertions")
    p = sub.add_parser("add-edge",
                       help="assert an edge: 6 core types are endpoint-"
                            "validated; any other type is descriptive")
    p.add_argument("src_kind"); p.add_argument("src_id")
    p.add_argument("type"); p.add_argument("dst_kind"); p.add_argument("dst_id")
    p.add_argument("--by", default="agent")
    p = sub.add_parser("resolve-contradiction")
    p.add_argument("--winner", required=True); p.add_argument("--loser", required=True)
    p.add_argument("--by", default="human"); p.add_argument("--at", default=None)
    p = sub.add_parser("query-text"); p.add_argument("text"); p.add_argument("-k", type=int, default=10)

    p = sub.add_parser("propose-work")
    p.add_argument("id"); p.add_argument("type"); p.add_argument("title")
    p.add_argument("--entity", default=None)
    p.add_argument("--description", default="")

    p = sub.add_parser("claim"); p.add_argument("id"); p.add_argument("--by", default="agent")
    p = sub.add_parser("complete"); p.add_argument("id")
    p.add_argument("--resolution-obs", default=None)
    p = sub.add_parser("abandon"); p.add_argument("id")
    p.add_argument("--because-obs", default=None)

    p = sub.add_parser("sync-flags")
    p.add_argument("--registry", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "flags.json"))
    p.add_argument("--today", default=datetime.now(timezone.utc).date().isoformat())

    p = sub.add_parser("sweep")
    p.add_argument("--judge", default="local", choices=["local", "stub"])
    p.add_argument("--top-k", type=int, default=6)
    p.add_argument("--floor", type=float, default=None)
    p.add_argument("--today", default=datetime.now(timezone.utc).date().isoformat())

    sub.add_parser("stats")
    p = sub.add_parser("export-ui")
    p.add_argument("--before", required=True); p.add_argument("--after", required=True)
    p.add_argument("--out", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "graph.html"))

    a = ap.parse_args(argv)
    kg = KG(a.db, get_embedder(a.model))

    if a.cmd == "add-entity":
        print(kg.add_entity(a.id, a.kind, a.name, a.description))
    elif a.cmd == "observe":
        about = [s for s in a.about.split(",") if s]
        print(json.dumps(kg.observe(a.id, a.text, a.author, about=about), indent=2))
    elif a.cmd == "query-entity":
        print(json.dumps(kg.query_entity(a.id, as_of=a.as_of), indent=2))
    elif a.cmd == "search":
        kinds = tuple(s for s in a.kinds.split(",") if s)
        print(json.dumps(kg.search(a.text, a.k, kinds=kinds), indent=2))
    elif a.cmd == "add-edge":
        created = kg.assert_edge(a.src_kind, a.src_id, a.dst_kind, a.dst_id,
                                 a.type, a.by)
        print(json.dumps({"created": created,
                          "type": normalize_edge_type(a.type),
                          "core": normalize_edge_type(a.type) in CORE_EDGES}))
    elif a.cmd == "resolve-contradiction":
        print(json.dumps(kg.resolve_contradiction(a.winner, a.loser,
                                                  resolved_by=a.by, at=a.at),
                         indent=2))
    elif a.cmd == "query-text":
        print(json.dumps(kg.query_text(a.text, a.k), indent=2))
    elif a.cmd == "propose-work":
        print(kg.propose_work(a.id, a.type, a.title, entity_id=a.entity,
                              created_by="cli", status="proposed",
                              description=a.description))
    elif a.cmd == "claim":
        kg.set_work_status(a.id, "claimed", claimer=a.by); print(f"claimed {a.id} by {a.by}")
    elif a.cmd == "complete":
        kg.set_work_status(a.id, "done", resolution_obs_id=a.resolution_obs)
        print(f"done {a.id}")
    elif a.cmd == "abandon":
        kg.set_work_status(a.id, "abandoned", resolution_obs_id=a.because_obs)
        print(f"abandoned {a.id}")
    elif a.cmd == "sync-flags":
        flags = json.load(open(a.registry))
        print(json.dumps(sync_flags(kg, flags, a.today), indent=2))
    elif a.cmd == "sweep":
        summary = Sweep(kg, get_judge(a.judge), top_k=a.top_k, floor=a.floor,
                        today=a.today).run()
        print(json.dumps(summary, indent=2, default=str))
    elif a.cmd == "stats":
        print(json.dumps(kg.stats(), indent=2))
    elif a.cmd == "export-ui":
        from ui import render_graph_html

        before = json.load(open(a.before)); after = json.load(open(a.after))
        open(a.out, "w").write(render_graph_html(before, after))
        print(f"wrote {a.out}")


if __name__ == "__main__":
    try:
        main()
    except ValueError as e:
        sys.exit(f"error: {e}")
