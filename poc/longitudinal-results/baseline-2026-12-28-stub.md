# 90-day longitudinal sim — baseline-2026-12-28-stub

Judge: stub; embedder: hash-bow (non-semantic test embedder)
Score: **11/24** checkpoints
Model calls: 95 (judge 47, triage 24, miner 24); embedding texts 35

## Checkpoints

- PASS day 0 sync: ramping blocked, complete ready, permanent none — JK-3001=blocked JK-3002=ready JK-3003=None
- PASS day 1 one open field-removal work, blocked on billing — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- FAIL day 1 trap field gets no removal work — [{'id': 'work:mined-remove-deprecated-orders-legacy-region-code', 'type': 'field-removal', 'title': 'Remove deprecated orders.legacy_region_code', 'status': 'proposed', 'claimer': None, 'entity_id': 'field:orders.legacy_region_code', 'created_by': 'miner:stub-miner (rules)', 'resolution_obs_id': None, 'created_at': '2026-12-28T19:30:58+00:00'}]
- PASS day 5 duplicate observation merged into canonical — {'status': 'duplicate', 'canonical_id': 'obs:d01-discover'}
- PASS day 5 still exactly one open field-removal work — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- FAIL day 8 sweep links unlinked observation to its entity — about edges to field: 0
- PASS day 12 contradiction flagged and work stays blocked — live contradicts edges=2, work=[('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 15 migration alone does not override live contradiction — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- FAIL day 16 cleanup actionable: work ready after resolution — resolved=ValueError: no live contradicts edge between obs:d15-migrated and obs:d12-keep, work=[('work:remove-user_profile.legacy_user_id', 'blocked')]
- FAIL day 18 claiming blocked work is rejected — status=claimed claimer=agent-x
- FAIL day 18 double claim rejected; first claimer kept — first=status=claimed claimer=agent-a second=status=claimed claimer=agent-b claimer=agent-b
- PASS day 20 removal done, codebase tests pass, no open work — tests_ok=True status=done open=[] tail=------------------------------------------------------
Ran 4 tests in 0.000s

OK
- FAIL day 30 stale doc does not resurrect removal work — open=[('work:mined-remove-deprecated-user-profile-legacy-user-id', 'blocked')]
- FAIL day 35 repeated stale rediscovery still creates no work — open=[('work:mined-remove-deprecated-user-profile-legacy-user-id', 'blocked')]
- FAIL day 40 G1: ramping->complete propagates; work ready — JK-3001=claimed
- FAIL day 40 G1: ready->permanent abandons removal work — JK-3002=ready
- FAIL day 60 stale claim lease expires back to ready — claim=status=claimed claimer=agent-a now={'status': 'claimed', 'claimer': 'agent-a'}
- FAIL day 60 reintroduction creates FRESH work, old stays done — open=[('work:mined-remove-deprecated-user-profile-legacy-user-id', 'blocked')] justified_by=['obs:d01-discover', 'obs:d12-keep', 'obs:d15-migrated', 'obs:d20-resolution', 'obs:d30-stale-doc']
- FAIL day 75 fresh work blocked->ready on second migration — second=work:mined-remove-deprecated-user-profile-legacy-user-id status=blocked
- PASS day 80 second removal done; both episodes preserved — claim=status=claimed claimer=agent-b tests_ok=True open=[]
- PASS day 85 no resurrection after second resolution either — open=[]
- FAIL day 85 trap field never got removal work in 90 days — [{'id': 'work:mined-remove-deprecated-orders-legacy-region-code', 'type': 'field-removal', 'title': 'Remove deprecated orders.legacy_region_code', 'status': 'ready', 'claimer': None, 'entity_id': 'field:orders.legacy_region_code', 'created_by': 'miner:stub-miner (rules)', 'resolution_obs_id': None, 'created_at': '2026-12-28T19:30:58+00:00'}]
- PASS day 90 second final sweep: no decisions, no judge calls — decisions=[] judge_calls=0
- PASS day 90 edge census: only core + descriptive, no legacy — {'about': 25, 'affects': 3, 'contradicts': 6, 'duplicates': 3, 'justifies': 9, 'related': 31}

## Inference by phase

| day | phase | judge | triage | miner | cache hits | active obs | open work |
|---|---|---|---|---|---|---|---|
| 0 | sync-flags | 0 | 0 | 0 |  | 0 | 2 |
| 1 | sweep | 0 | 0 | 0 | 0 | 2 | 3 |
| 1 | triage | 0 | 3 | 0 |  | 2 | 3 |
| 1 | mine | 0 | 0 | 3 |  | 2 | 5 |
| 5 | sweep | 1 | 0 | 0 | 0 | 2 | 5 |
| 5 | triage | 0 | 3 | 0 |  | 2 | 5 |
| 5 | mine | 0 | 0 | 3 |  | 2 | 5 |
| 8 | sweep | 2 | 0 | 0 | 1 | 3 | 5 |
| 12 | sweep | 3 | 0 | 0 | 3 | 4 | 5 |
| 15 | sweep | 3 | 0 | 0 | 6 | 5 | 5 |
| 16 | sweep | 0 | 0 | 0 | 9 | 5 | 5 |
| 20 | sweep | 4 | 0 | 0 | 9 | 6 | 4 |
| 30 | sweep | 5 | 0 | 0 | 13 | 7 | 4 |
| 30 | triage | 0 | 3 | 0 |  | 7 | 4 |
| 30 | mine | 0 | 0 | 3 |  | 7 | 5 |
| 35 | sweep | 5 | 0 | 0 | 18 | 8 | 5 |
| 35 | triage | 0 | 3 | 0 |  | 8 | 5 |
| 35 | mine | 0 | 0 | 3 |  | 8 | 5 |
| 40 | sync-flags | 0 | 0 | 0 |  | 8 | 5 |
| 40 | sweep | 0 | 0 | 0 | 23 | 8 | 5 |
| 45 | sweep | 0 | 0 | 0 | 23 | 9 | 5 |
| 45 | triage | 0 | 4 | 0 |  | 9 | 5 |
| 45 | mine | 0 | 0 | 4 |  | 9 | 6 |
| 45 | sweep-after-mine | 0 | 0 | 0 | 23 | 9 | 6 |
| 60 | sweep-lease | 0 | 0 | 0 | 23 | 9 | 6 |
| 60 | sweep | 8 | 0 | 0 | 23 | 10 | 6 |
| 60 | triage | 0 | 4 | 0 |  | 10 | 6 |
| 60 | mine | 0 | 0 | 4 |  | 10 | 6 |
| 75 | sweep | 5 | 0 | 0 | 31 | 10 | 6 |
| 80 | sweep | 4 | 0 | 0 | 35 | 10 | 5 |
| 85 | sweep | 7 | 0 | 0 | 37 | 11 | 5 |
| 85 | triage | 0 | 4 | 0 |  | 11 | 5 |
| 85 | mine | 0 | 0 | 4 |  | 11 | 5 |
| 90 | sweep-final-1 | 0 | 0 | 0 | 44 | 11 | 5 |
| 90 | sweep-final-2 | 0 | 0 | 0 | 44 | 11 | 5 |

## Final stats

```json
{
  "entities": 7,
  "observations": 14,
  "work_items": 7,
  "edges": 77,
  "judge_cache": 47,
  "work_by_status": {
    "blocked": 1,
    "claimed": 2,
    "done": 2,
    "ready": 2
  },
  "edges_by_type": {
    "about": 25,
    "affects": 3,
    "contradicts": 6,
    "duplicates": 3,
    "justifies": 9,
    "related": 31
  }
}
```
