# checkout

Sells one product with a BUY link. The run makes a Stripe Checkout link that carries its own id, shows the link
while it waits, and finishes when Stripe's webhook says the checkout was paid. It waits up to a day, saved in the
journal, with no process kept running. Then it checks what was paid against the price and thanks the buyer.

What it shows:

- **A BUY link that finds its way back**: `checkout_link(offer, run.id())` gives Stripe the run's id as the
  session's `client_reference_id`, and Stripe sends it back with the payment.
- **Showing a value while waiting**: `event.wait("paid", 24h, url)` keeps waiting for the payment, and the waiting
  run gives the link as `awaiting.asking.show`, so the page that started it can send the buyer there.
- **Stripe's webhooks, as Stripe signs them**: the `stripe-paid` hook in `ganymede.toml` has
  `signature = "stripe"`. It checks the `Stripe-Signature` header and sends each Stripe event to the run once, even
  when Stripe retries it.
- **Money stays out of the model's hands**: prices are in `tools/shop.py`, the flow calls `checkout_link` itself
  (no agent can), and the amount Stripe reports is checked against the price before anyone is thanked.
- **Network scoped to one host**: `checkout_link` needs the network, and the flow lets it reach `api.stripe.com`
  and nothing else.

## Try it

```sh
gmd test                                         # no API key needed
gmd run src/checkout.gmd buy teapot --mock mock.json
```

The run quotes the teapot, makes a pretend link (no Stripe key is set), prints it under `showing:`, and suspends
to wait for the payment. Send what Stripe would, with the run id it printed:

```sh
gmd signal RUN_ID paid '{"id": "cs_test_1", "amount_total": 3400, "currency": "usd", "payment_status": "paid"}' --mock mock.json
```

The run resumes, replays the link without making a new one, checks the amount and prints a thank-you note.

## With Stripe (test mode)

1. Put a test key in the environment: `STRIPE_SECRET_KEY=sk_test_...`. `ganymede.toml` lists it under
   `[host] env`, so the tool can see it and nothing else can. `checkout_link` then creates real Checkout
   Sessions, with the run id as `client_reference_id` and as the idempotency key.
2. Start the server: `gmd serve`. Start a run with `POST /runs` (flow `buy`, args `["teapot"]`), then read
   `GET /runs/RUN_ID`: `awaiting.asking.show` is the BUY link to send the buyer to.
3. In Stripe, add a webhook endpoint at `https://YOUR-HOST/hooks/stripe-paid` that sends only
   `checkout.session.completed`, and put its signing secret in `STRIPE_WEBHOOK_SECRET`. For local testing,
   `stripe listen --forward-to localhost:8787/hooks/stripe-paid` prints a secret to use.
4. Pay with Stripe's test card. The webhook wakes the run, and `GET /runs/RUN_ID` shows the thank-you note.

Set `ANTHROPIC_API_KEY` for a real thank-you note instead of the scripted one in `mock.json`.

## Files

| File | What it is |
|---|---|
| `src/checkout.gmd` | the types, event, tools, agent, flow and tests |
| `tools/shop.py` | the catalog and the Stripe Checkout call (a pretend link without a key) |
| `mock.json` | a scripted thank-you note, for running without an API key |
| `ganymede.toml` | project settings and the Stripe webhook |
