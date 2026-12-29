"""Two-tier work generation (2026-12-24).

Tier 1 — triage ("dumb models flip a bit"): a cheap classifier pass
over every entity with live observations, setting a boolean
``worth_mining`` bit (stored in entity attrs + logged). Cheap,
high-recall, false positives allowed. Default classifier is keyword
heuristics; a local model boolean classifier can be plugged in.

Tier 2 — miner: a stronger agent reads only the flagged entities
with their full live observation set and proposes concrete work
items with justification edges and preconditions. Proposals only:
the miner never auto-creates ready work from the fuzzy lane; the
sweep evaluates preconditions and humans/agents claim. In the PoC
the miner is local model with a rich prompt; at work a small/cheap remote
model plugs into the same interface (``propose(entity, observations)
-> [proposal]``).
"""
import hashlib
import json
import re

try:
    from kg import ModelUnavailable
except ImportError:  # pragma: no cover - package-style import
    from .kg import ModelUnavailable

SIGNALS = ["deprecat", "dead code", "unused", "duplicat", "remove",
           "stale", "legacy", "kill switch", "migrat", "cleanup",
           "no longer", "obsolete", "copied", "incorrect", "always 1",
           "divides by zero", "divide by zero", "data race", "throws",
           "misspell", "commented out", "hardcoded", "never called",
           "no callers", "notimplemented", "internal jdk"]


def _non_negated_deprecated(text):
    mentions = [m.start() for m in re.finditer(r"deprecat", text)]
    return any(not re.search(
        r"\b(not|never|isn't|isnt|aren't|no)\b[^.]{0,30}$",
        text[max(0, i - 40):i]) for i in mentions)


def heuristic_triage(entity, observations):
    """Cheap bit-flip: any maintenance signal in live observations.
    Negated deprecation ("explicitly not deprecated") is not a signal:
    the trap field must not be flagged for mining on that alone."""
    text = " ".join(o["text"].lower() for o in observations)
    hits = [s for s in SIGNALS if s in text]
    if "deprecat" in hits and not _non_negated_deprecated(text):
        hits.remove("deprecat")
        # "legacy_*" in an identifier is not itself a maintenance
        # signal when the claim explicitly says not deprecated.
        if "legacy" in hits:
            hits.remove("legacy")
    # A live contradiction is always worth a stronger look.
    return {"worth_mining": bool(hits), "signals": hits,
            "classifier": "keyword-heuristic"}


class LocalModelTriage:
    """Dumb-model bit flip: one boolean question per entity."""
    name = "local-bitflip"

    def __init__(self, ask):
        self.ask = ask  # callable(prompt)->str

    def __call__(self, entity, observations):
        obs = "\n".join(
            f"- [{(o.get('created_at') or '')[:10]}] {o['text']}"
            for o in observations)
        raw = self.ask(
            "Does this entity likely need maintenance work (removal, "
            "migration, cleanup, deduplication)? Observations are "
            "dated; ignore claims superseded by later ones, and "
            "'not deprecated' / 'already removed' means no work. "
            "Answer ONLY yes or no.\n"
            f"Entity: {entity['id']} {entity['name']}\nObservations:\n{obs}",
            # Reasoning models spend tokens before answering; 10 was
            # too few and content came back empty (2026-12-25 sim).
            max_tokens=512)
        raw = (raw or "").strip()
        # Unparseable/empty answer: high-recall default, mine it.
        worth = not raw.lower().startswith("no")
        return {"worth_mining": worth,
                "signals": [], "classifier": self.name, "raw": raw[:50]}


def _obs_hash(obs):
    return hashlib.sha256(
        "|".join(sorted(o["id"] for o in obs)).encode()).hexdigest()[:16]


def triage(kg, classifier=heuristic_triage):
    """Flip the worth_mining bit on entities with live observations.
    Dirty tracking: an entity whose active observation set is
    unchanged since its last triage reuses the verdict with zero
    inference — no-change days should cost ~nothing (90-day sim
    economics). Removed entities are never worth mining."""
    results = []
    for e in kg.db.execute(
            "SELECT * FROM entities WHERE canonical_id IS NULL").fetchall():
        obs = [o for o in kg.observations_about(e["id"])
               if o["status"] == "active"]
        if not obs:
            continue
        attrs0 = json.loads(e["attrs"] or "{}")
        h = _obs_hash(obs)
        if attrs0.get("lifecycle_state") == "removed":
            verdict = {"worth_mining": False, "signals": [],
                       "classifier": "lifecycle:removed"}
        elif attrs0.get("triage_obs_hash") == h and "triage" in attrs0:
            results.append({"entity": e["id"], **attrs0["triage"],
                            "observations": len(obs), "cached": True})
            continue
        elif heuristic_triage(dict(e), obs)["worth_mining"]:
            # Signal-first economics (external trial): local model triage
            # said yes to 22/24 real entities, paying 24 calls to skip
            # 2. Deterministic maintenance signals are sufficient for
            # the cheap bit; reserve model triage for signal-free
            # entities where recall is actually in question.
            verdict = {"worth_mining": True,
                       "signals": heuristic_triage(dict(e), obs)["signals"],
                       "classifier": "signal-first"}
        else:
            try:
                verdict = classifier(dict(e), obs)
            except ModelUnavailable as exc:
                # G6: defer without touching the dirty hash or the
                # previous verdict — the entity is retried next
                # cycle, and the deferral is loud in the result.
                results.append({"entity": e["id"],
                                "action": "deferred_model_unavailable",
                                "worth_mining": attrs0.get(
                                    "worth_mining", False),
                                "observations": len(obs),
                                "skipped": f"model unavailable: {exc}"})
                continue
        attrs = json.loads(e["attrs"] or "{}")
        attrs["worth_mining"] = verdict["worth_mining"]
        attrs["triage"] = verdict
        attrs["triage_obs_hash"] = h
        kg.db.execute("UPDATE entities SET attrs=? WHERE id=?",
                      (json.dumps(attrs), e["id"]))
        kg.db.commit()
        results.append({"entity": e["id"], **verdict,
                        "observations": len(obs)})
    return results


class StubMiner:
    """Deterministic miner for tests/plumbing: keyword rules over the
    flagged entity's observations. Proves the interface, not quality."""
    name = "stub-miner (rules)"

    def propose(self, entity, observations):
        text = " ".join(o["text"].lower() for o in observations)
        out = []
        if (entity.get("kind") == "field"
                and _non_negated_deprecated(text)
                and "no longer exists" not in text):
            out.append({"type": "field-removal",
                        "title": f"Remove deprecated {entity['name']}",
                        "description": "Miner proposal from deprecated-field observations.",
                        "blocked_reason": "consuming service migration" if
                        ("still read" in text or "still reads" in text) else None})
        if "dead code" in text or "unused" in text or "nothing imports" in text:
            out.append({"type": "cleanup",
                        "title": f"Remove dead code {entity['name']}",
                        "description": "Miner proposal from dead-code observations.",
                        "blocked_reason": None})
        if "duplicat" in text or "copied" in text:
            out.append({"type": "cleanup",
                        "title": f"Deduplicate {entity['name']}",
                        "description": "Miner proposal from duplication observations.",
                        "blocked_reason": None})
        return out


class LocalModelMiner:
    """Stronger-agent miner (PoC: local model, rich prompt, full context).
    At work, swap `ask` for a small/cheap remote model behind this interface."""
    name = "local-miner"

    def __init__(self, ask):
        self.ask = ask

    def propose(self, entity, observations):
        obs = "\n".join(
            f"- [{o['id']} @ {(o.get('created_at') or '')[:10]}] "
            f"{o['text']}" for o in observations)
        raw = self.ask(
            "You are a maintenance miner for a knowledge graph. Below is "
            "one entity and all live observations about it. Propose "
            "concrete maintenance work items ONLY if the observations "
            "support them. Observations are dated: later claims "
            "supersede earlier ones; never propose removing something "
            "a later observation says was already removed, and never "
            "propose work from 'not deprecated' claims. Respect "
            "contradictions: if observations "
            "disagree about removing something, propose the work as "
            "blocked and say why. If they identify the same defect "
            "and remedy but disagree only on a derived detail or "
            "consequence, propose the shared remedy unblocked and "
            "note the discrepancy in its description. Do not "
            "generalize absence in assigned "
            "files to global dead code: if evidence is scoped ('in the "
            "assigned files'), propose investigation, not removal. "
            "Aliases listed for the entity are already-resolved renames; "
            "never propose renaming an alias to the canonical name. "
            "Propose at most 3 items, correctness first. "
            "Reply with ONLY a JSON array (possibly "
            "empty), each item: {\"type\": \"flag-removal|field-removal|"
            "cleanup|migration|investigation\", \"title\": \"...\", "
            "\"description\": \"one sentence\", \"blocked_reason\": "
            "null or \"why it cannot start yet\"}.\n"
            f"Entity: {entity['id']} ({entity['kind']}) {entity['name']}. "
            f"{entity['description']} Aliases: "
            f"{entity.get('aliases') or []}\nObservations:\n{obs}",
            max_tokens=900)
        m = re.search(r"\[.*\]", re.sub(r"```(?:json)?", "", raw or ""), re.S)
        if not m:
            # Unparseable is not "no work": raise as an output
            # failure so mine() defers (bounded) instead of marking
            # the entity mined and silently skipping it forever.
            raise ModelUnavailable("miner output unparseable",
                                   output_failure=True)
        try:
            items = json.loads(m.group(0))
        except Exception as exc:
            raise ModelUnavailable("miner output unparseable",
                                   output_failure=True) from exc
        return [i for i in items if isinstance(i, dict) and i.get("title")][:3]


def mine(kg, miner, judge=None):
    """Tier 2: propose work for triage-flagged entities only.
    Proposals land as proposed (or blocked with an observation
    condition); never ready directly from the fuzzy lane.

    Every proposal goes through work-item dedup first (prevention;
    the sweep's work-dedup lane is the cure): exact identity-key
    check (type + canonical entity) merges deterministically into
    existing open work, attaching the miner's evidence; otherwise
    hybrid search + judge merges fuzzy duplicates and links
    overlapping work. Merged proposals are reported with
    action=merged_exact/merged_fuzzy, not created."""
    proposals = []
    for e in kg.db.execute(
            "SELECT * FROM entities WHERE canonical_id IS NULL").fetchall():
        attrs = json.loads(e["attrs"] or "{}")
        if not attrs.get("worth_mining"):
            continue
        obs = [o for o in kg.observations_about(e["id"])
               if o["status"] == "active"]
        if not obs:
            continue
        # Dirty tracking: unchanged active observation set (same
        # generation) => zero miner inference this cycle. Open-work
        # status is deliberately excluded: proposed->ready flips
        # after every sweep made every entity look dirty and the
        # miner re-proposed the same work each cycle (external
        # trial: 22 miner calls to rediscover existing work).
        mine_hash = hashlib.sha256(
            (_obs_hash(obs) + "|g" +
             str(attrs.get("generation", 1))).encode()).hexdigest()[:16]
        if attrs.get("mined_hash") == mine_hash:
            proposals.append({"entity": e["id"],
                              "action": "skipped_unchanged",
                              "skipped": "unchanged since last mine"})
            continue
        # G6: the dirty hash is saved only AFTER mining succeeds.
        # The old code saved it before proposing, so a model outage
        # (or unparseable output) marked the entity mined and it was
        # silently skipped until its observations changed.
        try:
            entity = dict(e)
            entity["aliases"] = [r[0] for r in kg.db.execute(
                "SELECT id FROM entities WHERE canonical_id=?",
                (e["id"],))]
            raw_proposals = miner.propose(entity, obs)
        except ModelUnavailable as exc:
            if exc.output_failure:
                attempts = int(attrs.get("miner_output_attempts", 0)) + 1
                attrs["miner_output_attempts"] = attempts
                if attempts >= 2:
                    attrs["mined_hash"] = mine_hash
                    action = "deferred_output_failure_giving_up"
                else:
                    action = "deferred_output_failure"
                kg.db.execute("UPDATE entities SET attrs=? WHERE id=?",
                              (json.dumps(attrs), e["id"]))
                kg.db.commit()
            else:
                action = "deferred_model_unavailable"
            proposals.append({"entity": e["id"], "action": action,
                              "skipped": f"model unavailable: {exc}"})
            continue
        gen = int(attrs.get("generation", 1))
        deferred = False
        for p in raw_proposals:
            slug = re.sub(r"[^a-z0-9]+", "-", p["title"].lower()).strip("-")[:60]
            wid = f"work:mined-{slug}" + (f"-g{gen}" if gen > 1 else "")
            pre, status = [], "proposed"
            blocked_reason = str(p.get("blocked_reason") or "")
            if blocked_reason and not any(
                    w in blocked_reason.lower() for w in
                    ("contradict", "disagree", "disputed")):
                # A genuine external condition (migration, readers
                # reaching zero) can be satisfied by a later
                # observation. A contradiction cannot: translating it
                # into migration keywords created permanently blocked
                # work in the external trial. Material contradictions
                # are represented by contradicts edges and blocked by
                # the sweep; non-material disputes must not freeze
                # the shared remedy.
                pre = [{"kind": "observation_condition",
                        "condition": blocked_reason,
                        "entity_id": e["id"],
                        "satisfied_by_keywords": ["migrated", "zero readers",
                                                  "no longer reads",
                                                  "resolved"]}]
                status = "blocked"
            if kg.db.execute("SELECT id FROM work_items WHERE id=?",
                             (wid,)).fetchone():
                proposals.append({"work_item": wid, "entity": e["id"],
                                  "title": p["title"],
                                  "action": "already_exists",
                                  "skipped": "already exists"})
                continue
            # A removal record never justifies new removal work
            # (local model miner cited the day-20 resolution for the
            # day-60 reintroduction work).
            justified = tuple(o["id"] for o in obs
                              if "no longer exists" not in
                              o["text"].lower())
            res = kg.propose_work_deduped(
                wid, p.get("type", "cleanup"), p["title"],
                entity_id=e["id"], created_by=f"miner:{miner.name}",
                preconditions=pre, status=status,
                justified_by=justified,
                description=p.get("description", ""), judge=judge)
            if res.get("action") == "deferred_model_unavailable":
                deferred = True
            proposals.append({"entity": e["id"],
                              "blocked_reason": p.get("blocked_reason"),
                              **res})
        if not deferred:
            attrs["mined_hash"] = mine_hash
            attrs.pop("miner_output_attempts", None)
            kg.db.execute("UPDATE entities SET attrs=? WHERE id=?",
                          (json.dumps(attrs), e["id"]))
            kg.db.commit()
    return proposals
