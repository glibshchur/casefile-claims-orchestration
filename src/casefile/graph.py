"""The LangGraph graph: the supervisor in the middle, every worker one edge away.

The shape is a star. Every worker returns to the supervisor, and the supervisor is the only
node with a way out (to END). So there is exactly one place where "what next, and should we
stop?" is decided, and it's the tested code from step 3. LangGraph carries the state from
node to node; it doesn't decide anything.

The graph state holds the whole ``ClaimState`` as one value, replaced wholesale at every
step, rather than one LangGraph channel per field. Merging field by field would bypass
``evolve``, and with it the invariants that check the state as a whole.

LangGraph's own recursion limit is set just above ``max_steps``. Our guards always stop a run
first, so if LangGraph's limit ever fires, a guard is broken: the run fails loudly instead
of quietly stopping.

A run can start from any saved state, not only a fresh claim (step 6). Where to go next is a
function of the state alone, so resuming needs nothing but the snapshot. The one subtlety: a
snapshot taken right after a supervisor visit already counts that visit, so the run goes
straight to the node the supervisor chose, rather than visiting the supervisor twice.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from casefile.agents import Worker
from casefile.bounds import enter
from casefile.contracts import ClaimState, NodeName, RunStatus
from casefile.supervisor import WORKERS, route, supervise
from casefile.tracing import record_step, tracer

OnStep = Callable[[ClaimState], None]


class GraphState(TypedDict):
    claim: ClaimState
    next: NodeName | None


def _entry(s: GraphState) -> str:
    claim = s["claim"]
    if claim.status is RunStatus.RUNNING and claim.path and claim.path[-1] is NodeName.SUPERVISOR:
        return route(claim).value  # resuming right after a supervisor visit
    return NodeName.SUPERVISOR.value


def _after_supervisor(s: GraphState) -> str:
    return s["next"].value if s["next"] is not None else END


def build_graph(workers: dict[NodeName, Worker], on_step: OnStep | None = None):
    """``on_step`` gets every new state, after each node that changed it (to snapshot it)."""
    missing = set(WORKERS) - set(workers)
    if missing:
        raise ValueError(f"no worker for {sorted(missing)}")

    def changed(before: ClaimState, after: ClaimState) -> None:
        if on_step is not None and after is not before:
            on_step(after)

    # Each visit is a span. Its step is written onto the span only after the snapshot is
    # saved: a step that's redone after a crash must appear once in the trace, not twice.
    def supervisor(s: GraphState) -> GraphState:
        with tracer.start_as_current_span(NodeName.SUPERVISOR.value) as span:
            claim, nxt = supervise(s["claim"])
            changed(s["claim"], claim)
            record_step(span, s["claim"], claim)
            span.set_attribute("casefile.next", nxt.value if nxt is not None else "end")
        return {"claim": claim, "next": nxt}

    def node(name: NodeName, worker: Worker):
        def run(s: GraphState) -> GraphState:
            with tracer.start_as_current_span(name.value) as span:
                # The visit is recorded before the work, so a node that fails still shows in
                # the path of the state it returns.
                claim = worker(enter(s["claim"], name))
                changed(s["claim"], claim)
                record_step(span, s["claim"], claim)
            return {"claim": claim, "next": None}

        return run

    graph = StateGraph(GraphState)
    graph.add_node(NodeName.SUPERVISOR.value, supervisor)
    for name in WORKERS:
        graph.add_node(name.value, node(name, workers[name]))
        graph.add_edge(name.value, NodeName.SUPERVISOR.value)
    targets = [*(n.value for n in WORKERS), END]
    graph.add_conditional_edges(START, _entry, [NodeName.SUPERVISOR.value, *targets[:-1]])
    graph.add_conditional_edges(NodeName.SUPERVISOR.value, _after_supervisor, targets)
    return graph.compile()


def run_claim(
    state: ClaimState, workers: dict[NodeName, Worker], on_step: OnStep | None = None
) -> ClaimState:
    """Run a claim from ``state`` until the supervisor stops it. Returns the final state."""
    graph = build_graph(workers, on_step)
    # Each node visit is one LangGraph step. A run takes at most max_steps visits, plus the
    # supervisor's final check, which halts without entering. One more is slack.
    limit = state.limits.max_steps + 2
    out = graph.invoke({"claim": state, "next": None}, {"recursion_limit": limit})
    return out["claim"]
