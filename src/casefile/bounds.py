"""The limits that make every run stop: steps, tokens, dollars, and review loops.

Two kinds of check, because a limit checked only after the fact can always be overshot:

- **Before a model call** (``admit``): would this call fit in what's left? The call's output
  is capped at what the budget can still pay for, so even a model that writes as much as it is
  allowed can't push the run over its dollar or token ceiling.
- **Between steps** (``violation``, run by the supervisor): has any limit been reached, or is
  the reviewer sending back the same complaint again?

Every function here is pure: state in, state (or a verdict) out. No model, no I/O, so each
limit is tested on its own with fake numbers.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from casefile.contracts import (
    ClaimState,
    HaltReason,
    NodeName,
    ReviewDecision,
    ReviewVerdict,
    RunStatus,
    Usage,
)

# Below this many output tokens a structured answer can't be written, so a call that can only
# afford less is refused up front instead of being made and cut off mid-JSON.
MIN_USEFUL_OUTPUT_TOKENS = 256


@dataclass(frozen=True)
class Price:
    """USD per million tokens, for one model."""

    input_per_mtok: float
    output_per_mtok: float

    def usd(self, input_tokens: int, output_tokens: int) -> float:
        return (input_tokens * self.input_per_mtok + output_tokens * self.output_per_mtok) / 1e6


# --- moving through the graph ----------------------------------------------------------


def enter(state: ClaimState, node: NodeName) -> ClaimState:
    """Record a node visit. The state refuses a path longer than ``max_steps``."""
    usage = state.usage.model_copy(update={"steps": state.usage.steps + 1})
    return state.evolve(path=(*state.path, node), usage=usage)


def halt(state: ClaimState, reason: HaltReason) -> ClaimState:
    return state.evolve(status=RunStatus.HALTED, halt_reason=reason)


# --- the loop guard --------------------------------------------------------------------


def fingerprint(verdict: ReviewVerdict) -> frozenset[tuple[str, str, str | None]]:
    """What a send-back complains about: who it's sent to, which issue codes, which fields."""
    target = verdict.send_back_to.value if verdict.send_back_to else ""
    return frozenset((target, i.code.value, i.field) for i in verdict.issues)


def review_loop(state: ClaimState) -> bool:
    """True when sending work back again can't be expected to help.

    Two signals. The same complaint twice means the specialist was told what was wrong and
    couldn't fix it, so a third try is money spent on the same answer. And past
    ``max_send_backs`` the claim needs a person even if every complaint was different.
    """
    sends = [r for r in state.reviews if r.decision is ReviewDecision.SEND_BACK]
    if len(sends) > state.limits.max_send_backs:
        return True
    prints = [fingerprint(r) for r in sends]
    return len(prints) != len(set(prints))


# --- between steps ---------------------------------------------------------------------


def violation(state: ClaimState) -> HaltReason | None:
    """The first limit this state has reached, if any. Checked before every next step."""
    limits, used = state.limits, state.usage
    if used.input_tokens + used.output_tokens >= limits.max_tokens:
        return HaltReason.TOKEN_BUDGET
    if used.usd >= limits.max_usd:
        return HaltReason.USD_BUDGET
    if review_loop(state):
        return HaltReason.REVIEW_LOOP
    # The supervisor's own visit and the node it routes to must both fit. (A supervisor
    # visit on a running claim is always followed by one node, so this wastes no step.)
    if len(state.path) + 2 > limits.max_steps:
        return HaltReason.MAX_STEPS
    return None


# --- before a model call ---------------------------------------------------------------


@dataclass(frozen=True)
class Admission:
    max_output_tokens: int
    refused: HaltReason | None = None
    # Set when a ceiling cut the cap below what was wanted: which one. An answer that then
    # runs into the cap was cut short by the budget, and the halt should say so.
    limited_by: HaltReason | None = None


def admit(
    state: ClaimState, *, price: Price, input_tokens: int, wanted_output_tokens: int
) -> Admission:
    """How many output tokens this call may use, or why it may not run at all."""
    limits, used = state.limits, state.usage
    tokens_left = limits.max_tokens - used.input_tokens - used.output_tokens - input_tokens
    usd_left = limits.max_usd - used.usd - price.usd(input_tokens, 0)
    by_usd = (
        math.floor(usd_left * 1e6 / price.output_per_mtok)
        if price.output_per_mtok > 0
        else wanted_output_tokens
    )
    allowed = max(0, min(wanted_output_tokens, tokens_left, by_usd))
    # Name whichever ceiling is the one that binds.
    binding = HaltReason.TOKEN_BUDGET if tokens_left <= by_usd else HaltReason.USD_BUDGET
    if allowed < MIN_USEFUL_OUTPUT_TOKENS:
        return Admission(max_output_tokens=0, refused=binding)
    return Admission(
        max_output_tokens=allowed,
        limited_by=binding if allowed < wanted_output_tokens else None,
    )


def charge(state: ClaimState, *, price: Price, input_tokens: int, output_tokens: int) -> ClaimState:
    u = state.usage
    return state.evolve(
        usage=Usage(
            steps=u.steps,
            input_tokens=u.input_tokens + input_tokens,
            output_tokens=u.output_tokens + output_tokens,
            usd=u.usd + price.usd(input_tokens, output_tokens),
        )
    )


def call_within_budget[R](
    state: ClaimState,
    *,
    price: Price,
    input_tokens: int,
    wanted_output_tokens: int,
    call: Callable[[int], tuple[R, int, int]],
) -> tuple[ClaimState, R | None]:
    """Make one model call inside the budget, and charge what it actually used.

    ``call`` gets the output-token cap and returns (result, input_tokens, output_tokens) as
    the provider reported them. If the budget can't cover a useful answer, the call is never
    made and the run halts. What the provider reports is charged even if it went over the
    cap; the supervisor's next check then halts the run. Trust the cap, verify the bill.
    """
    admission = admit(
        state, price=price, input_tokens=input_tokens, wanted_output_tokens=wanted_output_tokens
    )
    if admission.refused is not None:
        return halt(state, admission.refused), None
    result, used_in, used_out = call(admission.max_output_tokens)
    return charge(state, price=price, input_tokens=used_in, output_tokens=used_out), result
