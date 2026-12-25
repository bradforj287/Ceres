#!/usr/bin/env python3
"""Seed scenario for the knowledge-graph PoC, with ground-truth labels.

Golden path: feature flags sync in from flags.json (structured ingestion).
Fuzzy path: agents drop observations; the sweep mines them for maintenance
work. Ground truth lives in ground_truth.json, OUTSIDE the DB the sweep
reads, and is used only for scoring the judge.

Timeline: phase A is seeded "as of" 2026-12-24. Phase B (demo.py) adds the
billing-migration observation and fast-forwards to 2027-01-15.
"""
import json
import os

from kg import sync_flags

HERE = os.path.dirname(os.path.abspath(__file__))
TODAY_A = "2026-12-24"
TODAY_B = "2027-01-15"

# (id, kind, name, description)
ENTITIES = [
    ("field:UserProfile.legacy_user_id", "field", "UserProfile.legacy_user_id",
     "Deprecated legacy identifier field on the UserProfile schema."),
    # Deliberate entity duplicate: same field, agent-invented name/id.
    ("schema-field:legacyUserId", "field", "legacyUserId",
     "Old user identifier column on the profile schema, marked deprecated."),
    ("service:billing-service", "service", "billing-service",
     "Billing service; reads user profile data for invoicing."),
    # Second deliberate entity duplicate.
    ("service:billing", "service", "billing",
     "The billing service that generates invoices."),
    ("field:UserProfile.avatar_url_v1", "field", "UserProfile.avatar_url_v1",
     "Deprecated v1 avatar URL field on UserProfile."),
    ("service:notifications", "service", "notifications",
     "Notifications service; sends email and push."),
    ("config:search_cache_ttl", "config", "search_cache_ttl",
     "Cache TTL config for search results."),
    ("service:search-service", "service", "search-service",
     "Search service serving ranking and results."),
    ("table:events_2023", "table", "events_2023",
     "Analytics events table for 2023, no longer written."),
    ("endpoint:/v1/users", "endpoint", "/v1/users",
     "Legacy v1 users REST endpoint."),
    ("job:nightly-export", "job", "nightly-export",
     "Nightly export job producing CSV dumps for finance."),
    ("library:dateutil-old", "library", "dateutil-old",
     "Vendored old date utility library, unmaintained."),
    ("service:checkout", "service", "checkout",
     "Checkout service handling cart and payment flow."),
    ("field:Order.total_cents_legacy", "field", "Order.total_cents_legacy",
     "Legacy order total field in cents, superseded by total_minor_units."),
]

# (id, text, author, about-entity-ids, created_at)
OBSERVATIONS_A = [
    # --- deprecated field story (the worked example) ---
    ("obs:field-1",
     "UserProfile.legacy_user_id is marked deprecated. billing-service still reads it; "
     "safe to remove once billing migrates to account_id.",
     "refactor-bot", ["field:UserProfile.legacy_user_id", "service:billing-service"],
     "2026-12-10"),
    ("obs:field-2",
     "The profile schema carries a dead identifier field; billing is the last consumer. "
     "Drop legacyUserId after billing's account migration.",
     "cleanup-bot", ["schema-field:legacyUserId", "service:billing"],
     "2026-12-17"),
    ("obs:field-3",
     "Keep UserProfile.legacy_user_id indefinitely: audit and compliance queries still "
     "join on it, removing it would break historical reporting.",
     "compliance-bot", ["field:UserProfile.legacy_user_id"],
     "2026-12-18"),
    # --- avatar field: duplicate pair + contradiction ---
    ("obs:avatar-1",
     "UserProfile.avatar_url_v1 is deprecated; notifications still reads it for email "
     "templates. Remove the field once notifications switches to avatar_url_v2.",
     "refactor-bot", ["field:UserProfile.avatar_url_v1", "service:notifications"],
     "2026-12-08"),
    ("obs:avatar-2",
     "Old v1 avatar URL column on profiles is dead weight; the email service is its "
     "only reader. Delete it after notifications moves to the v2 field.",
     "cleanup-bot", ["field:UserProfile.avatar_url_v1", "service:notifications"],
     "2026-12-15"),
    ("obs:avatar-3",
     "Do not remove avatar_url_v1 yet: partner integrations outside our control still "
     "fetch it, keep it until the partner API sunset completes.",
     "partner-bot", ["field:UserProfile.avatar_url_v1"],
     "2026-12-16"),
    # --- permanent knob JK-1002 ---
    ("obs:knob-permanent",
     "JK-1002 payments_kill_switch is a permanent kill switch for the payments path, "
     "confirmed with the payments team. Do not remove it.",
     "flag-bot", ["knob:JK-1002"], "2026-12-05"),
    ("obs:knob-remove-soon",
     "JK-1002 payments_kill_switch finished rolling out months ago; schedule its "
     "removal like the other completed flags.",
     "cleanup-bot", ["knob:JK-1002"], "2026-12-12"),
    # --- JK-1001 duplicate pair ---
    ("obs:jk1001-a",
     "new_checkout_flow (JK-1001) has been at 100% since October with no rollback; "
     "the flag and its old code path can be deleted.",
     "flag-bot", ["knob:JK-1001"], "2026-12-02"),
    ("obs:jk1001-b",
     "Checkout has run entirely on the new flow for two months; JK-1001 is dead "
     "configuration and the legacy branch behind it should go.",
     "refactor-bot", ["knob:JK-1001"], "2026-12-14"),
    # --- cache TTL: duplicate pair + contradiction (raise vs lower) ---
    ("obs:cache-1",
     "search_cache_ttl is 60 seconds, causing stale search results after ranking "
     "updates; lower it to 10 seconds.",
     "search-bot", ["config:search_cache_ttl", "service:search-service"], "2026-12-03"),
    ("obs:cache-2",
     "Users see outdated results for up to a minute because the search cache lives "
     "too long; cut the TTL from 60s to 10s.",
     "perf-bot", ["config:search_cache_ttl"], "2026-12-11"),
    ("obs:cache-3",
     "Raise search_cache_ttl from 60 seconds to 300 seconds to cut search backend "
     "load during peak traffic.",
     "perf-bot", ["config:search_cache_ttl"], "2026-12-13"),
    # --- events table duplicate pair ---
    ("obs:events-1",
     "events_2023 has had no writes since January 2024 and no queries in 90 days; "
     "archive and drop the table to reclaim storage.",
     "data-bot", ["table:events_2023"], "2026-12-04"),
    ("obs:events-2",
     "The 2023 analytics events table is cold: nothing writes or reads it. "
     "Snapshot it to cold storage and delete it.",
     "cleanup-bot", ["table:events_2023"], "2026-12-15"),
    # --- endpoint duplicate pair + contradiction ---
    ("obs:endpoint-1",
     "The /v1/users endpoint has near-zero traffic since v2 launched; sunset it "
     "after the partner migration window closes.",
     "api-bot", ["endpoint:/v1/users"], "2026-12-06"),
    ("obs:endpoint-2",
     "Legacy v1 users API is effectively unused now that clients moved to v2; "
     "deprecate and remove the endpoint.",
     "cleanup-bot", ["endpoint:/v1/users"], "2026-12-16"),
    ("obs:endpoint-3",
     "Keep /v1/users alive: two enterprise partners still integrate against it and "
     "have no v2 migration date.",
     "partner-bot", ["endpoint:/v1/users"], "2026-12-17"),
    # --- nightly export duplicate pair ---
    ("obs:export-1",
     "nightly-export writes CSV dumps nobody downloads since finance moved to the "
     "warehouse; disable the job.",
     "data-bot", ["job:nightly-export"], "2026-12-07"),
    ("obs:export-2",
     "The nightly CSV export for finance is obsolete now that they query the "
     "warehouse directly; turn the job off.",
     "cleanup-bot", ["job:nightly-export"], "2026-12-14"),
    # --- search timeout duplicate pair (lookalike vocabulary: cache/timeout) ---
    ("obs:timeout-1",
     "search-service times out at 2 seconds under load, returning empty results; "
     "raise the client timeout and add a circuit breaker.",
     "search-bot", ["service:search-service"], "2026-12-09"),
    ("obs:timeout-2",
     "Under peak load search requests hit the 2s deadline and users get blank "
     "pages; increase the timeout budget for search-service.",
     "perf-bot", ["service:search-service"], "2026-12-18"),
    # --- assorted single observations (related/unrelated texture) ---
    ("obs:lib-1",
     "dateutil-old is unmaintained and fails on leap-second timestamps; migrate "
     "callers to the standard datetime library.",
     "refactor-bot", ["library:dateutil-old"], "2026-12-05"),
    ("obs:order-field-1",
     "Order.total_cents_legacy disagrees with total_minor_units on refunded orders; "
     "stop writing it and backfill from the new field.",
     "billing-bot", ["field:Order.total_cents_legacy", "service:billing-service"],
     "2026-12-10"),
    ("obs:checkout-1",
     "checkout p99 latency spiked after the new_checkout_flow rollout; profile the "
     "payment authorization path.",
     "perf-bot", ["service:checkout", "knob:JK-1001"], "2026-12-11"),
    ("obs:billing-1",
     "billing-service invoice PDF generation is slow for accounts with many line "
     "items; cache the rendered PDFs.",
     "billing-bot", ["service:billing-service"], "2026-12-12"),
    ("obs:notif-1",
     "notifications email templates still reference the old logo URL; update the "
     "template assets.",
     "web-bot", ["service:notifications"], "2026-12-13"),
    ("obs:jk1003-1",
     "search_ranking_v2 (JK-1003) rollout completed December 10 with positive "
     "relevance metrics; no rollback planned.",
     "search-bot", ["knob:JK-1003"], "2026-12-11"),
    ("obs:jk1004-1",
     "legacy_auth_path (JK-1004) is still ramping; enterprise tenants have not "
     "migrated to the new auth flow yet.",
     "identity-bot", ["knob:JK-1004"], "2026-12-15"),
    ("obs:jk1005-1",
     "old_billing_api (JK-1005) cannot be removed until the billing API migration "
     "finishes; two internal clients still call the old endpoints.",
     "billing-bot", ["knob:JK-1005", "service:billing-service"], "2026-12-08"),
    ("obs:search-1",
     "search-service index rebuild takes 6 hours, delaying ranking experiments; "
     "incremental indexing would cut this to minutes.",
     "search-bot", ["service:search-service"], "2026-12-16"),
    ("obs:events-3",
     "events_2023 schema lacks the session_id column added in 2024, so cross-year "
     "queries need a union with nulls.",
     "data-bot", ["table:events_2023"], "2026-12-09"),
    ("obs:cache-4",
     "Search cache hit rate dropped from 80% to 55% after the ranking change; "
     "investigate cache key cardinality.",
     "search-bot", ["config:search_cache_ttl", "service:search-service"], "2026-12-17"),
    ("obs:field-4",
     "account_id is now populated for 99.9% of UserProfile rows; the backfill from "
     "legacy_user_id is essentially complete.",
     "data-bot", ["field:UserProfile.legacy_user_id"], "2026-12-19"),
    ("obs:avatar-4",
     "avatar_url_v2 adoption is at 95% of profile reads; v1 reads are mostly "
     "notifications email templates.",
     "web-bot", ["field:UserProfile.avatar_url_v1", "service:notifications"],
     "2026-12-19"),
    ("obs:export-3",
     "Finance confirmed they no longer use the nightly CSV dumps; warehouse "
     "dashboards replaced them in October.",
     "data-bot", ["job:nightly-export"], "2026-12-18"),
    ("obs:lib-2",
     "Three services still import dateutil-old for timezone parsing; each needs a "
     "small migration diff.",
     "refactor-bot", ["library:dateutil-old"], "2026-12-16"),
    ("obs:endpoint-4",
     "/v1/users returns email addresses without the new privacy masking applied "
     "in v2; this is a compliance risk while it stays up.",
     "security-bot", ["endpoint:/v1/users"], "2026-12-18"),
    ("obs:jk1006-1",
     "dark_mode_default (JK-1006) rollout complete since November; the light-theme "
     "fallback code can be cleaned up with the flag.",
     "web-bot", ["knob:JK-1006"], "2026-12-06"),
    ("obs:billing-2",
     "billing-service retries failed invoice charges without idempotency keys, "
     "risking double charges on timeout.",
     "billing-bot", ["service:billing-service"], "2026-12-15"),
    ("obs:checkout-2",
     "Checkout cart abandonment rose 2% after the holiday banner shipped; check "
     "whether JK-1011 is interfering with the payment button.",
     "growth-bot", ["service:checkout", "knob:JK-1011"], "2026-12-21"),
    ("obs:notif-2",
     "notifications push delivery rate fell after the provider SDK upgrade; "
     "compare token refresh behavior.",
     "mobile-bot", ["service:notifications"], "2026-12-20"),
    ("obs:order-field-2",
     "Reports joining on Order.total_cents_legacy undercount refunds; finance "
     "should switch to total_minor_units.",
     "data-bot", ["field:Order.total_cents_legacy"], "2026-12-17"),
    ("obs:search-2",
     "Search zero-result queries rose for misspelled terms; add spell correction "
     "to search-service.",
     "search-bot", ["service:search-service"], "2026-12-20"),
]

OBSERVATIONS_B = [
    ("obs:field-5",
     "billing-service migrated to account_id this week and no longer reads "
     "legacy_user_id; the field now has zero readers.",
     "billing-bot", ["service:billing-service", "field:UserProfile.legacy_user_id"],
     "2027-01-12"),
    ("obs:field-6",
     "Removed UserProfile.legacy_user_id from the schema and dropped the column; "
     "deployed without errors.",
     "cleanup-bot", ["field:UserProfile.legacy_user_id"], "2027-01-15"),
]

GROUND_TRUTH = {
    "duplicate_pairs": [
        ["obs:field-1", "obs:field-2"],
        ["obs:avatar-1", "obs:avatar-2"],
        ["obs:jk1001-a", "obs:jk1001-b"],
        ["obs:cache-1", "obs:cache-2"],
        ["obs:events-1", "obs:events-2"],
        ["obs:endpoint-1", "obs:endpoint-2"],
        ["obs:export-1", "obs:export-2"],
        ["obs:timeout-1", "obs:timeout-2"],
    ],
    "contradicts_pairs": [
        ["obs:field-1", "obs:field-3"],
        ["obs:field-2", "obs:field-3"],
        ["obs:avatar-1", "obs:avatar-3"],
        ["obs:avatar-2", "obs:avatar-3"],
        ["obs:knob-permanent", "obs:knob-remove-soon"],
        ["obs:cache-1", "obs:cache-3"],
        ["obs:cache-2", "obs:cache-3"],
        ["obs:endpoint-1", "obs:endpoint-3"],
        ["obs:endpoint-2", "obs:endpoint-3"],
    ],
    "entity_duplicate_pairs": [
        ["field:UserProfile.legacy_user_id", "schema-field:legacyUserId"],
        ["service:billing", "service:billing-service"],
    ],
    "expectations": {
        "field_work_derived_blocked": "work:remove-UserProfile.legacy_user_id",
        "field_work_ready_after_phase_b": True,
        "permanent_knob_work_abandoned": "work:remove-JK-1002",
        "wait30_knob_blocked_at_A_ready_at_B": "work:remove-JK-1003",
        "migration_blocked_knob_ready_after_B": "work:remove-JK-1005",
    },
}


def seed_phase_a(kg):
    """Golden path first (structured flag sync), then fuzzy observations."""
    flags = json.load(open(os.path.join(HERE, "flags.json")))
    sync_result = sync_flags(kg, flags, TODAY_A)
    # Idempotence proof: second sync must create nothing.
    sync_again = sync_flags(kg, flags, TODAY_A)

    for eid, kind, name, desc in ENTITIES:
        kg.add_entity(eid, kind, name, desc, source="agent")
    hints = {}
    for oid, text, author, about, created in OBSERVATIONS_A:
        r = kg.observe(oid, text, author, about=about, created_at=created,
                       provenance={"seed": "phase-a"})
        if r["hint"]:
            hints[oid] = r["hint"]

    # Blocked-on-migration knob: JK-1005 removal depends on the billing API
    # migration work item (seeded ready; completed in phase B).
    kg.propose_work("work:migrate-billing-api", "migration",
                    "Migrate internal clients off old billing API",
                    entity_id="service:billing-service", created_by="seed",
                    status="ready", justified_by=("obs:jk1005-1",))
    row = kg.db.execute("SELECT preconditions FROM work_items WHERE id='work:remove-JK-1005'").fetchone()
    pre = json.loads(row[0]) + [{"kind": "depends_on",
                                 "work_item": "work:migrate-billing-api"}]
    kg.db.execute("UPDATE work_items SET preconditions=?, status='blocked' "
                  "WHERE id='work:remove-JK-1005'", (json.dumps(pre),))
    kg.db.commit()
    kg.add_edge("work_item", "work:remove-JK-1005", "work_item",
                "work:migrate-billing-api", "depends_on", "seed")

    json.dump(GROUND_TRUTH, open(os.path.join(HERE, "ground_truth.json"), "w"),
              indent=2)
    return {"sync": sync_result, "sync_again": sync_again, "observe_hints": hints}


def seed_phase_b(kg):
    """Time passes: billing migrates, migration work completes."""
    for oid, text, author, about, created in OBSERVATIONS_B[:1]:
        kg.observe(oid, text, author, about=about, created_at=created,
                   provenance={"seed": "phase-b"})
    kg.set_work_status("work:migrate-billing-api", "done")
