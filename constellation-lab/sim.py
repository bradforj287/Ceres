#!/usr/bin/env python3
"""sim — cosine similarity between two short text blocks.

Runs both finalist embedding models (BGE-M3 and mxbai-embed-large-v1,
see docs/DESIGN.md decision record) and prints one score per model.

Usage:
    sim "text a" "text b"
    sim --model BAAI/bge-m3 "text a" "text b"   # single model instead
    echo "text a" | sim - "text b"              # '-' reads that side from stdin
    sim --file a.txt --file b.txt

Similarity measures aboutness, not intent: "Remove X" vs "Keep X"
scores high. Interpretation is the caller's job.
"""
import argparse
import sys

FINALISTS = ["BAAI/bge-m3", "mixedbread-ai/mxbai-embed-large-v1"]


def read_side(text: str | None, path: str | None) -> str:
    if path:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    if text == "-":
        return sys.stdin.read().strip()
    return text or ""


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("a", nargs="?", help="first text block (or '-' for stdin)")
    p.add_argument("b", nargs="?", help="second text block (or '-' for stdin)")
    p.add_argument("--file", action="append", default=[], metavar="PATH",
                   help="read a text block from a file (give twice, replaces positionals)")
    p.add_argument("--model", help="run only this model instead of both finalists")
    args = p.parse_args()

    if len(args.file) == 2:
        text_a, text_b = read_side(None, args.file[0]), read_side(None, args.file[1])
    elif args.a is not None and args.b is not None:
        text_a, text_b = read_side(args.a, None), read_side(args.b, None)
    else:
        p.error("give two text blocks, or --file twice")
    if not text_a or not text_b:
        p.error("both text blocks must be non-empty")

    from sentence_transformers import SentenceTransformer
    import numpy as np

    for name in [args.model] if args.model else FINALISTS:
        model = SentenceTransformer(name)
        emb = model.encode([text_a, text_b], normalize_embeddings=True)
        print(f"{name}: {float(np.dot(emb[0], emb[1])):.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
