#!/usr/bin/env python3
"""Removable runtime adapter for the Ceres Lite consolidator.

Everything model-runtime-specific lives here: endpoint, request
limits, sampling/effort settings, response decoding, native tool
calls, stop metadata, and the legacy line protocol that one local
model happened to emit more reliably than JSON in an earlier round.

The canonical contract (contract.py) and durable core (agentic.py /
core.py) do not depend on any of this.  To port Ceres Lite, replace
this adapter; do not change what consolidation means.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


class ModelOutputError(ValueError):
    """Parse failure with category/offset for retry + diagnostics."""

    def __init__(self, message, *, category="invalid_structure",
                 offset=None, line=None):
        super().__init__(message)
        self.category = category
        self.offset = offset
        self.line = line

    def correction(self):
        if self.category == "length":
            return ("The previous response ended at the output limit "
                    "before a complete envelope was received. No "
                    "operations were applied. Submit a complete "
                    "structured envelope, splitting adaptively if "
                    "needed.")
        if self.category == "legacy_line":
            return ("The previous legacy line batch was malformed"
                    + (f" at line {self.line}" if self.line else "")
                    + f": {self}. No operations were applied. "
                    "Prefer the canonical structured JSON envelope; "
                    "if using lines, every line must have its full "
                    "field count.")
        return ("The previous response was not a complete structured "
                f"envelope ({self.category}: {self}). No operations "
                "were applied. Reply with exactly one complete JSON "
                "object using the canonical contract.")


@dataclass
class ModelResponse:
    text: str
    diagnostics: dict = field(default_factory=dict)


def _legacy_line_action(lines):
    """Decode the legacy local-model line protocol.

    Retained only in this adapter, pending diagnosis evidence.  Every
    line is arity-validated here, before the core sees it, so a
    partial final line can never mutate state.
    """
    header = lines[0].split(maxsplit=1)
    batch_id = header[1] if len(header) > 1 else "batch"
    if len(lines) < 2:
        raise ModelOutputError(
            "empty legacy batch", category="legacy_line", line=1,
            offset=0)
    arity = {"create": 5, "join": 4, "preserve_competing": 5,
             "dispatch": 4, "defer": 3, "update_summary": 4}
    operations = []
    offset = len(lines[0]) + 1
    for line_number, line in enumerate(lines[1:], start=2):
        parts = [part.strip() for part in line.split("|")]
        kind = parts[0] if parts else ""
        if kind not in arity:
            raise ModelOutputError(
                f"unknown legacy operation {kind!r}",
                category="legacy_line", line=line_number, offset=offset)
        if len(parts) != arity[kind] or any(not p for p in parts):
            raise ModelOutputError(
                f"{kind} line has {len(parts)} fields, expected "
                f"{arity[kind]} complete fields",
                category="legacy_line", line=line_number, offset=offset)
        if kind == "create":
            operations.append({
                "kind": kind, "ref": parts[1],
                "observations": [x.strip() for x in parts[2].split(",")
                                 if x.strip()],
                "summary": parts[3], "reason": parts[4]})
        elif kind == "join":
            operations.append({
                "kind": kind, "observations": [parts[1]],
                "target": parts[2], "reason": parts[3]})
        elif kind == "preserve_competing":
            operations.append({
                "kind": kind, "observations": [parts[1]],
                "target": parts[2], "summary": parts[3],
                "reason": parts[4]})
        elif kind == "dispatch":
            operations.append({
                "kind": kind, "target": parts[1], "title": parts[2],
                "reason": parts[3]})
        elif kind == "defer":
            operations.append({
                "kind": kind, "target": parts[1], "reason": parts[2]})
        else:
            operations.append({
                "kind": kind, "target": parts[1], "summary": parts[2],
                "reason": parts[3]})
        offset += len(line) + 1
    return {"tool": "apply_consolidation",
            "args": {"batch_id": batch_id, "operations": operations},
            "reason": "legacy line batch (runtime adapter)"}


def parse_model_action(raw, *, allow_legacy_line=True):
    """Decode one model response into a canonical action dict."""
    if isinstance(raw, ModelResponse):
        raw = raw.text
    text = str(raw or "").strip()
    if not text:
        raise ModelOutputError("empty model response",
                               category="empty", offset=0)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # Some local responses prepend a prose sentence before the legacy
    # header.  That tolerance is an adapter accommodation, not part
    # of the canonical contract.
    for index, line in enumerate(lines):
        if line.startswith("apply_consolidation"):
            if not allow_legacy_line:
                raise ModelOutputError(
                    "legacy line protocol disabled for this runtime",
                    category="legacy_line", line=index + 1)
            return _legacy_line_action(lines[index:])
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise ModelOutputError(
            "no JSON object in response", category="invalid_structure",
            offset=0)
    try:
        action = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ModelOutputError(
            f"invalid JSON: {exc.msg}", category="invalid_structure",
            offset=start + exc.pos) from exc
    if not isinstance(action, dict) or not action.get("tool"):
        raise ModelOutputError(
            "JSON object missing tool", category="invalid_structure",
            offset=start)
    if not isinstance(action.get("args") or {}, dict):
        raise ModelOutputError(
            "tool args must be an object", category="invalid_structure",
            offset=start)
    return action


class OpenAICompatibleAdapter:
    """Callable model adapter with per-turn diagnostic capture.

    ``max_tokens`` is a client request setting owned by this adapter /
    experiment configuration.  It is not a Ceres Lite requirement and
    must never be encoded in the canonical playbook.
    """

    def __init__(self, *, base_url="http://127.0.0.1:8000/v1",
                 model="local-model", max_tokens=8000,
                 reasoning_effort="low", temperature=0, stop=None,
                 tools=None, tool_choice=None, response_format=None,
                 timeout_s=600, role="consolidator"):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort
        self.temperature = temperature
        self.stop = stop
        self.tools = tools
        self.tool_choice = tool_choice
        self.response_format = response_format
        self.timeout_s = timeout_s
        self.role = role
        self.calls = []

    def config(self):
        return {
            "adapter": "openai-compatible",
            "base_url": self.base_url,
            "requested_model": self.model,
            "requested_max_tokens": self.max_tokens,
            "reasoning_effort": self.reasoning_effort,
            "temperature": self.temperature,
            "stop": self.stop,
            "native_tools_requested": bool(self.tools),
            "response_format_requested": bool(self.response_format),
            "timeout_s": self.timeout_s,
        }

    def probe_serving_config(self):
        """Best-effort /models probe; unknowns stay explicit."""
        result = {**self.config(),
                  "checkpoint": "unknown", "quantization": "unknown",
                  "server": "unknown", "server_version": "unknown",
                  "startup_options": "unknown",
                  "context_capacity": "unknown",
                  "effective_generation_limit": "unknown",
                  "chat_template": "unknown",
                  "tool_json_modes": "unknown"}
        try:
            with urllib.request.urlopen(
                    self.base_url + "/models", timeout=10) as response:
                data = json.load(response)
            result["models_endpoint"] = data
            models = data.get("data") or []
            if models:
                result["served_model_id"] = models[0].get("id")
                result["context_capacity"] = (
                    models[0].get("context_length") or
                    models[0].get("max_model_len") or "unknown")
        except Exception as exc:  # probe failure is evidence, not fatal
            result["models_probe_error"] = f"{type(exc).__name__}: {exc}"
        return result

    def __call__(self, prompt, max_tokens=None):
        requested = int(max_tokens or self.max_tokens)
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "reasoning_effort": self.reasoning_effort,
            "temperature": self.temperature,
            "max_tokens": requested,
        }
        if self.stop is not None:
            body["stop"] = self.stop
        if self.tools is not None:
            body["tools"] = self.tools
        if self.tool_choice is not None:
            body["tool_choice"] = self.tool_choice
        if self.response_format is not None:
            body["response_format"] = self.response_format
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"})
        started = time.time()
        diagnostic = {
            "role": self.role,
            "prompt_sha256": hashlib.sha256(
                prompt.encode()).hexdigest(),
            "prompt_chars": len(prompt),
            "requested_max_tokens": requested,
            "effective_max_tokens": "unknown",
            "reasoning_effort": self.reasoning_effort,
            "temperature": self.temperature,
            "stop": self.stop,
        }
        try:
            with urllib.request.urlopen(
                    request, timeout=self.timeout_s) as response:
                diagnostic["http_status"] = response.status
                data = json.load(response)
        except urllib.error.HTTPError as exc:
            diagnostic.update(
                http_status=exc.code, finish_reason=None,
                error=f"HTTPError: {exc.reason}",
                latency_s=round(time.time() - started, 3))
            self.calls.append(diagnostic)
            raise
        except Exception as exc:
            diagnostic.update(
                http_status=None, finish_reason=None,
                error=f"{type(exc).__name__}: {exc}",
                latency_s=round(time.time() - started, 3))
            self.calls.append(diagnostic)
            raise
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        usage = data.get("usage") or {}
        reasoning_tokens = (
            usage.get("reasoning_tokens") or
            (usage.get("completion_tokens_details") or {}).get(
                "reasoning_tokens"))
        native_tool_calls = message.get("tool_calls") or []
        text = message.get("content") or ""
        if native_tool_calls:
            # Native tool calls take precedence over any accompanying
            # prose.  Decode the first into the canonical action
            # envelope; additional calls are recorded in diagnostics.
            # The contract is one action per turn.
            call = native_tool_calls[0]
            function = call.get("function") or {}
            try:
                args = json.loads(function.get("arguments") or "{}")
            except Exception:
                args = {"_unparsed_arguments":
                        function.get("arguments")}
            text = json.dumps({
                "tool": function.get("name"), "args": args,
                "reason": "native tool call (runtime adapter)"})
        diagnostic.update({
            "response_model": data.get("model"),
            "finish_reason": choice.get("finish_reason"),
            "stop_reason": choice.get("stop_reason"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "reasoning_tokens": reasoning_tokens,
            "latency_s": round(time.time() - started, 3),
            "response_chars": len(text),
            "has_text": bool(message.get("content")),
            "native_tool_call_count": len(native_tool_calls),
            "usage": usage,
        })
        self.calls.append(diagnostic)
        return ModelResponse(text=text, diagnostics=diagnostic)

    def totals(self):
        return {
            "calls": len(self.calls),
            "prompt_tokens": sum(c.get("prompt_tokens") or 0
                                 for c in self.calls),
            "completion_tokens": sum(c.get("completion_tokens") or 0
                                     for c in self.calls),
            "total_tokens": sum(
                (c.get("prompt_tokens") or 0) +
                (c.get("completion_tokens") or 0) for c in self.calls),
            "elapsed_s": round(sum(c.get("latency_s") or 0
                                   for c in self.calls), 3),
            "errors": sum(1 for c in self.calls if c.get("error")),
            "finish_reasons": [c.get("finish_reason")
                               for c in self.calls],
            "max_tokens_per_call": self.max_tokens,
        }
