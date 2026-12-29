"""Ceres Lite: arbitrary-observation-first simplified executable spec.

Same repo as full Ceres, clearly separated folder (the maintainer, 2026-12-29):
full Ceres is the exploratory reference implementation (general graph,
edge vocabulary, four model roles); Lite is the simplified candidate
(entities + atomic observations + candidate work + event log, one
consolidator, relationships as fields).  See docs/LITE.md and
poc/lite/README.md.  Shared judge/embedder/harness code stays in poc/
(kg.py, miner.py, longitudinal_sim.py, external_trial.py) so both
implementations are evaluated on identical scenarios.
"""
from .core import *  # noqa: F401,F403
from . import core  # noqa: F401
from .core import (  # noqa: F401
    Consolidator, LiteKG, KG, sync_flags, triage, mine, PROMPT_VERSION,
)
