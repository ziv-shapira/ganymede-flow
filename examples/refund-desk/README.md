# refund-desk

A support assistant for a small shop. It looks up orders and can issue refunds, but a person approves every
refund before it happens. It remembers each customer's conversation, and once a customer has had three
refunds, a person writes the reply instead.

What it shows:

- **Approval on a tool**: `orders.refund` is marked `approval`, so every refund the model asks for waits until
  a person has seen the order and amount it chose. A rejected refund does not run, and the assistant is told
  it was declined.
- **Limits the model cannot get around**: `amount_cents: Int in 1..50000` caps any single refund at $500.
- **Memory and state per customer**: `memory 20 per thread` keeps the conversation going across runs, and
  `state customer: Customer per thread` counts each customer's refunds.
- **Capabilities you define**: `orders.read` and `orders.write` are kinds of authority this project makes up.
  `ganymede.toml` says what each may touch.
- **Asking a person**: `human.ask` hands the fourth refund request to a person. The run waits for their reply,
  for days if need be.

## Try it

```sh
gmd test                                  # no API key needed
gmd run src/desk.gmd help "Order A-1042 arrived broken" --thread customer-7 --mock mock.json --yes
```

With `--mock`, the assistant's answer comes from `mock.json`. With `ANTHROPIC_API_KEY` set instead, drop
`--mock mock.json --yes`. The model then looks the order up, and the run asks you before it refunds anything.
Run it again with the same `--thread` and it remembers the conversation:

```sh
gmd run src/desk.gmd help "Order A-1042 arrived broken" --thread customer-7
gmd run src/desk.gmd help "Can I get the money back?" --thread customer-7
gmd threads show customer-7               # the conversation and the refund count
```

## Files

| File | What it is |
|---|---|
| `src/desk.gmd` | the types, state, tools, agent, flow and tests |
| `tools/orders.py` | a pretend order system kept in memory; replace it with yours |
| `ganymede.toml` | what `orders.read` and `orders.write` may touch, and when to forget a customer |
| `mock.json` | a scripted answer, for running without an API key |
