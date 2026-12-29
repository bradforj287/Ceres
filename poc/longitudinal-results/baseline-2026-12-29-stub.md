# 90-day longitudinal sim — baseline-2026-12-29-stub-pre-g4

Judge: stub; embedder: hash-bow (non-semantic test embedder)
Score: **28/33** checkpoints
Model calls: 32 (judge 12, splitter 0, triage 10, miner 10); embedding texts 42

## Checkpoints

- PASS day 0 sync: ramping blocked, complete ready, permanent none — JK-3001=blocked JK-3002=ready JK-3003=None
- PASS day 1 one open field-removal work, blocked on billing — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 1 trap field gets no removal work — []
- FAIL day 2 G4: bundled observation split into atomic claims — family=['obs:d02-bundle-a'] work=[('work:remove-orders.legacy_discount_code', 'blocked')]
- FAIL day 3 G4: shared sub-claims merge, unique sub-claim survives — b_family=[('obs:d03-bundle-b', 'duplicate')] merged=1 unique_active=[]
- PASS day 4 G4 control: atomic claim is not split — family=['obs:d04-atomic'] status={'status': 'active', 'canonical_id': None}
- PASS day 5 duplicate observation merged into canonical — [('obs:d05-duplicate', 'duplicate', 'obs:d01-discover')]
- PASS day 5 still exactly one open field-removal work — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- FAIL day 6 G4: bundled contradiction edges at claim level, work blocked — live contradicts edges=0 keep_family=['obs:d06-bundle-keep'] work=[('work:remove-orders.legacy_discount_code', 'blocked')]
- FAIL day 7 G2: fuzzy linking attaches identifier-free claim, decoy stays unlinked — fuzzy about->field:orders.legacy_discount_code: 0, decoy about edges: 0
- PASS day 8 sweep links unlinked observation to its entity — about edges to field: 1
- FAIL day 9 G4: resolution invalidates keep claims only, siblings survive — resolved=True keep_family=[('obs:d06-bundle-keep', 'invalidated')] work=[('work:remove-orders.legacy_discount_code', 'blocked')]
- PASS day 12 contradiction flagged and work stays blocked — live contradicts edges=2 textual_block=True, work=[('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 15 migration alone does not override live contradiction — [('work:remove-user_profile.legacy_user_id', 'blocked')]
- PASS day 16 cleanup actionable: work ready after resolution — resolved=True, work=[('work:remove-user_profile.legacy_user_id', 'ready')]
- PASS day 18 claiming blocked work is rejected — ValueError: cannot claim work:remove-JK-3001: status=blocked claimer=None
- PASS day 18 double claim rejected; first claimer kept — first=status=claimed claimer=agent-a second=ValueError: cannot claim work:remove-user_profile.legacy_user_id: status=claimed claimer=agent-a claimer=agent-a
- PASS day 20 removal done, codebase tests pass, no open work — tests_ok=True status=done open=[] tail=------------------------------------------------------
Ran 4 tests in 0.000s

OK
- PASS day 30 stale doc does not resurrect removal work — open=[]
- PASS day 30 current search hides stale/historical claims — current=['obs:d20-resolution', 'obs:d07-fuzzy', 'obs:d01-trap', 'obs:d07-decoy', 'obs:d04-atomic']
- PASS day 35 repeated stale rediscovery still creates no work — open=[]
- PASS day 40 G1: ramping->complete propagates; work ready — JK-3001=ready
- PASS day 40 G1: ready->permanent abandons removal work — JK-3002=abandoned
- PASS day 60 stale claim lease expires back to ready — claim=status=claimed claimer=agent-a now={'status': 'ready', 'claimer': None}
- PASS day 60 reintroduction creates FRESH work, old stays done — open=[('work:remove-user_profile.legacy_user_id-g2', 'blocked')] justified_by=['obs:d60-reintroduced']
- PASS day 75 fresh work blocked->ready on second migration — second=work:remove-user_profile.legacy_user_id-g2 status=ready
- PASS day 80 second removal done; both episodes preserved — claim=status=claimed claimer=agent-b tests_ok=True open=[]
- PASS day 85 no resurrection after second resolution either — open=[]
- PASS day 85 trap field never got removal work in 90 days — []
- PASS day 88 no-change cycle: zero model calls — model calls delta=0
- PASS day 88 as-of views: day10 claim live, day30 closed — day10=['obs:d01-discover', 'obs:d08-unlinked'] day30=['obs:d20-resolution']
- PASS day 90 second final sweep: no decisions, no judge calls — decisions=[] judge_calls=0 splitter_calls=0
- PASS day 90 edge census: only core + descriptive, no legacy — {'about': 31, 'affects': 3, 'contradicts': 2, 'duplicates': 2, 'justifies': 5, 'related': 7}

## Inference by phase

| day | phase | judge | splitter | triage | miner | cache hits | active obs | open work |
|---|---|---|---|---|---|---|---|---|
| 0 | sync-flags | 0 | 0 | 0 | 0 |  | 0 | 2 |
| 1 | sweep | 0 | 0 | 0 | 0 | 0 | 2 | 3 |
| 1 | triage | 0 | 0 | 3 | 0 |  | 2 | 3 |
| 1 | mine | 0 | 0 | 0 | 2 |  | 2 | 3 |
| 2 | sweep | 0 | 0 | 0 | 0 | 0 | 3 | 4 |
| 3 | sweep | 1 | 0 | 0 | 0 | 0 | 3 | 4 |
| 4 | sweep | 0 | 0 | 0 | 0 | 0 | 4 | 4 |
| 5 | sweep | 1 | 0 | 0 | 0 | 0 | 4 | 4 |
| 5 | triage | 0 | 0 | 2 | 0 |  | 4 | 4 |
| 5 | mine | 0 | 0 | 0 | 2 |  | 4 | 4 |
| 6 | sweep | 1 | 0 | 0 | 0 | 0 | 4 | 4 |
| 7 | sweep | 0 | 0 | 0 | 0 | 0 | 6 | 4 |
| 8 | sweep | 2 | 0 | 0 | 0 | 0 | 7 | 4 |
| 9 | sweep | 0 | 0 | 0 | 0 | 2 | 6 | 4 |
| 12 | sweep | 3 | 0 | 0 | 0 | 2 | 7 | 4 |
| 15 | sweep | 2 | 0 | 0 | 0 | 5 | 8 | 4 |
| 16 | sweep | 0 | 0 | 0 | 0 | 3 | 7 | 4 |
| 20 | sweep | 0 | 0 | 0 | 0 | 0 | 5 | 3 |
| 30 | sweep | 0 | 0 | 0 | 0 | 0 | 5 | 3 |
| 30 | triage | 0 | 0 | 1 | 0 |  | 5 | 3 |
| 30 | mine | 0 | 0 | 0 | 1 |  | 5 | 3 |
| 35 | sweep | 0 | 0 | 0 | 0 | 0 | 5 | 3 |
| 35 | triage | 0 | 0 | 0 | 0 |  | 5 | 3 |
| 35 | mine | 0 | 0 | 0 | 0 |  | 5 | 3 |
| 40 | sync-flags | 0 | 0 | 0 | 0 |  | 6 | 2 |
| 40 | sweep | 0 | 0 | 0 | 0 | 0 | 6 | 2 |
| 45 | sweep | 0 | 0 | 0 | 0 | 0 | 7 | 2 |
| 45 | triage | 0 | 0 | 2 | 0 |  | 7 | 2 |
| 45 | mine | 0 | 0 | 0 | 2 |  | 7 | 3 |
| 45 | sweep-after-mine | 0 | 0 | 0 | 0 | 0 | 7 | 3 |
| 60 | sweep-lease | 0 | 0 | 0 | 0 | 0 | 7 | 3 |
| 60 | sweep | 1 | 0 | 0 | 0 | 0 | 8 | 4 |
| 60 | triage | 0 | 0 | 2 | 0 |  | 8 | 4 |
| 60 | mine | 0 | 0 | 0 | 3 |  | 8 | 4 |
| 75 | sweep | 1 | 0 | 0 | 0 | 1 | 9 | 4 |
| 80 | sweep | 0 | 0 | 0 | 0 | 0 | 7 | 3 |
| 85 | sweep | 0 | 0 | 0 | 0 | 0 | 7 | 3 |
| 85 | triage | 0 | 0 | 0 | 0 |  | 7 | 3 |
| 85 | mine | 0 | 0 | 0 | 0 |  | 7 | 3 |
| 88 | sweep-nochange | 0 | 0 | 0 | 0 | 0 | 7 | 3 |
| 88 | triage | 0 | 0 | 0 | 0 |  | 7 | 3 |
| 88 | mine | 0 | 0 | 0 | 0 |  | 7 | 3 |
| 90 | sweep-final-1 | 0 | 0 | 0 | 0 | 0 | 7 | 3 |
| 90 | sweep-final-2 | 0 | 0 | 0 | 0 | 0 | 7 | 3 |

## Final stats

```json
{
  "entities": 9,
  "observations": 21,
  "work_items": 6,
  "edges": 50,
  "judge_cache": 12,
  "work_by_status": {
    "abandoned": 1,
    "blocked": 1,
    "done": 2,
    "ready": 2
  },
  "edges_by_type": {
    "about": 31,
    "affects": 3,
    "contradicts": 2,
    "duplicates": 2,
    "justifies": 5,
    "related": 7
  }
}
```
