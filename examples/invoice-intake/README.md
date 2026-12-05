# invoice-intake

Reads a supplier's invoice and checks that its lines add up to the total. If they don't, a person corrects the
invoice or turns it down. Someone then signs off, and the run waits up to a week for the payment to be
confirmed. While it waits, it is saved in the journal and no process is kept running.

What it shows:

- **Documents**: `read_invoice(invoice: Document)` is given the file itself, here a text file (a PDF works the
  same way).
- **File access limited to one folder**: the agent may read files under `inbox/` and nothing else.
- **Checking the model's work in the flow**: plain arithmetic over the extracted lines, compared with the
  printed total.
- **A person can correct the value**: `human.review` returns `edited(fixed)` when the person changes the
  invoice, and the fixed invoice is the one that gets paid.
- **Waiting for an outside event**: `event.wait("payment_sent", 7d)` returns `received(payment)` or
  `timed_out`, and the flow must handle both.

## Try it

```sh
gmd test                                  # no API key needed
gmd run src/intake.gmd intake inbox/acme-1042.txt --mock mock.json --yes
```

The run reads the invoice, finds that it adds up, is approved (`--yes`), and suspends to wait for the payment.
Send the payment event with the run id it printed:

```sh
gmd signal RUN_ID payment_sent '{"reference": "WIRE-88", "amount_cents": 51000}' --mock mock.json
```

The run resumes, replays the steps it already finished without calling the model again, and prints
`1042 paid (WIRE-88)`. With `ANTHROPIC_API_KEY` set, leave out `--mock mock.json` (and `--yes`, to approve the
invoice yourself). Under `gmd serve`, a webhook from your bank or payment system can send the event instead.

## Files

| File | What it is |
|---|---|
| `src/intake.gmd` | the types, event, agent, flow and tests |
| `inbox/acme-1042.txt` | a sample invoice |
| `mock.json` | a scripted answer, for running without an API key |
| `ganymede.toml` | project settings |
