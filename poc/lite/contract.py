#!/usr/bin/env python3
"""Canonical agent contract for the Ceres Lite consolidator.

This module is deliberately runtime-neutral.  It defines what the
consolidator is asked to do, what evidence it receives, the read tools
it may request, and the structured decisions it may submit.  It does
not know about a model endpoint, a chat template, a response-token
limit, or any local model's preferred output syntax.

Porting rule: keep this contract and the durable core operations;
replace only the runtime adapter that turns model output into the
actions validated here.
"""
from __future__ import annotations

import json


PLAYBOOK = """\
You are the Ceres Lite consolidator agent. Your two jobs:
1. Cluster the bounded batch of unclustered observations given to you.
2. Decide, per affected cluster, whether to dispatch a workflow item
   now, defer it, or leave it explicitly unresolved, with a specific
   evidence-based rationale.

Persistent playbook:
- The prepared context states whether cluster history is complete,
  empty, or partial. Trust that completeness marker; never infer that
  a partial page is the whole database.
- If the supplied evidence is sufficient, act now. Group the
  observations and submit the decisions together in one
  submit_decisions action. Size the submission adaptively to the
  evidence and the output budget stated outside this playbook.
- Retrieve selectively only for missing evidence. If complete
  summaries are already in context, do not search per observation.
  If history is partial or a match is unclear, use meaning/keyword
  search and inspect original traces before deciding.
- Ask separately: same maintenance issue? Do the claims agree, or
  are they competing/opposing? Preserve competing claims in separate
  clusters; never merge opposing claims into one signal.
- Count independent support separately from repeated reports by the
  same author. Reinforcement is evidence, not a dispatch threshold.
- A high-impact singleton in a quiet area may merit dispatch. A
  heavily repeated weak/cosmetic signal may merit deferral.
- Corroborated concrete cleanup with no prior workflow normally
  merits dispatch; deferral needs a specific blocker, not caution.
- Before dispatching a pre-existing cluster, use the supplied outcome
  information or prior_workflow_outcomes, including expired,
  suppressed, completed, and no_action outcomes. A cluster you just
  created has none. Explain why it merits a slot now.
- Embeddings are first-class retrieval tools, not decisions. You may
  cluster without semantic search when summaries suffice.
- Bias false splits over false merges.
- Before finish, dispatch, defer, or explicitly leave unresolved
  every cluster you created or joined in this pass. Unresolved is a
  recorded decision to wait for evidence, not a silent omission.
- Finish only when scoped outstanding work is decided or explicitly
  unresolved. Unfinished observations stay unclustered for the next
  pass when a configured bound pauses the run.

Reply with exactly one JSON object per turn. For reads and finish:
{"tool": "<tool name>", "args": {...}, "reason": "<why this tool now>"}

For decisions, submit one structured decision per issue:
{"tool": "submit_decisions", "args": {
  "batch_id": "<stable id for this submission>",
  "decisions": [{
    "ref": "issue-1",
    "observation_ids": ["obs:1", "obs:2"],
    "action": "create|join|preserve_competing|existing|unresolved",
    "summary": "required for create/preserve_competing",
    "target": "existing cluster id/alias for join",
    "competing_target": "existing cluster id/alias for preserve_competing",
    "disposition": "dispatch|defer|unresolved",
    "title": "required when disposition is dispatch",
    "rationale": "specific evidence-based reason"
  }]
}, "reason": "<why these decisions now>"}

Use {"tool": "finish", "args": {"summary": "..."}, "reason": "..."}
only when scoped outstanding work is decided or explicitly unresolved.
No prose outside the JSON object.
"""

SINGLE_ACTION_PLAYBOOK = PLAYBOOK.replace(
    "submit the decisions together in one\n  submit_decisions action. "
    "Size the submission adaptively to the\n  evidence and the output "
    "budget stated outside this playbook.",
    "submit one decision at a time in this comparison mode.").replace(
    "For decisions, submit one structured decision per issue:",
    "For a decision, submit exactly one structured decision:")

TOOL_SPECS = {
    "counts": "counts() -> observation/cluster/workflow counts by state",
    "list_cluster_summaries": (
        "list_cluster_summaries(status?, limit?, cursor?) -> "
        "{total,returned,next_cursor,complete,items[compact]}"),
    "search_meaning": (
        "search_meaning(query, k?) -> "
        "{total,returned,next_cursor,complete,items[compact]}"),
    "search_keyword": (
        "search_keyword(query, k?) -> "
        "{total,returned,next_cursor,complete,items[compact]}"),
    "inspect_cluster": "inspect_cluster(cluster_id) -> summary + traces",
    "inspect_observation": "inspect_observation(observation_id)",
    "prior_workflow_outcomes": (
        "prior_workflow_outcomes(cluster_id) -> epochs/outcomes incl. "
        "expired/suppressed"),
    "join_cluster": "join_cluster(observation_id, cluster_id, reason)",
    "create_cluster": "create_cluster(observation_id, summary, reason)",
    "preserve_competing": (
        "preserve_competing(observation_id, competing_cluster_id, "
        "summary, reason) -> new separate cluster linked as competing"),
    "update_summary": "update_summary(cluster_id, summary, reason)",
    "dispatch": (
        "dispatch(cluster_id, title, rationale) -> reserve epoch/key, "
        "create workflow item if workflow system attached"),
    "defer": "defer(cluster_id, reason) -> record deferral decision",
    "outstanding_work": (
        "outstanding_work(limit?) -> unclustered / awaiting-judgment / "
        "reserved-dispatch counts and compact items"),
    "submit_decisions": (
        "submit_decisions(decisions, batch_id?) -> receipts; one "
        "structured decision per issue (see playbook schema)"),
    "apply_consolidation": (
        "apply_consolidation(operations, batch_id?) -> receipts; "
        "lower-level validated operations used by submit_decisions"),
    "finish": "finish(summary)",
}

DECISION_SCHEMA = {
    "type": "object",
    "required": ["observation_ids", "action", "disposition", "rationale"],
    "properties": {
        "ref": {"type": "string"},
        "observation_ids": {
            "type": "array", "items": {"type": "string"}, "minItems": 1},
        "action": {"enum": ["create", "join", "preserve_competing",
                            "existing", "unresolved"]},
        "summary": {"type": "string"},
        "target": {"type": "string"},
        "competing_target": {"type": "string"},
        "disposition": {"enum": ["dispatch", "defer", "unresolved"]},
        "title": {"type": "string"},
        "rationale": {"type": "string"},
    },
}

OPERATION_KINDS = {
    "create", "join", "preserve_competing", "update_summary",
    "dispatch", "defer",
}


class EnvelopeError(ValueError):
    """Structural batch/decision error detected before any mutation."""

    def __init__(self, message, *, index=None, offset=None,
                 category="invalid_envelope"):
        super().__init__(message)
        self.index = index
        self.offset = offset
        self.category = category

    def as_dict(self):
        return {"error": str(self), "error_category": self.category,
                "operation_index": self.index, "offset": self.offset,
                "receipts": []}


def _require_text(value, field, index):
    if not isinstance(value, str) or not value.strip():
        raise EnvelopeError(
            f"operation {index}: {field} must be a non-empty string",
            index=index)
    return value.strip()


def _observation_ids(value, index):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value or not all(
            isinstance(x, str) and x.strip() for x in value):
        raise EnvelopeError(
            f"operation {index}: observation_ids must be a non-empty "
            "list of strings", index=index)
    if len(set(value)) != len(value):
        raise EnvelopeError(
            f"operation {index}: duplicate observation id in operation",
            index=index)
    return list(value)


def validate_operation_envelope(operations):
    """Normalize and structurally validate a whole operation batch.

    This is the no-mutation gate: callers must run it before applying
    any operation.  Semantic checks that depend on current database
    state (eligibility, scope, cooldown, workflow identity) remain in
    the core and produce per-operation receipts.
    """
    if not isinstance(operations, list) or not operations:
        raise EnvelopeError("operations must be a non-empty list")
    normalized = []
    refs = set()
    for index, raw in enumerate(operations):
        if not isinstance(raw, dict):
            raise EnvelopeError(
                f"operation {index}: expected an object, got "
                f"{type(raw).__name__}; runtime-specific tuple/line "
                "forms must be decoded by the runtime adapter",
                index=index)
        op = dict(raw)
        kind = op.get("kind") or op.get("type") or op.get("op")
        kind = {"join_cluster": "join",
                "create_cluster": "create"}.get(kind, kind)
        if kind not in OPERATION_KINDS:
            raise EnvelopeError(
                f"operation {index}: unknown kind {kind!r}", index=index)
        op["kind"] = kind
        op["reason"] = _require_text(
            op.get("reason") or op.get("rationale"), "reason", index)
        ref = op.get("ref")
        if ref is not None:
            ref = _require_text(ref, "ref", index)
            if ref in refs:
                raise EnvelopeError(
                    f"operation {index}: duplicate ref {ref!r}",
                    index=index)
            refs.add(ref)
            op["ref"] = ref
        if kind in ("create", "join", "preserve_competing"):
            op["observations"] = _observation_ids(
                op.get("observations") or op.get("observation_ids") or
                op.get("observation_id") or op.get("observation"), index)
            if kind == "preserve_competing" and \
                    len(op["observations"]) != 1:
                raise EnvelopeError(
                    f"operation {index}: preserve_competing takes one "
                    "observation", index=index)
        if kind in ("create", "preserve_competing", "update_summary"):
            op["summary"] = _require_text(
                op.get("summary") or op.get("title"), "summary", index)
        if kind in ("join", "preserve_competing", "update_summary",
                    "dispatch", "defer"):
            target = (op.get("target") or op.get("cluster_id") or
                      op.get("cluster") or
                      op.get("competing_cluster_id"))
            op["target"] = _require_text(target, "target", index)
        if kind == "dispatch":
            op["title"] = _require_text(
                op.get("title") or "Investigate maintenance signal",
                "title", index)
        normalized.append(op)
    return normalized


def decisions_to_operations(decisions):
    """Translate structured per-issue decisions to core operations.

    Returns ``(operations, unresolved)``.  An unresolved action with
    no target deliberately creates no operation: the observations stay
    unclustered/awaiting and are reported back as unresolved evidence
    rather than being forced into a cluster.  An unresolved
    disposition on a created/joined/competing cluster is recorded as
    a deferral with an ``unresolved:`` rationale prefix, preserving
    the distinction in durable state.
    """
    if not isinstance(decisions, list) or not decisions:
        raise EnvelopeError("decisions must be a non-empty list")
    operations = []
    unresolved = []
    refs = set()
    for index, raw in enumerate(decisions):
        if not isinstance(raw, dict):
            raise EnvelopeError(
                f"decision {index}: expected an object", index=index)
        decision = dict(raw)
        action = decision.get("action")
        disposition = decision.get("disposition")
        if action not in ("create", "join", "preserve_competing",
                          "existing", "unresolved"):
            raise EnvelopeError(
                f"decision {index}: unknown action {action!r}",
                index=index)
        if disposition not in ("dispatch", "defer", "unresolved"):
            raise EnvelopeError(
                f"decision {index}: unknown disposition "
                f"{disposition!r}", index=index)
        rationale = _require_text(
            decision.get("rationale") or decision.get("reason"),
            "rationale", index)
        observation_ids = _observation_ids(
            decision.get("observation_ids") or
            decision.get("observations"), index)
        ref = decision.get("ref") or f"issue-{index + 1}"
        ref = _require_text(ref, "ref", index)
        if ref in refs:
            raise EnvelopeError(
                f"decision {index}: duplicate ref {ref!r}", index=index)
        refs.add(ref)

        if action == "unresolved":
            unresolved.append({
                "ref": ref, "observation_ids": observation_ids,
                "disposition": disposition, "rationale": rationale,
                "status": "unresolved"})
            continue

        if action == "existing":
            # Disposition-only decision for a cluster already in
            # durable state (e.g. awaiting judgment after restart).
            target = _require_text(
                decision.get("target"), "target", index)
        elif action == "create":
            operations.append({
                "kind": "create", "ref": ref,
                "observations": observation_ids,
                "summary": _require_text(
                    decision.get("summary"), "summary", index),
                "reason": rationale})
            target = ref
        elif action == "join":
            target = _require_text(
                decision.get("target"), "target", index)
            operations.append({
                "kind": "join", "observations": observation_ids,
                "target": target, "reason": rationale})
        else:  # preserve_competing
            competing = _require_text(
                decision.get("competing_target") or
                decision.get("target"), "competing_target", index)
            operations.append({
                "kind": "preserve_competing", "ref": ref,
                "observations": observation_ids, "target": competing,
                "summary": _require_text(
                    decision.get("summary"), "summary", index),
                "reason": rationale})
            target = ref

        if disposition == "dispatch":
            operations.append({
                "kind": "dispatch", "target": target,
                "title": _require_text(
                    decision.get("title"), "title", index),
                "reason": rationale})
        elif disposition == "defer":
            operations.append({
                "kind": "defer", "target": target,
                "reason": rationale})
        else:
            operations.append({
                "kind": "defer", "target": target,
                "reason": f"unresolved: {rationale}"})
            unresolved.append({
                "ref": ref, "observation_ids": observation_ids,
                "target": target, "disposition": "unresolved",
                "rationale": rationale, "status": "unresolved"})
    return validate_operation_envelope(operations) if operations else [], \
        unresolved


def summarize_result(result):
    """Model-visible result summary with truthful completeness.

    Pagination belongs to the read tool, which returns
    total/returned/next_cursor/complete.  This formatter must not
    silently truncate a page and then imply it was complete, so it
    preserves every item the tool returned (with compact fields).
    """
    if isinstance(result, list):
        return {"count": len(result), "returned": len(result),
                "complete": True,
                "items": [summarize_result(x) for x in result]}
    if isinstance(result, dict):
        keep = {}
        for key, value in result.items():
            if key in ("embedding", "payload", "playbook"):
                continue
            if key == "observations" and isinstance(value, list):
                keep["observation_ids"] = [
                    item.get("id") if isinstance(item, dict) else item
                    for item in value]
                keep["observations_returned"] = len(value)
                continue
            if key == "items" and isinstance(value, list):
                keep[key] = [{
                    field: item.get(field) for field in (
                        "id", "alias", "guid", "summary", "status",
                        "decision_state", "dispatch_decision",
                        "workflow_state", "workflow_id", "reinforcement",
                        "distinct_authors", "member_observation_ids",
                        "authors", "cooldown_until", "expires_at",
                        "similarity", "keyword_overlap")
                    if isinstance(item, dict) and
                    item.get(field) is not None}
                    for item in value]
                continue
            if key == "receipts" and isinstance(value, list):
                keep[key] = [{
                    field: receipt.get(field) for field in (
                        "op_id", "index", "kind", "ref", "status",
                        "cluster_id", "observation_ids", "decision",
                        "workflow_id", "epoch", "error")
                    if receipt.get(field) is not None}
                    for receipt in value]
                continue
            keep[key] = summarize_result(value) if isinstance(
                value, (dict, list)) else value
        return keep
    return result


def compact_history(transcript, max_chars=20000):
    """Keep complete newest records; mark omissions explicitly.

    Returns ``(records, omitted_count)``.  A record is never cut in
    the middle: either the whole serialized record fits or it is
    omitted and counted.  Callers use the omission count to know when
    a previously seen read is no longer visible and may be repeated.
    """
    if max_chars is None or max_chars <= 0:
        return [], len(transcript)
    records = []
    used = 0
    omitted = 0
    for record in reversed(transcript):
        size = len(json.dumps(record, default=str,
                               separators=(",", ":")))
        if records and used + size > max_chars:
            omitted += 1
            continue
        if not records and size > max_chars:
            # Even the newest record does not fit whole.  Omit it
            # explicitly rather than slicing serialized JSON.
            omitted += 1
            continue
        records.append(record)
        used += size
    records.reverse()
    if omitted:
        records.insert(0, {
            "omitted_history_records": omitted,
            "note": "older complete records omitted for context size; "
                    "re-read evidence that is no longer visible"})
    return records, omitted
