"""Ceres Lite public interface.

The obvious entry points are ``LiteStore`` for durable state and
``AgenticConsolidator`` for agent-selected clustering and dispatch.
Observers write observations to the store without reading it; the
consolidator reads traces/clusters and records decisions; a generic
workflow system owns investigation and execution.
"""

from .agentic import AgenticConsolidator, ConsolidatorTools, ScriptedModel
from .contract import DECISION_SCHEMA, PLAYBOOK, TOOL_SPECS, EnvelopeError
from .core import LiteStore
from .dummy_workflow import DummyWorkflowSystem, apply_outcome, dispatch_cluster
from .embeddings import (
    Embedder,
    HashEmbedder,
    SentenceTransformerEmbedder,
    get_embedder,
)
from .runtime_adapter import (
    ModelOutputError,
    ModelResponse,
    OpenAICompatibleAdapter,
    parse_model_action,
)

__all__ = [
    "AgenticConsolidator",
    "ConsolidatorTools",
    "DECISION_SCHEMA",
    "DummyWorkflowSystem",
    "Embedder",
    "EnvelopeError",
    "HashEmbedder",
    "LiteStore",
    "ModelOutputError",
    "ModelResponse",
    "OpenAICompatibleAdapter",
    "PLAYBOOK",
    "ScriptedModel",
    "SentenceTransformerEmbedder",
    "TOOL_SPECS",
    "apply_outcome",
    "dispatch_cluster",
    "get_embedder",
    "parse_model_action",
]
