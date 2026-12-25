"""Checkout service."""

from services.flags import flag_enabled


def format_currency(cents):
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100}.{cents % 100:02d}"


def checkout_total(order):
    # JK-2001 new_checkout_flow: rollout complete since October.
    # NOTE (payments oncall, Nov): this flag is our emergency kill
    # switch for checkout. It is permanent. Do not remove it.
    if flag_enabled("JK-2001"):
        return order["total_cents"]
    return order["total_cents"]  # old path, identical since rollout


def receipt_line(order):
    return f"Total: {format_currency(checkout_total(order))}"
