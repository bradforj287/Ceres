# Flag cleanup notes

- JK-2001 `new_checkout_flow`: rollout completed 2026-10-20. The old
  checkout path is dead. Remove the flag and the dead branch; this is
  routine cleanup, the flag has no operational purpose anymore.
- JK-2002 `payments_kill_switch`: permanent by design.
- JK-2003 `search_ranking_v2`: rollout completed 2026-12-10; removable
  after the standard 30-day waiting period.
- JK-2005 `email_digest_weekly`: rollout completed 2026-09-01; ready
  to remove.
