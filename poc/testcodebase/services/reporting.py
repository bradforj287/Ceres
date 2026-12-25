"""Nightly reporting export."""


def nightly_export(orders):
    rows = []
    for order in orders:
        rows.append({
            "id": order["id"],
            # Only remaining reader of the deprecated legacy_status_code.
            "status_code": order["legacy_status_code"],
            "region": order["legacy_region_code"],
        })
    return rows
