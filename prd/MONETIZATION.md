# ganymede-flow — Monetization strategy

| | |
|---|---|
| **Status** | Proposed — a strategy for discussion, not a commitment |
| **Written** | 2026-12-13, against release 1.6.3 |
| **Related** | [PRD.md](PRD.md) (NG4: the open packages are not a hosted service) |

## Summary

Keep the engine fully open and earn from what turns a flow into a finished business process: integrations,
approvals, hosting and help. ganymede-flow is Apache 2.0 and run as a community project, so the code itself
cannot be fenced off, and trying would cost the trust that brings users in. What can be sold is **outcomes with
guarantees**: the properties the checker proves before a run starts.

**Ground rules**

1. Nothing that is free today moves behind a paywall. The compiler, runtime, CLI, `gmd serve`, language
   server, playground and VS Code extension stay open.
2. Paid work lives in separate repositories and packages. The open packages never depend on them.
3. The compatibility promises from 1.0 (language version, journal format, Python API, HTTP API) bind paid
   products too: a paid add-on never forks a stable interface.

## Where the value is

Many tools call an LLM. ganymede-flow is different in what it can promise **before** a run:

- the worst-case cost and time (`gmd estimate`, `within { … }`),
- what each agent and tool may touch (capabilities that only shrink),
- that a person signs off at the risky step (`await human.approve`),
- that a run survives a crash and never pays twice for finished work (the journal).

These promises are worth most where a mistake costs money or brings an auditor. That is who pays.

## Use cases, best fit first

| Use case | Who pays | Why the guarantees matter | Starting point |
|---|---|---|---|
| Invoice / accounts-payable intake | Finance teams, bookkeeping firms | Sums checked, payment waits for approval, full audit trail | [examples/invoice-intake](../examples/invoice-intake) |
| Refunds and credits | E-commerce and SaaS support | Each refund approved by a person; never refunded twice | [examples/refund-desk](../examples/refund-desk) |
| Support triage | Support teams | Typed tickets go straight into the helpdesk; known cost per ticket | support-triage in the playground |
| Insurance claims, KYC / onboarding | Insurance, fintech | Proof of human oversight; every step on record | to build |
| Purchase approvals, first-pass contract review | Operations, legal | Runs that wait days for a sign-off | to build |
| PR review, incident triage | Engineering teams | Lower willingness to pay; best for adoption, not revenue | [examples/pr-review](../examples/pr-review) |

## Income streams, in the order to start them

### 1. Done-for-you builds (first revenue, weeks)

A fixed-price offer such as "your first production flow in two weeks": spec, flows, tests, tools and a
deployment. `gmd generate` and the Claude Code plugin make this fast. Every engagement yields a case study and
a candidate flow pack.

### 2. Flow packs (recurring)

A pack is a vertical, ready to run: flows, tools for real systems (Stripe, Zendesk, Xero / QuickBooks, Jira),
tests, mocks, and its worst-case cost on the label. Sell it as a yearly subscription for **updates, connector
upkeep and support**. The code can be Apache 2.0 too; the subscription is for keeping it working.

### 3. Team features (open core)

Paid add-ons for teams that run flows for a business, all in a separate package:

- an approval inbox with Slack, Teams and email, approver roles, and SSO;
- audit-log export shaped for SOC 2 and for the EU AI Act's human-oversight requirements;
- managed operations around the open PostgreSQL journal (backups, upgrades, monitoring), which itself stays free;
- a cost dashboard across runs and flows.

### 4. Hosted runtime (highest ceiling, most work)

A managed service that runs flows, keeps the journal, sends webhooks and hosts the approval inbox. Priced per
run plus approver seats. This is a separate commercial product; the open `gmd serve` stays self-hosted
(PRD NG4).

### 5. Sponsorship and training

GitHub Sponsors, and workshops such as "agents you can audit". Small money, but it builds credibility.

## Pricing against the value of a flow

Price against the work a flow replaces, not against API calls. The strongest line is a comparison the checker
backs: *this flow costs at most $X per invoice, proven before it runs; doing it by hand costs $Y.* Charge per
processed item or per flow per month, at a small share of the labour saved. Every case study reports three
numbers: worst-case cost, actual cost and hours saved.

## Promotion, one use case at a time

- **A page per use case**: the problem, a playground link that runs it in the browser, the worst-case cost,
  and a next step ("get the pack" / "book a build"). The playground is the best asset; give it a paid next step.
- **Writing about real failures**: "My agent refunded a customer twice", "What does this agent cost at worst?",
  "Human oversight in 20 lines". Then Show HN, r/Python, r/LocalLLaMA, and Python and AI-engineering
  newsletters.
- **Distribution already in hand**: the Claude Code plugin marketplace (`/ganymede-flow:new-project`). Add a
  starter per vertical there.
- **Honest comparison pages**: ganymede-flow vs LangGraph, vs Temporal plus an LLM SDK, vs n8n — including
  where each fits better.
- **Talks** at PyCon and AI-engineering meetups, built on the wait → crash → resume → never pay twice demo.

## Protect the option early

- **Register the trademark** "ganymede-flow". Under Apache 2.0 the name is the only moat against someone else
  hosting the code under it.
- **Settle contributor terms** (DCO or CLA) before any paid product exists, and keep paid code in separate
  repositories either way.
- **Measure without telemetry**: PyPI downloads, playground visits, plugin installs and inbound build
  requests. Paid inquiries are the signal that counts.

## Sequence

| When | Do | Learn |
|---|---|---|
| Months 0–3 | Done-for-you builds; one or two flow packs (invoices, refunds) | Will anyone pay, and for which vertical? |
| Months 3–9 | Approval inbox and audit export as paid team features | Do teams pay for operating flows, not just building them? |
| After that | Hosted runtime, if the earlier steps showed demand | Is there a business beyond services? |
