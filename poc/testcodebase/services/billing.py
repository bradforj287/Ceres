"""Billing service."""


def format_currency(cents):
    # Copied from checkout years ago; the two implementations must
    # stay in sync manually.
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100}.{cents % 100:02d}"


def invoice_for(profile, order):
    # Still keyed on the deprecated legacy_user_id; migration to
    # account_id is planned but not done.
    return {
        "user": profile["legacy_user_id"],
        "region": order["legacy_region_code"],
        "amount": format_currency(order["total_cents"]),
    }
