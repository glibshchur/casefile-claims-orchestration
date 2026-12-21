"""Fake workers and a tiny driver, for testing the limits with no model and no framework.

Each fake "model call" goes through ``call_within_budget`` exactly as a real one will in
step 4, so the budget is enforced the same way. The driver is the simplest loop that obeys
the supervisor; step 5's LangGraph graph has to follow the same contract.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

from factories import extraction, investigation, policy, prior_claims

from casefile.bounds import Price, call_within_budget, enter
from casefile.contracts import (
    ClaimState,
    NodeName,
    ReviewDecision,
    ReviewIssue,
    ReviewIssueCode,
    ReviewTarget,
    ReviewVerdict,
    RunStatus,
)
from casefile.supervisor import supervise

Worker = Callable[[ClaimState], ClaimState]

# Made-up price, round numbers. Real prices live in casefile.model.client.PRICES.
PRICE = Price(input_per_mtok=1.0, output_per_mtok=4.0)


def fake_model_call(
    state: ClaimState, *, input_tokens: int = 2_000, output_tokens: int = 500, ignore_cap=False
) -> tuple[ClaimState, bool]:
    def call(cap: int):
        used = output_tokens if ignore_cap else min(output_tokens, cap)
        return True, input_tokens, used

    state, ok = call_within_budget(
        state, price=PRICE, input_tokens=input_tokens, wanted_output_tokens=2_048, call=call
    )
    return state, ok is not None


def extractor(**cost) -> Worker:
    def run(state: ClaimState) -> ClaimState:
        state, ok = fake_model_call(state, **cost)
        return state.evolve(extraction=extraction()) if ok else state

    return run


def investigator(**cost) -> Worker:
    def run(state: ClaimState) -> ClaimState:
        state, ok = fake_model_call(state, **cost)
        if not ok:
            return state
        return state.evolve(
            policy=policy(), prior_claims=prior_claims(), investigation=investigation()
        )

    return run


def reviewer(verdicts: Iterator[ReviewVerdict], **cost) -> Worker:
    def run(state: ClaimState) -> ClaimState:
        state, ok = fake_model_call(state, **cost)
        return state.evolve(reviews=(*state.reviews, next(verdicts))) if ok else state

    return run


def human_gate(state: ClaimState) -> ClaimState:
    return state.evolve(status=RunStatus.AWAITING_HUMAN)


def approve() -> ReviewVerdict:
    return ReviewVerdict(
        notes="Facts match; the rules give this action.",
        issues=(),
        decision=ReviewDecision.APPROVE,
        send_back_to=None,
    )


def send_back(
    to: ReviewTarget = ReviewTarget.INVESTIGATOR,
    code: ReviewIssueCode = ReviewIssueCode.WRONG_AMOUNT,
    field: str | None = "recommendation.payout_cents",
) -> ReviewVerdict:
    return ReviewVerdict(
        notes="Something is off.",
        issues=(ReviewIssue(code=code, field=field, detail="fake complaint"),),
        decision=ReviewDecision.SEND_BACK,
        send_back_to=to,
    )


def workers(verdicts: Iterator[ReviewVerdict], **cost) -> dict[NodeName, Worker]:
    return {
        NodeName.EXTRACTOR: extractor(**cost),
        NodeName.INVESTIGATOR: investigator(**cost),
        NodeName.REVIEWER: reviewer(verdicts, **cost),
        NodeName.HUMAN_GATE: human_gate,
    }


def drive(state: ClaimState, nodes: dict[NodeName, Worker]) -> ClaimState:
    """Run until the supervisor says stop. The cap is the test's own safety net, not a limit."""
    for _ in range(1_000):
        state, nxt = supervise(state)
        if nxt is None:
            return state
        state = nodes[nxt](enter(state, nxt))
    raise AssertionError("run did not terminate: a limit is missing")
