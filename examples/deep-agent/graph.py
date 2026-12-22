"""The same `refund` flow as a step of a LangGraph graph, with the approval asked by the graph.

    python graph.py T-101              settle a ticket
    python graph.py T-102              over $100: prints the question and exits
    python graph.py T-102 --approve    answer it, now or after a restart (or --reject)
    python graph.py T-102 --mock       the flow's decisions come from mock.json (no API key needed)"""
import argparse
import json
from pathlib import Path
from typing import TypedDict

import ganymede_flow
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

HERE = Path(__file__).resolve().parent


class State(TypedDict, total=False):
    ticket: str
    run_id: str
    waiting: bool
    outcome: dict


def build(app: ganymede_flow.Project, checkpointer):
    def after(run) -> dict:
        # value() raises if the run failed, so the graph's step fails too
        return {"run_id": run.run_id, "waiting": run.suspended, "outcome": None if run.suspended else run.value()}

    def refund(state: State) -> dict:
        return after(app.run("refund", state["ticket"]))

    # A step of its own: LangGraph runs a step again from its top after an interrupt, so starting the run and asking
    # in one step would start a second run, and leave the first one waiting for an approval it could still get.
    def ask_person(state: State) -> dict:
        approved = interrupt(app.get(state["run_id"]).awaiting["asking"])
        return after(app.resume(state["run_id"], approve=approved, by="graph.py"))

    def next_step(state: State) -> str:
        return "ask_person" if state["waiting"] else END

    graph = StateGraph(State)
    graph.add_node("refund", refund)
    graph.add_node("ask_person", ask_person)
    graph.add_edge(START, "refund")
    graph.add_conditional_edges("refund", next_step, ["ask_person", END])
    graph.add_conditional_edges("ask_person", next_step, ["ask_person", END])
    return graph.compile(checkpointer=checkpointer)


def settle(graph, ticket: str, approve: bool | None = None) -> dict:
    """The ticket's outcome, or the question a person must answer first."""
    config = {"configurable": {"thread_id": ticket}}        # one conversation per ticket
    waiting = graph.get_state(config).interrupts
    if waiting and approve is None:
        return {"waiting_for_a_person": waiting[0].value}    # already asked: do not start another run
    if not waiting and approve is not None:
        raise SystemExit(f"{ticket} is not waiting for an answer")
    result = graph.invoke(Command(resume=approve) if waiting else {"ticket": ticket}, config)
    asked = graph.get_state(config).interrupts
    return {"waiting_for_a_person": asked[0].value} if asked else result["outcome"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ticket")
    answer = parser.add_mutually_exclusive_group()
    answer.add_argument("--approve", dest="approve", action="store_true", default=None)
    answer.add_argument("--reject", dest="approve", action="store_false")
    parser.add_argument("--mock", action="store_true")
    options = parser.parse_args()
    (HERE / ".ganymede").mkdir(exist_ok=True)
    with (ganymede_flow.load(HERE, mock=HERE / "mock.json" if options.mock else None) as app,
          SqliteSaver.from_conn_string(str(HERE / ".ganymede" / "graph.db")) as checkpointer):
        print(json.dumps(settle(build(app, checkpointer), options.ticket, options.approve), indent=2))
