"""Tools for the deep-agent example: a pretend shop kept in files under data/. Replace these with calls to your real
ticket, order and payment systems."""
import json
from pathlib import Path

DATA = Path("data")


def ticket(id: str) -> dict:
    return json.loads((DATA / "tickets" / f"{id}.json").read_text(encoding="utf-8"))


def order(order: str) -> dict:
    orders = json.loads((DATA / "orders.json").read_text(encoding="utf-8"))
    if order not in orders:
        raise LookupError(f"no order {order}")
    return {"id": order, **orders[order]}


def refund(order: str, amount_cents: int) -> str:
    """Pretend to pay, and leave a record. Mode "x" fails if the record exists, so an order is refunded once however
    many runs ask. With a real payment provider, send the order id as its idempotency key instead."""
    record = DATA / "refunds" / f"{order}.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(record, "x", encoding="utf-8") as f:
            json.dump({"order": order, "amount_cents": amount_cents}, f)
    except FileExistsError:
        raise ValueError(f"{order} was already refunded") from None
    return f"Refunded {amount_cents / 100:.2f} on {order}."
