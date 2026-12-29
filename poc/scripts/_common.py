"""Shared plumbing for the numbered pipeline scripts."""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
sys.path.insert(0, POC)
os.environ.setdefault("HF_HOME", os.path.join(
    POC, "..", "constellation-lab", ".hf-cache"))

import kg as kgmod  # noqa: E402

DEFAULT_DB = os.path.join(POC, "testcodebase", "results", "test.db")
DEFAULT_CODEBASE = os.path.join(POC, "testcodebase")
BASE = os.environ.get("CERES_LLM_BASE_URL",
                      "http://127.0.0.1:11434/v1").rstrip("/")
LLM_MODEL = os.environ.get("CERES_LLM_MODEL", "llama3.1")


def parser(description):
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--db", default=DEFAULT_DB,
                    help=f"knowledge graph DB (default {DEFAULT_DB})")
    ap.add_argument("--model", default=kgmod.DEFAULT_MODEL,
                    help="embedding model HF id, or 'hash' for tests")
    return ap


def open_kg(args):
    os.makedirs(os.path.dirname(os.path.abspath(args.db)), exist_ok=True)
    return kgmod.KG(args.db, kgmod.get_embedder(args.model))


def llm_ask(prompt, max_tokens=1800):
    body = json.dumps({
        "model": LLM_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens}).encode()
    headers = {"Content-Type": "application/json"}
    key = os.environ.get("CERES_LLM_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(BASE + "/chat/completions", data=body,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.load(r)["choices"][0]["message"].get("content") or ""
    except urllib.error.HTTPError as e:
        raise kgmod.ModelUnavailable(
            f"model endpoint HTTP {e.code}",
            retryable=e.code == 429 or e.code >= 500) from e
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise kgmod.ModelUnavailable(
            f"model endpoint unreachable: {e}", retryable=True) from e
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise kgmod.ModelUnavailable(
            f"model endpoint protocol error: {e!r}") from e


class LLMSession:
    """Check the configured LLM endpoint is reachable (you run the
    server: Ollama / llama.cpp / vLLM locally, or a cheap remote
    model). Configure via CERES_LLM_BASE_URL / CERES_LLM_MODEL."""

    def __enter__(self):
        self.judge = kgmod.LocalModelJudge()
        self.available = True
        try:
            self.judge.start()
        except kgmod.ModelUnavailable as e:
            # G6: enter degraded; triage/mine/sweep defer loudly
            # instead of the pipeline dying at server start.
            self.available = False
            print(f"MODEL UNAVAILABLE (degraded): {e}", flush=True)
        return self

    def __exit__(self, *exc):
        self.judge.close()


def extract_json(raw):
    raw = re.sub(r"```(?:json)?", "", raw)
    for pat in (r"\[.*\]", r"\{.*\}"):
        m = re.search(pat, raw, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                pass
    return None


def read_codebase_files(codebase, relpaths):
    out = []
    for rel in relpaths:
        with open(os.path.join(codebase, rel)) as f:
            out.append(f"--- {rel} ---\n{f.read()}")
    return "\n".join(out)
