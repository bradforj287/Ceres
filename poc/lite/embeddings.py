#!/usr/bin/env python3
"""Lite-owned embedding utilities.

Embeddings retrieve candidates; they never decide equivalence.
The offline hash embedder is deterministic test scaffolding, not a
semantic model.  Sentence-transformers support is optional and is
imported only when a real embedding model is requested.
"""
from __future__ import annotations

import hashlib
import math
import re
import struct

MAX_FREE_FORM_WORDS = 500
DEFAULT_EMBEDDING_MODEL = "BAAI/bge-m3"


def check_word_cap(text: str, what: str) -> None:
    """Reject embedded text that could be silently truncated."""
    count = len(str(text).split())
    if count > MAX_FREE_FORM_WORDS:
        raise ValueError(
            f"{what} is {count} words, over the "
            f"{MAX_FREE_FORM_WORDS}-word cap for embedded free-form "
            "text; split it into atomic observations or shorten it")


class Embedder:
    name = "abstract"

    def encode(self, texts):
        raise NotImplementedError


class HashEmbedder(Embedder):
    """Bag-of-words hashing vectors for offline tests/demo only."""

    name = "hash-bow (non-semantic test embedder)"
    dim = 384

    def encode(self, texts):
        out = []
        for text in texts:
            vec = [0.0] * self.dim
            for token in re.findall(r"[a-z0-9_]+", str(text).lower()):
                digest = int(hashlib.md5(token.encode()).hexdigest(), 16)
                vec[digest % self.dim] += 1.0
            norm = math.sqrt(sum(v * v for v in vec))
            if norm:
                vec = [v / norm for v in vec]
            out.append(vec)
        return out


class SentenceTransformerEmbedder(Embedder):
    """Optional semantic embedder; dependency imported lazily."""

    def __init__(self, model=DEFAULT_EMBEDDING_MODEL):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "sentence-transformers is required for semantic "
                "embeddings; install requirements-optional.txt or "
                "use the offline hash embedder") from exc
        self.name = model
        self.model = SentenceTransformer(model, device="cpu")

    def encode(self, texts):
        vectors = self.model.encode(
            list(texts), normalize_embeddings=True)
        return [[float(v) for v in row] for row in vectors]


def get_embedder(model="hash"):
    if model in (None, "hash"):
        return HashEmbedder()
    return SentenceTransformerEmbedder(model)


def vec_to_blob(vector) -> bytes:
    values = [float(v) for v in vector]
    return struct.pack(f"<{len(values)}f", *values)


def blob_to_vec(blob: bytes):
    if not blob:
        return []
    count = len(blob) // 4
    return list(struct.unpack(f"<{count}f", blob[:count * 4]))


def cosine(left, right) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    return float(sum(a * b for a, b in zip(left, right)))


def centroid_blob(vectors):
    vectors = [v for v in vectors if v]
    if not vectors:
        return None
    dim = len(vectors[0])
    mean = [sum(v[i] for v in vectors) / len(vectors)
            for i in range(dim)]
    norm = math.sqrt(sum(v * v for v in mean)) or 1.0
    return vec_to_blob([v / norm for v in mean])
