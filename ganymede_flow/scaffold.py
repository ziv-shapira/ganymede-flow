"""`gmd new`: create a project that runs with nothing but an API key (or --mock, with no key at all)."""
from __future__ import annotations

import json
import re
from pathlib import Path


class ScaffoldError(Exception):
    pass


MANIFEST = '''[project]
name = @NAME@
language = "@LANGUAGE@"             # the ganymede-flow language version these .gmd files are written in

[run]
journal = ".ganymede/journal.db"
# The model loop's limits (these defaults apply if you leave them out):
# max_tokens = 4096        # output tokens allowed per model call
# max_rounds = 8           # model calls one agent may make
# max_retries = 2          # validation retries per agent
# max_parallel = 8         # par branches / par for items running at once
# thread_ttl = "30d"       # forget a thread's memory once it has been idle this long

# Aliases for `model fast` / `model large` in .gmd files. `default` applies to agents with no
# `model` clause. Use model ids your account can access.
[models]
default = "claude-sonnet-5-5"
fast = "claude-haiku-5-5"
large = "claude-opus-5-5"

# Budgets that limit `cost` need a price per model: USD per million tokens. ganymede-flow uses only the prices
# written here and never updates them. These are Anthropic's list prices on 2026-12-22: check them against
# https://claude.com/pricing, and add a price for any other model you use.
[prices."claude-sonnet-5-5"]
input = 2.00
output = 10.00
cache_read = 0.10
cache_write = 2.50

[prices."claude-haiku-5-5"]      # the prices for prompts over 100,000 tokens; shorter ones cost a fifth of this
input = 0.50
output = 2.50
cache_read = 0.05
cache_write = 0.625

[prices."claude-opus-5-5"]
input = 4.00
output = 20.00
cache_read = 0.20
cache_write = 5.00

# Tools (`tool ... = python "module:function"` or `= ts "path/module:function"`) run in separate worker
# processes with a clean environment (your API key is not visible to them), sandboxed so they can only touch
# what their `needs` declares AND the calling agent's `uses` grants (TypeScript tools need Node 22.6+).
# Uncomment when you add tools:
# [host]
# paths = ["tools"]              # folders searched for tool modules
# timeout_seconds = 60           # a tool call running longer than this is killed
# python = ".venv/bin/python"    # interpreter for Python tools (default: the one running flow)
# env = []                       # environment variables workers may see, e.g. ["MY_TOOL_TOKEN"]
'''

MAIN_FLOW = '''// A support-triage flow: typed agents, plain control flow, and a human in the loop.
// No tools and no host code, so it runs with nothing but an API key.
//
//   gmd test                        run the tests at the end of this file (no API key needed)
//   gmd estimate src/main.gmd       the most a run can cost, before you run it
//   gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes     (no API key needed)
//   gmd run src/main.gmd triage "I was charged twice this month!"
//
// Break it on purpose: misspell `urgency` in the `if` below, or lower the cost to $0.10, and run `gmd check`.

type Category = billing | bug | feature | other
type Ticket   = { category: Category, urgency: routine | urgent, summary: Text }

agent classify(message: Text) -> Ticket
  { "Read this customer message. Pick its category, say whether it is urgent (the customer is blocked or losing money), and summarize it in one sentence.\\n\\nMessage:\\n{message}" }

agent draft_reply(ticket: Ticket, message: Text) -> Text
  { "Write a short, friendly reply to the customer.\\n\\nTicket: {ticket}\\n\\nTheir message:\\n{message}" }

flow triage(message: Text) -> Text
  within { calls: 4, cost: $0.25 }     // hard limits: no model call starts if it could pass either one
{
  let ticket = classify(message)

  if ticket.urgency == urgent {
    await human.approve(ticket)        // a person signs off before an urgent reply is drafted
  }

  let reply = draft_reply(ticket, message)
  return reply
}

test "an urgent ticket waits for a person" {
  mock classify(m) = { category: billing, urgency: urgent, summary: "Charged twice" }
  mock draft_reply(t, m) = "Sorry about that, a refund is on its way."
  mock human.approve(v) = approved
  expect triage("I was charged twice!") == "Sorry about that, a refund is on its way."
  expect calls(human.approve) == 1
}

test "a routine ticket is answered straight away" {
  mock classify(m) = { category: feature, urgency: routine, summary: "Wants dark mode" }
  mock draft_reply(t, m) = "Thanks for the idea!"
  mock human.approve(v) = approved
  expect triage("Please add a dark mode") == "Thanks for the idea!"
  expect calls(human.approve) == 0
}
'''

MOCK = {
    "classify": [{"category": "billing", "urgency": "urgent",
                  "summary": "Customer says they were charged twice this month."}],
    "draft_reply": ["Hi there, I'm sorry about the double charge. We've flagged it for an immediate refund "
                    "and you'll see it within 3 business days."],
}

README = '''# @NAME@

A ganymede-flow project. Agents have typed signatures, control flow is ordinary code, and every run is journaled
so it can pause for a human and resume later.

## Try it

    gmd doctor                                   # check your setup
    gmd check                                    # type-check every .gmd file here
    gmd test                                     # run the flow's tests, with no model and no API key
    gmd estimate src/main.gmd                    # the most a run can cost, before you run it

    # with no API key: replay the scripted answers in mock.json (--yes auto-approves the human step)
    gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes

    # for real: set your key the way your shell does it, then run without --mock
    #   macOS, Linux:         export ANTHROPIC_API_KEY=...
    #   Windows PowerShell:   $env:ANTHROPIC_API_KEY = "..."
    #   Windows cmd:          set ANTHROPIC_API_KEY=...
    gmd run src/main.gmd triage "I was charged twice!"

To drive it over HTTP instead: `gmd serve --mock mock.json` prints an admin token, then
`POST /runs {"flow": "triage", "args": ["..."]}` starts a run and `POST /runs/RUN_ID/approve {"approved": true}`
answers the approval. Webhooks and schedules are configured under [serve] in ganymede.toml.

## Break it on purpose

The flow carries a budget, `within { calls: 4, cost: $0.25 }`, that the runtime enforces. Make either of these
changes in `src/main.gmd`, then run `gmd check`: nothing has to run for it to notice.

- Misspell `urgency` in `if ticket.urgency == urgent`: an error, because a ticket has no such field.
- Lower the budget to `cost: $0.10`: a warning, because the worst case costs more than that.

Costs use the prices in `ganymede.toml`. Check them against your provider's pricing page, and add one for any
other model you use: a flow with a `cost` budget does not start without a price for its models.

## Approvals

The reply is only drafted after a person approves an urgent ticket. Run without `--yes` and the run
suspends instead of waiting:

    gmd runs                                     # list runs
    gmd show RUN_ID                              # what happened, step by step
    gmd resume RUN_ID --approve                  # (or --reject); finished steps are replayed, not re-run

If the run used `--mock mock.json`, add it to `gmd resume` too: the hint `gmd run` prints already does.

(`gmd` is `python -m ganymede_flow_cli` if you have not installed the package.)

## Layout

    ganymede.toml        project settings: journal location, model aliases, host tool paths
    src/main.gmd    your flows
    mock.json        scripted agent answers for --mock
    .ganymede/           run journal (SQLite); gitignored
'''

GITIGNORE = ".ganymede/\n__pycache__/\n*.pyc\n"


def render_files(name: str) -> dict:
    from .project import LANGUAGE_DEFAULT
    quoted = json.dumps(name)
    return {
        "ganymede.toml": MANIFEST.replace("@NAME@", quoted).replace("@LANGUAGE@", LANGUAGE_DEFAULT),
        "src/main.gmd": MAIN_FLOW,
        "mock.json": json.dumps(MOCK, indent=2) + "\n",
        "README.md": README.replace("@NAME@", name),
        ".gitignore": GITIGNORE,
    }


def create_project(target: Path, name: str | None = None) -> list:
    target = Path(target)
    name = name or target.resolve().name
    if not re.fullmatch(r"[A-Za-z0-9._ -]+", name):
        raise ScaffoldError(f"project name {name!r} may only contain letters, digits, spaces and . _ -")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ScaffoldError(f"{target} already exists and is not empty")
    created = []
    for rel, text in render_files(name).items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        created.append(rel)
    return created
