"""Tools for the refund-desk example: a pretend order system kept in memory, so the example runs anywhere.
Replace these with calls to your real order system."""

_ORDERS = {
    "A-1042": {"id": "A-1042", "item": "Ceramic teapot", "total_cents": 3400, "status": "delivered"},
    "A-1043": {"id": "A-1043", "item": "Linen apron", "total_cents": 2800, "status": "shipped"},
}


def lookup(order: str) -> dict:
    found = _ORDERS.get(order.strip().upper())
    if found is None:
        raise LookupError(f"no order {order}")
    return found


def refund(order: str, amount_cents: int) -> str:
    found = lookup(order)
    if amount_cents > found["total_cents"]:
        raise ValueError("a refund cannot be more than the order's total")
    return f"Refunded {amount_cents / 100:.2f} on {found['id']}."
