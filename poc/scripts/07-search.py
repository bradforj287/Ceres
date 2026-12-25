#!/usr/bin/env python3
"""Step 7: query helpers. Hybrid search (embeddings + BM25 fused) or
entity lookup with temporal --as-of view."""
import json

from _common import open_kg, parser

ap = parser(__doc__)
ap.add_argument("query", nargs="?", help="search text")
ap.add_argument("--entity", help="entity id to look up instead")
ap.add_argument("--as-of", help="ISO date for temporal entity view")
ap.add_argument("-k", type=int, default=10)
args = ap.parse_args()
kg = open_kg(args)
if args.entity:
    print(json.dumps(kg.query_entity(args.entity, as_of=args.as_of),
                     indent=1, default=str))
else:
    for h in kg.search(args.query, k=args.k):
        print(f"{h['kind']}:{h['id']} rrf={h['rrf_score']} "
              f"emb_rank={h['embedding_rank']} bm25_rank={h['bm25_rank']} "
              f"| {h['text'][:100]}")
