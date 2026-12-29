# 90-day longitudinal sim — local-2026-12-29-external-v3

Judge: local-model; embedder: BAAI/bge-m3
Score: **33/33** checkpoints
Model calls: 82 (judge 60, splitter 13, triage 1, miner 8); embedding texts 81

## Checkpoints

- PASS day 0 sync: ramping blocked, complete ready, permanent none — JK-3001=blocked JK-3002=ready JK-3003=None
- PASS day 1 one open field-removal work, blocked on billing — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 1 trap field gets no removal work — []
- PASS day 2 G4: bundled observation split into atomic claims — family=['obs:d02-bundle-a', 'obs:d02-bundle-a#1', 'obs:d02-bundle-a#2', 'obs:d02-bundle-a#3'] work=[('work:remove-orders.legacy_discount_code', 'blocked')]
- PASS day 3 G4: shared sub-claims merge, unique sub-claim survives — b_family=[('obs:d03-bundle-b', 'split'), ('obs:d03-bundle-b#1', 'duplicate'), ('obs:d03-bundle-b#2', 'duplicate'), ('obs:d03-bundle-b#3', 'active')] merged=2 unique_active=['obs:d03-bundle-b#3']
- PASS day 4 G4 control: atomic claim is not split — family=['obs:d04-atomic'] status={'status': 'active', 'canonical_id': None}
- PASS day 5 duplicate observation merged into canonical — [('obs:d05-duplicate', 'split', None), ('obs:d05-duplicate#1', 'duplicate', 'obs:d01-discover#1'), ('obs:d05-duplicate#2', 'duplicate', 'obs:d01-discover#2'), ('obs:d05-duplicate#3', 'duplicate', 'obs:d01-discover#3')]
- PASS day 5 still exactly one open field-removal work — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 6 G4: bundled contradiction edges at claim level, work blocked — live contradicts edges=1 keep_family=['obs:d06-bundle-keep', 'obs:d06-bundle-keep#1', 'obs:d06-bundle-keep#2'] work=[('work:remove-orders.legacy_discount_code', 'blocked')]
- PASS day 7 G2: fuzzy linking attaches identifier-free claim, decoy stays unlinked — fuzzy about->field:orders.legacy_discount_code: 1, decoy about edges: 0
- PASS day 8 sweep links unlinked observation to its entity — about edges to field: 2
- PASS day 9 G4: resolution invalidates keep claims only, siblings survive — resolved=True keep_family=[('obs:d06-bundle-keep', 'split'), ('obs:d06-bundle-keep#1', 'invalidated'), ('obs:d06-bundle-keep#2', 'duplicate')] work=[('work:remove-orders.legacy_discount_code', 'blocked')]
- PASS day 12 contradiction flagged and work stays blocked — live contradicts edges=2 textual_block=True, work=[('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 15 migration alone does not override live contradiction — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 16 cleanup actionable: work ready after resolution — resolved=True, work=[('work:remove-user_profile.legacy_user_id', 'ready')]
- PASS day 18 claiming blocked work is rejected — ValueError: cannot claim work:remove-JK-3001: status=blocked claimer=None
- PASS day 18 double claim rejected; first claimer kept — first=status=claimed claimer=agent-a second=ValueError: cannot claim work:remove-user_profile.legacy_user_id: status=claimed claimer=agent-a claimer=agent-a
- PASS day 20 removal done, codebase tests pass, no open work — tests_ok=True status=done open=[] tail=------------------------------------------------------
Ran 4 tests in 0.000s

OK
- PASS day 30 stale doc does not resurrect removal work — open=[]
- PASS day 30 current search hides stale/historical claims — current=['obs:d20-resolution', 'obs:d02-bundle-a#1', 'obs:d01-trap#1', 'obs:d02-bundle-a#3', 'obs:d04-atomic', 'obs:d03-bundle-b#3', 'obs:d02-bundle-a#2', 'obs:d01-trap#2', 'obs:d07-decoy']
- PASS day 35 repeated stale rediscovery still creates no work — open=[]
- PASS day 40 G1: ramping->complete propagates; work ready — JK-3001=ready
- PASS day 40 G1: ready->permanent abandons removal work — JK-3002=abandoned
- PASS day 60 stale claim lease expires back to ready — claim=status=claimed claimer=agent-a now={'status': 'ready', 'claimer': None}
- PASS day 60 reintroduction creates FRESH work, old stays done — open=[('work:remove-user_profile.legacy_user_id-g2', 'blocked')] justified_by=['obs:d60-reintroduced#1', 'obs:d60-reintroduced#2', 'obs:d60-reintroduced#3', 'obs:d60-reintroduced#4']
- PASS day 75 fresh work blocked->ready on second migration — second=work:remove-user_profile.legacy_user_id-g2 status=ready
- PASS day 80 second removal done; both episodes preserved — claim=status=claimed claimer=agent-b tests_ok=True open=[]
- PASS day 85 no resurrection after second resolution either — open=[]
- PASS day 85 trap field never got removal work in 90 days — []
- PASS day 88 no-change cycle: zero model calls — model calls delta=0
- PASS day 88 as-of views: day10 claim live, day30 closed — day10=['obs:d01-discover#1', 'obs:d01-discover#2', 'obs:d01-discover#3'] day30=['obs:d20-resolution']
- PASS day 90 second final sweep: no decisions, no judge calls — decisions=[] judge_calls=0 splitter_calls=0
- PASS day 90 edge census: only core + descriptive, no legacy — {'about': 83, 'affects': 3, 'contradicts': 4, 'duplicates': 11, 'justifies': 28, 'related': 30, 'split_from': 31}

## Inference by phase

| day | phase | judge | splitter | triage | miner | cache hits | active obs | open work |
|---|---|---|---|---|---|---|---|---|
| 0 | sync-flags | 0 | 0 | 0 | 0 |  | 0 | 2 |
| 1 | sweep | 7 | 2 | 0 | 0 | 0 | 5 | 3 |
| 1 | triage | 0 | 0 | 1 | 0 |  | 5 | 3 |
| 1 | mine | 1 | 0 | 0 | 2 |  | 5 | 4 |
| 2 | sweep | 1 | 1 | 0 | 0 | 7 | 8 | 5 |
| 3 | sweep | 4 | 1 | 0 | 0 | 7 | 9 | 5 |
| 4 | sweep | 4 | 0 | 0 | 0 | 11 | 10 | 5 |
| 5 | sweep | 0 | 1 | 0 | 0 | 15 | 10 | 5 |
| 5 | triage | 0 | 0 | 0 | 0 |  | 10 | 5 |
| 5 | mine | 1 | 0 | 0 | 2 |  | 10 | 7 |
| 6 | sweep | 6 | 1 | 0 | 0 | 15 | 11 | 7 |
| 7 | sweep | 7 | 0 | 0 | 0 | 19 | 12 | 7 |
| 8 | sweep | 2 | 1 | 0 | 0 | 24 | 12 | 7 |
| 9 | sweep | 0 | 0 | 0 | 0 | 19 | 11 | 7 |
| 12 | sweep | 4 | 1 | 0 | 0 | 19 | 12 | 7 |
| 15 | sweep | 6 | 1 | 0 | 0 | 22 | 14 | 7 |
| 16 | sweep | 0 | 0 | 0 | 0 | 25 | 13 | 7 |
| 20 | sweep | 0 | 0 | 0 | 0 | 18 | 9 | 6 |
| 30 | sweep | 0 | 0 | 0 | 0 | 18 | 9 | 6 |
| 30 | triage | 0 | 0 | 0 | 0 |  | 9 | 6 |
| 30 | mine | 0 | 0 | 0 | 0 |  | 9 | 6 |
| 35 | sweep | 0 | 0 | 0 | 0 | 18 | 9 | 6 |
| 35 | triage | 0 | 0 | 0 | 0 |  | 9 | 6 |
| 35 | mine | 0 | 0 | 0 | 0 |  | 9 | 6 |
| 40 | sync-flags | 0 | 0 | 0 | 0 |  | 10 | 5 |
| 40 | sweep | 3 | 1 | 0 | 0 | 14 | 11 | 5 |
| 45 | sweep | 3 | 1 | 0 | 0 | 17 | 12 | 5 |
| 45 | triage | 0 | 0 | 0 | 0 |  | 12 | 5 |
| 45 | mine | 0 | 0 | 0 | 2 |  | 12 | 6 |
| 45 | sweep-after-mine | 0 | 0 | 0 | 0 | 20 | 12 | 6 |
| 60 | sweep-lease | 0 | 0 | 0 | 0 | 20 | 12 | 6 |
| 60 | sweep | 4 | 1 | 0 | 0 | 20 | 16 | 7 |
| 60 | triage | 0 | 0 | 0 | 0 |  | 16 | 7 |
| 60 | mine | 0 | 0 | 0 | 2 |  | 16 | 8 |
| 75 | sweep | 7 | 1 | 0 | 0 | 24 | 18 | 8 |
| 80 | sweep | 0 | 0 | 0 | 0 | 20 | 12 | 7 |
| 85 | sweep | 0 | 0 | 0 | 0 | 20 | 12 | 7 |
| 85 | triage | 0 | 0 | 0 | 0 |  | 12 | 7 |
| 85 | mine | 0 | 0 | 0 | 0 |  | 12 | 7 |
| 88 | sweep-nochange | 0 | 0 | 0 | 0 | 20 | 12 | 7 |
| 88 | triage | 0 | 0 | 0 | 0 |  | 12 | 7 |
| 88 | mine | 0 | 0 | 0 | 0 |  | 12 | 7 |
| 90 | sweep-final-1 | 0 | 0 | 0 | 0 | 20 | 12 | 7 |
| 90 | sweep-final-2 | 0 | 0 | 0 | 0 | 20 | 12 | 7 |

## Final stats

```json
{
  "entities": 9,
  "observations": 52,
  "work_items": 10,
  "edges": 190,
  "judge_cache": 56,
  "work_by_status": {
    "abandoned": 1,
    "blocked": 1,
    "done": 2,
    "ready": 6
  },
  "observations_by_status": {
    "active": 12,
    "duplicate": 11,
    "invalidated": 2,
    "split": 12,
    "stale": 3,
    "superseded": 12
  },
  "edges_by_type": {
    "about": 83,
    "affects": 3,
    "contradicts": 4,
    "duplicates": 11,
    "justifies": 28,
    "related": 30,
    "split_from": 31
  }
}
```
