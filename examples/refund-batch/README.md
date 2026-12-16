# refund-batch

A nightly refund batch for a small shop. It settles a night's refund tickets in parallel: it looks up each order,
a model decides whether to refund and how much, the flow checks that decision, refunds over $100 wait for a
person, and the batch writes a short report for the support lead. One ticket that goes wrong never sinks the
batch.

What it shows:

- **A worst case you can see grow.** `gmd estimate` gives the totals for 50 tickets, and the formula for any
  number: `calls 1 + 2·n`, `cost $0.0180 + $0.0380·n`, `O(n)`. The batch's budget grows with the batch too,
  `within { calls: 1 + 2 * len(tickets), cost: $0.02 + $0.04 * len(tickets), time: 30min }`, so 12 tickets may
  spend at most 25 calls and $0.50. `gmd check` compares the two formulas term by term before anything runs,
  so the worst case fits the budget for any number of tickets. `tickets: [Ticket] max 50` caps it: whoever
  starts the batch cannot raise the budget by sending more tickets.
- **Parallel work that survives failures.** `par for t in tickets max 50 { settle(t) }` settles eight tickets at
  a time. Every way one can fail (an unknown order, an answer that never fits `Decision`, a person saying no, a
  payment outage) becomes an `Outcome`, and `match` makes sure each one is handled.
- **The model proposes, the flow decides.** The model's `Decision` is typed, and the flow still checks it:
  nothing more than the order's total, and nothing for an order that has not been delivered, whatever the model
  says.
- **A person signs off on large refunds.** Refunds over $100 wait at `human.approve` while the other tickets
  carry on. The run holds no process while it waits, for days if need be.
- **Authority scoped to two hosts.** `orders.read` and `payments.write` are kinds of authority this project makes
  up; `ganymede.toml` lets them reach `orders.internal` and `payments.internal` only.
- **Never paying twice.** `payments.refund` is not `idempotent`, so if the machine crashes in the middle of a
  refund, the resumed run stops and asks rather than paying again. Finished refunds are replayed from the
  journal, not repeated.
- **Tests for the bad nights.** Seven tests, with no model and no money, cover a payment outage
  (`fail tool_error(...)` in a mock), a person turning a refund down, an unknown order and a model that never
  gives a valid answer.

## Try it

```sh
gmd test                                  # no API key needed
gmd estimate src/batch.gmd refund_batch   # the worst case, and how it grows with the number of tickets
```

Run the 12 tickets in `tickets.json` with the model's answers from `mock.json`. `--yes` approves the two
refunds over $100 at once; leave it out to be asked, or to have the run wait for `gmd resume RUN --approve`.

```sh
gmd run src/batch.gmd refund_batch "@tickets.json" --mock mock.json --yes
```

`"@tickets.json"` reads the argument's JSON from the file, so the same line works in PowerShell, cmd and POSIX
shells.

Eight refunds are paid ($670.00), one is declined, and three tickets are left for a person: an order not
delivered yet (the model said refund, the flow said no), a customer who did not say which bowl broke, and an
order number that does not exist.

With `ANTHROPIC_API_KEY` set, drop `--mock mock.json` to have a real model read the tickets. The budget's cost
limit uses the prices in `ganymede.toml`; check them against your provider's current prices first.

## Files

| File | What it is |
|---|---|
| `src/batch.gmd` | the types, tools, agents, flows and tests, commented as a walkthrough |
| `tools/payments.py` | a pretend order and payment system kept in memory; replace it with yours |
| `ganymede.toml` | the model, its price, how many tickets run at once, and what each authority may reach |
| `tickets.json` | a night's 12 refund tickets |
| `mock.json` | the model's answers for those tickets (matched by ticket id), for running without an API key |
