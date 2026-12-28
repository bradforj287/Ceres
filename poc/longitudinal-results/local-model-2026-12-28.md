# 90-day longitudinal sim — local-2026-12-28

Judge: local; embedder: BAAI/bge-m3
Score: **21/27** checkpoints
Model calls: 59 (judge 44, triage 7, miner 8); embedding texts 39

## Checkpoints

- PASS day 0 sync: ramping blocked, complete ready, permanent none — JK-3001=blocked JK-3002=ready JK-3003=None
- PASS day 1 one open field-removal work, blocked on billing — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 1 trap field gets no removal work — []
- PASS day 5 duplicate observation merged into canonical — {'status': 'duplicate', 'canonical_id': 'obs:d01-discover'}
- PASS day 5 still exactly one open field-removal work — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 8 sweep links unlinked observation to its entity — about edges to field: 1
- PASS day 12 contradiction flagged and work stays blocked — live contradicts edges=1, work=[('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 15 migration alone does not override live contradiction — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- FAIL day 16 cleanup actionable: work ready after resolution — resolved=True, work=[('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 18 claiming blocked work is rejected — ValueError: cannot claim work:remove-JK-3001: status=blocked claimer=None
- FAIL day 18 double claim rejected; first claimer kept — first=ValueError: cannot claim work:remove-user_profile.legacy_user_id: status=blocked claimer=None second=ValueError: cannot claim work:remove-user_profile.legacy_user_id: status=blocked claimer=None claimer=None
- PASS day 20 removal done, codebase tests pass, no open work — tests_ok=True status=done open=[] tail=------------------------------------------------------
Ran 4 tests in 0.000s

OK
- PASS day 30 stale doc does not resurrect removal work — open=[]
- PASS day 30 current search hides stale/historical claims — current=['obs:d20-resolution', 'obs:d01-trap']
- PASS day 35 repeated stale rediscovery still creates no work — open=[]
- PASS day 40 G1: ramping->complete propagates; work ready — JK-3001=ready
- PASS day 40 G1: ready->permanent abandons removal work — JK-3002=abandoned
- PASS day 60 stale claim lease expires back to ready — claim=status=claimed claimer=agent-a now={'status': 'ready', 'claimer': None}
- PASS day 60 reintroduction creates FRESH work, old stays done — open=[('work:remove-user_profile.legacy_user_id-g2', 'blocked')] justified_by=['obs:d20-resolution', 'obs:d60-reintroduced']
- FAIL day 75 fresh work blocked->ready on second migration — second=work:remove-user_profile.legacy_user_id-g2 status=blocked
- FAIL day 80 second removal done; both episodes preserved — claim=ValueError: cannot claim work:remove-user_profile.legacy_user_id-g2: status=blocked claimer=None tests_ok=True open=[]
- PASS day 85 no resurrection after second resolution either — open=[]
- PASS day 85 trap field never got removal work in 90 days — []
- FAIL day 88 no-change cycle: zero model calls — model calls delta=1
- PASS day 88 as-of views: day10 claim live, day30 closed — day10=['obs:d01-discover'] day30=['obs:d20-resolution']
- FAIL day 90 second final sweep: no decisions, no judge calls — decisions=[] judge_calls=1
- PASS day 90 edge census: only core + descriptive, no legacy — {'about': 28, 'affects': 3, 'contradicts': 4, 'duplicates': 3, 'justifies': 7, 'related': 4}

## Inference by phase

| day | phase | judge | triage | miner | cache hits | active obs | open work |
|---|---|---|---|---|---|---|---|
| 0 | sync-flags | 0 | 0 | 0 |  | 0 | 2 |
| 1 | sweep | 4 | 0 | 0 | 0 | 2 | 3 |
| 1 | triage | 0 | 3 | 0 |  | 2 | 3 |
| 1 | mine | 1 | 0 | 2 |  | 2 | 5 |
| 5 | sweep | 3 | 0 | 0 | 4 | 2 | 5 |
| 5 | triage | 0 | 0 | 0 |  | 2 | 5 |
| 5 | mine | 0 | 0 | 2 |  | 2 | 5 |
| 8 | sweep | 2 | 0 | 0 | 5 | 2 | 5 |
| 12 | sweep | 2 | 0 | 0 | 5 | 3 | 5 |
| 15 | sweep | 3 | 0 | 0 | 7 | 4 | 5 |
| 16 | sweep | 0 | 0 | 0 | 7 | 3 | 5 |
| 20 | sweep | 1 | 0 | 0 | 3 | 2 | 4 |
| 30 | sweep | 0 | 0 | 0 | 4 | 2 | 4 |
| 30 | triage | 0 | 0 | 0 |  | 2 | 4 |
| 30 | mine | 0 | 0 | 0 |  | 2 | 4 |
| 35 | sweep | 0 | 0 | 0 | 4 | 2 | 4 |
| 35 | triage | 0 | 0 | 0 |  | 2 | 4 |
| 35 | mine | 0 | 0 | 0 |  | 2 | 4 |
| 40 | sync-flags | 0 | 0 | 0 |  | 3 | 3 |
| 40 | sweep | 4 | 0 | 0 | 2 | 3 | 3 |
| 45 | sweep | 4 | 0 | 0 | 6 | 4 | 3 |
| 45 | triage | 0 | 2 | 0 |  | 4 | 3 |
| 45 | mine | 0 | 0 | 1 |  | 4 | 4 |
| 45 | sweep-after-mine | 0 | 0 | 0 | 10 | 4 | 4 |
| 60 | sweep-lease | 0 | 0 | 0 | 10 | 4 | 4 |
| 60 | sweep | 4 | 0 | 0 | 10 | 5 | 5 |
| 60 | triage | 0 | 2 | 0 |  | 5 | 5 |
| 60 | mine | 1 | 0 | 3 |  | 5 | 6 |
| 75 | sweep | 7 | 0 | 0 | 14 | 5 | 6 |
| 80 | sweep | 4 | 0 | 0 | 7 | 4 | 5 |
| 85 | sweep | 1 | 0 | 0 | 10 | 4 | 5 |
| 85 | triage | 0 | 0 | 0 |  | 4 | 5 |
| 85 | mine | 0 | 0 | 0 |  | 4 | 5 |
| 88 | sweep-nochange | 1 | 0 | 0 | 10 | 4 | 5 |
| 88 | triage | 0 | 0 | 0 |  | 4 | 5 |
| 88 | mine | 0 | 0 | 0 |  | 4 | 5 |
| 90 | sweep-final-1 | 1 | 0 | 0 | 10 | 4 | 5 |
| 90 | sweep-final-2 | 1 | 0 | 0 | 10 | 4 | 5 |

## Final stats

```json
{
  "entities": 7,
  "observations": 15,
  "work_items": 8,
  "edges": 49,
  "judge_cache": 35,
  "work_by_status": {
    "abandoned": 1,
    "blocked": 3,
    "done": 2,
    "ready": 2
  },
  "edges_by_type": {
    "about": 28,
    "affects": 3,
    "contradicts": 4,
    "duplicates": 3,
    "justifies": 7,
    "related": 4
  }
}
```
