"""The supervisor: decides what runs next, and whether anything runs at all.

It is plain code, not a model. Its two jobs are routing and enforcing limits, and both must be
predictable: the same state must always lead to the same next step, or a replay can't reach
the same end. Routing here is a function of the typed state, so a model would add a cost and
a new way to loop, and decide nothing code can't.

The whole graph is the transition table below. Step 5 builds the LangGraph graph from it.
"""

from __future__ import annotations

from casefile.bounds import enter, halt, violation
from casefile.contracts import ClaimState, NodeName, ReviewDecision, ReviewTarget, RunStatus

WORKERS = (NodeName.EXTRACTOR, NodeName.INVESTIGATOR, NodeName.REVIEWER, NodeName.HUMAN_GATE)

# After this node has run, go here. The reviewer's next step depends on its verdict.
AFTER: dict[NodeName | None, NodeName] = {
    None: NodeName.EXTRACTOR,
    NodeName.EXTRACTOR: NodeName.INVESTIGATOR,  # a re-extraction always gets re-investigated
    NodeName.INVESTIGATOR: NodeName.REVIEWER,
}

SEND_BACK_TO = {
    ReviewTarget.EXTRACTOR: NodeName.EXTRACTOR,
    ReviewTarget.INVESTIGATOR: NodeName.INVESTIGATOR,
}


def last_worker(state: ClaimState) -> NodeName | None:
    return next((n for n in reversed(state.path) if n in WORKERS), None)


def route(state: ClaimState) -> NodeName:
    """The next node for a running claim, read off the transition table."""
    previous = last_worker(state)
    if previous in AFTER:
        return AFTER[previous]
    if previous is NodeName.REVIEWER:
        verdict = state.last_review
        if verdict is None:
            raise RuntimeError("reviewer ran but recorded no verdict")
        if verdict.decision is ReviewDecision.APPROVE:
            return NodeName.HUMAN_GATE
        assert verdict.send_back_to is not None  # guaranteed by ReviewVerdict
        return SEND_BACK_TO[verdict.send_back_to]
    # Only the human gate is left, and it always moves the claim out of RUNNING.
    raise RuntimeError(f"no route out of {previous} for a running claim")


def supervise(state: ClaimState) -> tuple[ClaimState, NodeName | None]:
    """One supervisor step: check every limit, then route. None means the run is over."""
    if state.status is not RunStatus.RUNNING:
        return state, None
    reason = violation(state)
    if reason is not None:
        return halt(state, reason), None
    state = enter(state, NodeName.SUPERVISOR)
    return state, route(state)
