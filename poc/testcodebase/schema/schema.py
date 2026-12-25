"""Schema definitions for the shop platform (test codebase)."""

ORDERS = {
    "id": "int",
    "account_id": "int",
    "status": "enum:pending|paid|shipped|cancelled",
    # DEPRECATED 2025-11: superseded by `status` enum. Nothing writes
    # this anymore. Safe to drop once reporting stops reading it.
    "legacy_status_code": "int",
    # Active: region code used for tax jurisdiction. Despite the name
    # this is NOT deprecated; billing and tax reporting depend on it.
    "legacy_region_code": "str",
    "total_cents": "int",
}

USER_PROFILE = {
    "id": "int",
    "account_id": "int",
    # DEPRECATED 2026-02: superseded by account_id. Still read by
    # billing-service for invoice lookups. Remove after billing
    # migrates to account_id.
    "legacy_user_id": "int",
    "email": "str",
}
