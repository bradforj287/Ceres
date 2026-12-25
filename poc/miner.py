"""Two-tier work generation (2026-12-24).

Tier 1 — triage ("dumb models flip a bit"): a cheap classifier pass
over every entity with live observations, setting a boolean
``worth_mining`` bit (stored in entity attrs + logged). Cheap,
high-recall, false positives allowed. Default classifier is keyword
heuristics; a a local model boolean classifier can be plugged in.

Tier 2 — miner: a stronger agent reads only the flagged entities
with their full live observation set and proposes concrete work
items with justification edges and preconditions. Proposals only:
the miner never auto-creates ready work from the fuzzy lane; the
sweep evaluates preconditions and humans/agents claim. In the PoC
the miner is a local model with a rich prompt; in production a small/cheap remote model
model plugs into the same interface (``propose(entity, observations)
-> [proposal]``).
"""
import json
import re

SIGNALS = ["deprecat", "dead code", "unused", "duplicat", "remove",
           "stale", "legacy", "kill switch", "migrat", "cleanup",
           "no longer", "obsolete", "copied"]


def heuristic_triage(entity, observations):
    """Cheap bit-flip: any maintenance signal in live observations."""
    text = " ".join(o["text"].lower() for o in observations)
    hits = [s for s in SIGNALS if s in text]
    # A live contradiction is always worth a stronger look.
    return {"worth_mining": bool(hits), "signals": hits,
            "classifier": "keyword-heuristic"}


class LocalModelTriage:
    """Dumb-model bit flip: one boolean question per entity."""
    name = "local-model-bitflip"

    def __init__(self, ask):
        self.ask = ask  # callable(prompt)->str

    def __call__(self, entity, observations):
        obs = "\n".join(f"- {o['text']}" for o in observations)
        raw = self.ask(
            "Does this entity likely need maintenance work (removal, "
            "migration, cleanup, deduplication)? Answer ONLY yes or no.\n"
            f"Entity: {entity['id']} {entity['name']}\nObservations:\n{obs}",
            # Reasoning models spend tokens before answering; 10 was
            # too few and content came back empty (2026-12-25 sim).
            max_tokens=512)
        raw = (raw or "").strip()
        # Unparseable/empty answer: high-recall default, mine it.
        worth = not raw.lower().startswith("no")
        return {"worth_mining": worth,
                "signals": [], "classifier": self.name, "raw": raw[:50]}


def triage(kg, classifier=heuristic_triage):
    """Flip the worth_mining bit on every entity with live observations."""
    results = []
    for e in kg.db.execute(
            "SELECT * FROM entities WHERE canonical_id IS NULL").fetchall():
        obs = [o for o in kg.observations_about(e["id"])
               if o["status"] == "active"]
        if not obs:
            continue
        verdict = classifier(dict(e), obs)
        attrs = json.loads(e["attrs"] or "{}")
        attrs["worth_mining"] = verdict["worth_mining"]
        attrs["triage"] = verdict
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
        if "deprecat" in text:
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
    """Stronger-agent miner (PoC: a local model, rich prompt, full context).
    In production, swap `ask` for a small/cheap remote model behind this interface."""
    name = "local-model-miner"

    def __init__(self, ask):
        self.ask = ask

    def propose(self, entity, observations):
        obs = "\n".join(f"- [{o['id']}] {o['text']}" for o in observations)
        raw = self.ask(
            "You are a maintenance miner for a knowledge graph. Below is "
            "one entity and all live observations about it. Propose "
            "concrete maintenance work items ONLY if the observations "
            "support them. Respect contradictions: if observations "
            "disagree about removing something, propose the work as "
            "blocked and say why. Reply with ONLY a JSON array (possibly "
            "empty), each item: {\"type\": \"flag-removal|field-removal|"
            "cleanup|migration|investigation\", \"title\": \"...\", "
            "\"description\": \"one sentence\", \"blocked_reason\": "
            "null or \"why it cannot start yet\"}.\n"
            f"Entity: {entity['id']} ({entity['kind']}) {entity['name']}. "
            f"{entity['description']}\nObservations:\n{obs}",
            max_tokens=900)
        m = re.search(r"\[.*\]", re.sub(r"```(?:json)?", "", raw), re.S)
        if not m:
            return []
        try:
            items = json.loads(m.group(0))
        except Exception:
            return []
        return [i for i in items if isinstance(i, dict) and i.get("title")]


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
        for p in miner.propose(dict(e), obs):
            slug = re.sub(r"[^a-z0-9]+", "-", p["title"].lower()).strip("-")[:60]
            wid = f"work:mined-{slug}"
            pre, status = [], "proposed"
            if p.get("blocked_reason"):
                pre = [{"kind": "observation_condition",
                        "condition": str(p["blocked_reason"]),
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
            res = kg.propose_work_deduped(
                wid, p.get("type", "cleanup"), p["title"],
                entity_id=e["id"], created_by=f"miner:{miner.name}",
                preconditions=pre, status=status,
                justified_by=tuple(o["id"] for o in obs),
                description=p.get("description", ""), judge=judge)
            proposals.append({"entity": e["id"],
                              "blocked_reason": p.get("blocked_reason"),
                              **res})
    return proposals
