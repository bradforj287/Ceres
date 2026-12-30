#!/usr/bin/env python3
"""Removable runtime adapter for the Ceres Lite consolidator.

Everything model-runtime-specific lives here: endpoint, request
limits, sampling/effort settings, response decoding, native tool
calls, and stop metadata.  Supported model outputs are the
canonical structured JSON envelope and native tool calls decoded
into that envelope.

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
                 offset=None):
        super().__init__(message)
        self.category = category
        self.offset = offset

    def correction(self):
        if self.category == "length":
            return ("The previous response ended at the output limit "
                    "before a complete envelope was received. No "
                    "operations were applied. Submit a complete "
                    "structured envelope, splitting adaptively if "
                    "needed.")
        return ("The previous response was not a complete structured "
                f"envelope ({self.category}: {self}). No operations "
                "were applied. Reply with exactly one complete JSON "
                "object using the canonical contract.")


@dataclass
class ModelResponse:
    text: str
    diagnostics: dict = field(default_factory=dict)



def parse_model_action(raw):
    """Decode one model response into a canonical action dict."""
    if isinstance(raw, ModelResponse):
        raw = raw.text
    text = str(raw or "").strip()
    if not text:
        raise ModelOutputError("empty model response",
                               category="empty", offset=0)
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

    def __init__(self, *, base_url, model, api_key=None,
                 max_tokens=8000, reasoning_effort="low",
                 temperature=0, stop=None, tools=None,
                 tool_choice=None, response_format=None,
                 timeout_s=600, role="consolidator"):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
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
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {self.api_key}"}
                        if self.api_key else {})})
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

