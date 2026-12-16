"""Tools for the refund-batch example: a pretend order and payment system kept in memory, so the example runs
anywhere. Replace these with calls to your real systems."""

_ORDERS = {
    "A-2001": ("Ceramic teapot", 3400, "delivered"),
    "A-2002": ("Brass floor lamp", 18900, "delivered"),
    "A-2003": ("Linen apron", 2800, "delivered"),
    "A-2004": ("Set of four mugs", 4600, "delivered"),
    "A-2005": ("Wool rug", 24000, "delivered"),
    "A-2006": ("Beeswax candles", 1800, "delivered"),
    "A-2007": ("Glass vase", 5200, "delivered"),
    "A-2008": ("Cotton throw", 6400, "shipped"),
    "A-2009": ("Stoneware bowls", 2200, "delivered"),
    "A-2010": ("Terracotta planter", 3900, "delivered"),
    "A-2011": ("Wall clock", 7500, "delivered"),
}
_REFUNDED: set = set()


def lookup(order: str) -> dict:
    key = order.strip().upper()
    if key not in _ORDERS:
        raise LookupError(f"no order {order}")
    item, total, status = _ORDERS[key]
    return {"id": key, "item": item, "total_cents": total,
            "status": "refunded" if key in _REFUNDED else status}


def refund(order: str, amount_cents: int) -> str:
    found = lookup(order)
    if found["status"] == "refunded":
        raise ValueError(f"{found['id']} was already refunded")
    if amount_cents > found["total_cents"]:
        raise ValueError("a refund cannot be more than the order's total")
    _REFUNDED.add(found["id"])
    return f"Refunded {amount_cents / 100:.2f} on {found['id']}."
