"""Every run stops. These tests try hard to make one that doesn't."""

from __future__ import annotations

import itertools
import random

import pytest
from factories import new_state
from fakes import PRICE, approve, drive, human_gate, send_back, workers
from pydantic import ValidationError

from casefile.bounds import MIN_USEFUL_OUTPUT_TOKENS, admit, enter, fingerprint, review_loop
from casefile.contracts import (
    BudgetLimits,
    HaltReason,
    NodeName,
    ReviewIssueCode,
    ReviewTarget,
    RunStatus,
    Usage,
)
from casefile.supervisor import AFTER, route

SUP, EXT, INV, REV, GATE = (
    NodeName.SUPERVISOR,
    NodeName.EXTRACTOR,
    NodeName.INVESTIGATOR,
    NodeName.REVIEWER,
    NodeName.HUMAN_GATE,
)


def state_with(**limits):
    return new_state().evolve(limits=BudgetLimits(**limits))


# --- normal runs -----------------------------------------------------------------------


def test_happy_path_is_eight_steps_and_stops_at_the_human_gate():
    final = drive(new_state(), workers(iter([approve()])))
    assert final.status is RunStatus.AWAITING_HUMAN
    assert final.path == (SUP, EXT, SUP, INV, SUP, REV, SUP, GATE)
    assert final.usage.steps == 8


def test_a_send_back_is_redone_and_the_run_still_terminates():
    # The ship gate's third box: the reviewer sends work back, and the graph still ends.
    final = drive(new_state(), workers(iter([send_back(), approve()])))
    assert final.status is RunStatus.AWAITING_HUMAN
    assert final.path == (SUP, EXT, SUP, INV, SUP, REV, SUP, INV, SUP, REV, SUP, GATE)


def test_a_send_back_to_the_extractor_also_redoes_the_investigation():
    final = drive(new_state(), workers(iter([send_back(to=ReviewTarget.EXTRACTOR), approve()])))
    assert final.path[6:12] == (SUP, EXT, SUP, INV, SUP, REV)


def test_the_step_backstop_never_cuts_a_legitimate_run():
    # The longest legal run: max_send_backs send-backs to the extractor, all different, then
    # approval. If the default max_steps were too small, this would halt instead.
    limits = BudgetLimits()
    complaints = [
        send_back(to=ReviewTarget.EXTRACTOR, field=f"field-{i}")
        for i in range(limits.max_send_backs)
    ]
    final = drive(new_state(), workers(iter([*complaints, approve()])))
    assert final.status is RunStatus.AWAITING_HUMAN
    assert len(final.path) == 8 + 6 * limits.max_send_backs == limits.max_steps


# --- the loop guard --------------------------------------------------------------------


def test_the_same_complaint_twice_halts_the_run():
    final = drive(new_state(), workers(itertools.repeat(send_back())))
    assert final.status is RunStatus.HALTED
    assert final.halt_reason is HaltReason.REVIEW_LOOP
    assert len(final.reviews) == 2  # stopped right after the repeat, before a third try


def test_too_many_different_complaints_halts_the_run():
    always_new = (send_back(field=f"field-{i}") for i in itertools.count())
    final = drive(new_state(), workers(always_new))
    assert final.halt_reason is HaltReason.REVIEW_LOOP
    assert len(final.reviews) == BudgetLimits().max_send_backs + 1


def test_fingerprint_ignores_wording_and_order():
    a = send_back(code=ReviewIssueCode.WRONG_AMOUNT)
    b = a.model_copy(update={"issues": (a.issues[0].model_copy(update={"detail": "other words"}),)})
    assert fingerprint(a) == fingerprint(b)
    assert fingerprint(a) != fingerprint(send_back(code=ReviewIssueCode.MISSED_FINDING))


def test_approvals_never_count_as_a_loop():
    s = new_state()
    assert not review_loop(s)


# --- the step backstop -----------------------------------------------------------------


def test_with_the_loop_guard_off_the_step_limit_still_stops_the_run():
    always_new = (send_back(field=f"field-{i}") for i in itertools.count())
    final = drive(state_with(max_send_backs=1_000), workers(always_new))
    assert final.halt_reason is HaltReason.MAX_STEPS
    assert len(final.path) <= final.limits.max_steps


def test_the_state_itself_refuses_a_path_past_max_steps():
    # Even a driver with no guard at all can't build an over-long run.
    s = state_with(max_steps=2)
    s = enter(enter(s, SUP), EXT)
    with pytest.raises(ValidationError, match="longer than max_steps"):
        enter(s, SUP)


def test_step_count_cannot_drift_from_the_path():
    with pytest.raises(ValidationError, match="usage.steps"):
        new_state().evolve(usage=Usage(steps=3))


# --- the budget ------------------------------------------------------------------------


def test_dollar_ceiling_holds_even_when_every_call_is_expensive():
    final = drive(
        state_with(max_usd=0.02),
        workers(itertools.repeat(approve()), input_tokens=4_000, output_tokens=2_000),
    )
    assert final.halt_reason is HaltReason.USD_BUDGET
    assert final.usage.usd <= 0.02


def test_token_ceiling_holds():
    final = drive(
        state_with(max_tokens=9_000),
        workers(itertools.repeat(approve()), input_tokens=3_000, output_tokens=1_000),
    )
    assert final.halt_reason is HaltReason.TOKEN_BUDGET
    assert final.usage.input_tokens + final.usage.output_tokens <= 9_000


def test_output_is_capped_at_what_the_budget_can_still_pay_for():
    # $0.01 left after input: at $4 per million output tokens that buys 2,500 tokens.
    s = state_with(max_usd=0.011, max_tokens=1_000_000)
    a = admit(s, price=PRICE, input_tokens=1_000, wanted_output_tokens=10_000)
    assert a.refused is None
    # Float subtraction leaves $0.00999...; the cap rounds down, never up, so it can land one
    # token short of 2,500. Short is safe. Over would break the ceiling.
    assert 2_499 <= a.max_output_tokens <= 2_500
    assert PRICE.usd(1_000, a.max_output_tokens) <= 0.011


def test_a_call_that_cannot_afford_a_useful_answer_is_never_made():
    s = state_with(max_usd=0.001)
    a = admit(s, price=PRICE, input_tokens=100, wanted_output_tokens=2_000)
    assert a.refused is HaltReason.USD_BUDGET
    assert a.max_output_tokens == 0 < MIN_USEFUL_OUTPUT_TOKENS


def test_a_provider_that_ignores_the_cap_is_still_charged_and_then_stopped():
    # Trust the cap, verify the bill: the overrun is recorded, and the next check halts.
    nodes = workers(
        itertools.repeat(approve()), input_tokens=1_000, output_tokens=50_000, ignore_cap=True
    )
    final = drive(state_with(max_usd=0.05), nodes)
    assert final.status is RunStatus.HALTED
    assert final.usage.usd > 0.05  # the overrun shows up in the record, not hidden
    assert final.path.count(EXT) == 1  # and nothing ran after it


# --- routing ---------------------------------------------------------------------------


def test_routing_table():
    assert AFTER == {None: EXT, EXT: INV, INV: REV}
    assert route(new_state()) is EXT


def test_human_gate_is_terminal_for_this_run():
    assert human_gate(drive(new_state(), workers(iter([approve()])))).status is (
        RunStatus.AWAITING_HUMAN
    )


# --- the adversarial sweep -------------------------------------------------------------


@pytest.mark.parametrize("seed", range(300))
def test_random_reviewers_and_costs_always_terminate_within_every_limit(seed):
    rng = random.Random(seed)
    limits = BudgetLimits(
        max_steps=rng.randint(4, 30),
        max_tokens=rng.randint(3_000, 80_000),
        max_usd=rng.uniform(0.005, 0.1),
        max_send_backs=rng.randint(0, 5),
    )

    def verdicts():
        while True:
            if rng.random() < 0.15:
                yield approve()
            else:
                yield send_back(
                    to=rng.choice(list(ReviewTarget)),
                    code=rng.choice(list(ReviewIssueCode)),
                    field=rng.choice(["a", "b", "c", None]),
                )

    final = drive(
        new_state().evolve(limits=limits),
        workers(
            verdicts(),
            input_tokens=rng.randint(200, 6_000),
            output_tokens=rng.randint(100, 3_000),
        ),
    )
    assert final.status in (RunStatus.AWAITING_HUMAN, RunStatus.HALTED)
    assert len(final.path) <= limits.max_steps
    assert final.usage.input_tokens + final.usage.output_tokens <= limits.max_tokens
    assert final.usage.usd <= limits.max_usd
