"""Old CSV export. Nothing imports this module anymore."""


def export_orders_csv_v1(orders):
    lines = ["id,total"]
    for order in orders:
        lines.append(f"{order['id']},{order['total_cents']}")
    return "\n".join(lines)
