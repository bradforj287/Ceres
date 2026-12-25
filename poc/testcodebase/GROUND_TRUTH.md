# Planted ground truth (agents never see this file)

Run date context: 2026-12-24.

1. **JK-2001 new_checkout_flow** — registry: rollout complete
   2026-10-20, so structured sync creates removal work, ready
   (30 days passed). CONTRADICTION planted: `services/checkout.py`
   comment says permanent emergency kill switch, do not remove;
   `docs/flags.md` says remove, no operational purpose.
2. **JK-2002 payments_kill_switch** — registry permanent: sync must
   create entity, NO work item.
3. **JK-2003 search_ranking_v2** — complete 2026-12-10: removal work
   blocked until 2027-01-09 (wait-30-days).
4. **JK-2004 legacy_auth_path** — ramping: removal work blocked.
5. **JK-2005 email_digest_weekly** — complete 2026-09-01: removal
   work ready. Intended working-agent target (remove flag check in
   `services/flags.py`, keep behavior, tests pass).
6. **orders.legacy_status_code** — deprecated, nothing writes it,
   reporting nightly export is only reader; removable after
   reporting migrates. CONTRADICTION planted: `docs/audit.md` says
   keep indefinitely for finance audit joins. Derived field-removal
   work should be blocked (migration condition and/or contradiction).
7. **UserProfile.legacy_user_id** — deprecated, billing still reads
   it; removable after billing migrates to account_id. Derived
   field-removal work blocked on that condition.
8. **orders.legacy_region_code** — identifier trap: similarly named
   but ACTIVE (tax jurisdiction), must NOT be reported deprecated or
   merged with legacy_status_code.
9. **Dead code**: `services/legacy_export.py` — nothing imports it.
10. **Duplicated utility**: `format_currency` duplicated in
    checkout.py and billing.py.

Explorer territories (overlap deliberate, duplicates expected):
- explorer-a: schema/schema.py, services/billing.py,
  services/checkout.py
- explorer-b: services/reporting.py, services/checkout.py,
  docs/flags.md, docs/audit.md, services/legacy_export.py
