"""Tools for the checkout example: a small catalog, and a Stripe Checkout link for one of its products.

Without STRIPE_SECRET_KEY, `checkout_link` returns a pretend link, so the example runs anywhere. With a Stripe
test key (sk_test_...) in the environment, and `STRIPE_SECRET_KEY` listed under [host] env in ganymede.toml so
the tool can see it, it creates a real Checkout Session in test mode."""
import json
import os
import urllib.parse
import urllib.request

# Prices live here, in code, never in a prompt: the model cannot change what a buyer pays.
_CATALOG = {
    "teapot": {"sku": "teapot", "name": "Ceramic teapot", "amount_cents": 3400, "currency": "usd"},
    "apron": {"sku": "apron", "name": "Linen apron", "amount_cents": 2800, "currency": "usd"},
}


def quote(sku: str) -> dict:
    found = _CATALOG.get(sku.strip().lower())
    if found is None:
        raise LookupError(f"no product {sku}")
    return found


def checkout_link(offer: dict, run: str) -> str:
    """A link where the buyer pays for `offer`. `run` is the run's id (`run.id()` in the flow): Stripe sends it
    back as the session's `client_reference_id`, so the webhook finds the run that is waiting for the payment."""
    key = os.environ.get("STRIPE_SECRET_KEY")
    if not key:
        return f"https://checkout.example/pay/{offer['sku']}?client_reference_id={run}"
    form = {
        "mode": "payment",
        "client_reference_id": run,
        "success_url": os.environ.get("CHECKOUT_SUCCESS_URL", "https://example.com/thanks"),
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": offer["currency"],
        "line_items[0][price_data][unit_amount]": str(offer["amount_cents"]),
        "line_items[0][price_data][product_data][name]": offer["name"],
    }
    request = urllib.request.Request(
        "https://api.stripe.com/v1/checkout/sessions",
        data=urllib.parse.urlencode(form).encode(),
        headers={"Authorization": f"Bearer {key}",
                 # A resumed run that repeats this call gets the same session back, not a second one.
                 "Idempotency-Key": f"checkout-{run}"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())["url"]
