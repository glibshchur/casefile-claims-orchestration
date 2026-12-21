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
"""

from __future__ import annotations

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from casefile.agents import Worker
from casefile.bounds import enter
from casefile.contracts import ClaimState, NodeName
from casefile.supervisor import WORKERS, supervise


class GraphState(TypedDict):
    claim: ClaimState
    next: NodeName | None


def _supervisor(s: GraphState) -> GraphState:
    claim, nxt = supervise(s["claim"])
    return {"claim": claim, "next": nxt}


def _node(name: NodeName, worker: Worker):
    def run(s: GraphState) -> GraphState:
        # The visit is recorded before the work, so a node that fails still shows in the path.
        return {"claim": worker(enter(s["claim"], name)), "next": None}

    return run


def _after_supervisor(s: GraphState) -> str:
    return s["next"].value if s["next"] is not None else END


def build_graph(workers: dict[NodeName, Worker]):
    missing = set(WORKERS) - set(workers)
    if missing:
        raise ValueError(f"no worker for {sorted(missing)}")
    graph = StateGraph(GraphState)
    graph.add_node(NodeName.SUPERVISOR.value, _supervisor)
    for name in WORKERS:
        graph.add_node(name.value, _node(name, workers[name]))
        graph.add_edge(name.value, NodeName.SUPERVISOR.value)
    graph.add_edge(START, NodeName.SUPERVISOR.value)
    graph.add_conditional_edges(
        NodeName.SUPERVISOR.value,
        _after_supervisor,
        [*(n.value for n in WORKERS), END],
    )
    return graph.compile()


def run_claim(state: ClaimState, workers: dict[NodeName, Worker]) -> ClaimState:
    """Run one claim until the supervisor stops it. Returns the final state."""
    graph = build_graph(workers)
    # Each node visit is one LangGraph step. A run takes at most max_steps visits, plus the
    # supervisor's final check, which halts without entering. One more is slack.
    limit = state.limits.max_steps + 2
    out = graph.invoke({"claim": state, "next": None}, {"recursion_limit": limit})
    return out["claim"]
