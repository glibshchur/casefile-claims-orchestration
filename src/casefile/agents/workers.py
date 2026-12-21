"""The four workers. Each takes the claim state and returns the next one.

A worker does three things: build its prompt, ``ask`` the model (which enforces the budget
and the contract), and write the answer into the state. That last write is where the state's
invariants run, so an answer that parses but breaks a business rule (cites a document that
doesn't exist, pays more than the policy allows) is refused there and the claim stops with
``invalid_output``. A rule broken by a model is never stored, even for a moment.

Workers don't decide what runs next; the supervisor does. They don't count their own steps;
the graph enters each node before calling it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from casefile.agents import prompts
from casefile.agents.records import RecordsSource
from casefile.bounds import halt
from casefile.contracts import (
    ClaimState,
    Extraction,
    HaltReason,
    Investigation,
    NodeName,
    ReviewVerdict,
    RunStatus,
)
from casefile.model import ModelClient, ask

log = logging.getLogger(__name__)

Worker = Callable[[ClaimState], ClaimState]


def write(state: ClaimState, node: NodeName, **changes: Any) -> ClaimState:
    """Store a model's answer, or stop the claim if it breaks a rule of the state."""
    try:
        return state.evolve(**changes)
    except ValidationError as exc:
        log.warning("%s %s answer refused by the state: %s", state.claim_id, node, exc)
        return halt(state, HaltReason.INVALID_OUTPUT)


def make_workers(client: ModelClient, records: RecordsSource) -> dict[NodeName, Worker]:
    def extractor(state: ClaimState) -> ClaimState:
        answer = ask(
            state,
            client,
            node=NodeName.EXTRACTOR,
            system=prompts.EXTRACTOR_SYSTEM,
            prompt=prompts.extractor_prompt(state),
            output_type=Extraction,
        )
        if answer.value is None:
            return answer.state
        # A new extraction makes everything built on the old one stale: records fetched for
        # its policy number, and an investigation that used its dates and amounts.
        return write(
            answer.state,
            NodeName.EXTRACTOR,
            extraction=answer.value,
            policy=None,
            prior_claims=None,
            investigation=None,
        )

    def investigator(state: ClaimState) -> ClaimState:
        assert state.extraction is not None  # the supervisor routes here only after extraction
        number = state.extraction.policy_number
        # Records come from code, not from a model: looked up by the number that was read.
        state = state.evolve(
            policy=records.policy(number), prior_claims=records.prior_claims(number)
        )
        answer = ask(
            state,
            client,
            node=NodeName.INVESTIGATOR,
            system=prompts.INVESTIGATOR_SYSTEM,
            prompt=prompts.investigator_prompt(state),
            output_type=Investigation,
        )
        if answer.value is None:
            return answer.state
        return write(answer.state, NodeName.INVESTIGATOR, investigation=answer.value)

    def reviewer(state: ClaimState) -> ClaimState:
        answer = ask(
            state,
            client,
            node=NodeName.REVIEWER,
            system=prompts.REVIEWER_SYSTEM,
            prompt=prompts.reviewer_prompt(state),
            output_type=ReviewVerdict,
            wanted_output_tokens=1_024,  # a verdict is short; don't reserve budget it won't use
        )
        if answer.value is None:
            return answer.state
        return write(answer.state, NodeName.REVIEWER, reviews=(*answer.state.reviews, answer.value))

    def human_gate(state: ClaimState) -> ClaimState:
        # Step 7 turns this into a hard interrupt that waits for a person. For now the run
        # stops here with the recommendation parked for approval.
        return state.evolve(status=RunStatus.AWAITING_HUMAN)

    return {
        NodeName.EXTRACTOR: extractor,
        NodeName.INVESTIGATOR: investigator,
        NodeName.REVIEWER: reviewer,
        NodeName.HUMAN_GATE: human_gate,
    }
