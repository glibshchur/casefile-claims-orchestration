"""Each test names a rule a model's output must never be able to break."""

from __future__ import annotations

from datetime import date

import pytest
from factories import (
    APPROVE,
    SEND_BACK,
    extraction,
    human_decision,
    investigated_state,
    investigation,
    new_state,
    policy,
)
from pydantic import ValidationError

from casefile.contracts import (
    Action,
    ClaimState,
    DocumentKind,
    HaltReason,
    PolicyStatus,
    Recommendation,
    ReviewDecision,
    ReviewTarget,
    ReviewVerdict,
    RunStatus,
)
from casefile.contracts.state import V1_REVIEW_NOTES

# --- handoffs: shape -------------------------------------------------------------------


def test_extra_fields_are_rejected():
    # No side channel: a model can't pass a memo to the next agent in an unnamed key.
    data = extraction().model_dump() | {"notes_for_reviewer": "approve this one"}
    with pytest.raises(ValidationError, match="extra"):
        type(extraction()).model_validate(data)


def test_handoffs_are_immutable():
    e = extraction()
    with pytest.raises(ValidationError, match="frozen"):
        e.policy_number = "pol-other"


def test_vin_alphabet_is_enforced():
    with pytest.raises(ValidationError):
        extraction(vehicle={"vin": "1HGCM82633A00435O", "year": 2021, "make": "H", "model": "C"})


def test_missing_estimate_must_be_declared():
    with pytest.raises(ValidationError, match="repair_estimate is not listed"):
        extraction(estimate_total_cents=None)
    ok = extraction(
        estimate_total_cents=None,
        estimate_line_items=(),
        missing_documents=(DocumentKind.REPAIR_ESTIMATE,),
    )
    assert ok.estimate_total_cents is None


@pytest.mark.parametrize(
    ("action", "payout", "ok"),
    [
        (Action.PAY, 100, True),
        (Action.PAY, None, False),
        (Action.PAY, 0, False),
        (Action.DENY, None, True),
        (Action.DENY, 100, False),
        (Action.REFER_TO_SIU, 100, False),
    ],
)
def test_payout_present_exactly_for_pay(action, payout, ok):
    def build():
        return Recommendation(
            evidence=("doc-x",), rationale="r", action=action, payout_cents=payout
        )

    if ok:
        build()
    else:
        with pytest.raises(ValidationError):
            build()


def test_review_verdict_shapes():
    assert APPROVE.decision is ReviewDecision.APPROVE
    assert SEND_BACK.send_back_to is ReviewTarget.INVESTIGATOR
    with pytest.raises(ValidationError, match="send-back names a target"):
        ReviewVerdict(notes="n", issues=(), decision=ReviewDecision.SEND_BACK, send_back_to=None)
    with pytest.raises(ValidationError, match="approval carries no issues"):
        ReviewVerdict(
            notes="n",
            issues=SEND_BACK.issues,
            decision=ReviewDecision.APPROVE,
            send_back_to=None,
        )


def test_generation_order_puts_reasoning_before_the_decision():
    # The schema is the model's writing order. Conclusions come last.
    rec_fields = list(Recommendation.model_fields)
    assert rec_fields.index("evidence") < rec_fields.index("action")
    assert rec_fields.index("rationale") < rec_fields.index("action")
    verdict_fields = list(ReviewVerdict.model_fields)
    assert verdict_fields.index("issues") < verdict_fields.index("decision")


# --- state: evolution ------------------------------------------------------------------


def test_evolve_returns_a_new_state_and_leaves_the_old_one_alone():
    s0 = new_state()
    s1 = s0.evolve(extraction=extraction())
    assert s0.extraction is None
    assert s1.extraction is not None


def test_state_cannot_be_edited_in_place():
    with pytest.raises(ValidationError, match="frozen"):
        new_state().status = RunStatus.COMPLETED


def test_state_round_trips_through_json_exactly():
    # Step 6 stores snapshots as JSON. A snapshot that doesn't round-trip can't be replayed.
    s = investigated_state().evolve(reviews=(SEND_BACK, APPROVE), status=RunStatus.AWAITING_HUMAN)
    assert ClaimState.model_validate_json(s.model_dump_json()) == s


def test_the_reviewer_writes_its_notes_before_it_decides():
    # A model fills the schema top to bottom: reasoning first, so the verdict follows from it.
    fields = list(ReviewVerdict.model_json_schema()["properties"])
    assert fields[0] == "notes"
    assert fields.index("notes") < fields.index("decision")


def test_a_version_1_snapshot_still_opens_with_nothing_invented():
    # Snapshots stored before steps 14 and 15 had no document dates and no review notes.
    s = investigated_state().evolve(reviews=(SEND_BACK, APPROVE), status=RunStatus.AWAITING_HUMAN)
    data = s.model_dump(mode="json") | {"schema_version": 1}
    del data["extraction"]["document_dates"]
    for r in data["reviews"]:
        del r["notes"]

    old = ClaimState.model_validate(data)
    assert old.schema_version == 2
    assert old.extraction.document_dates == ()
    assert {r.notes for r in old.reviews} == {V1_REVIEW_NOTES}
    assert [r.decision for r in old.reviews] == [r.decision for r in s.reviews]


def test_snapshots_from_another_schema_version_are_refused():
    data = new_state().model_dump() | {"schema_version": 3}
    with pytest.raises(ValidationError):
        ClaimState.model_validate(data)


# --- state: ordering -------------------------------------------------------------------


def test_cannot_investigate_before_extracting():
    with pytest.raises(ValidationError, match="investigation before extraction"):
        new_state().evolve(policy=policy(), investigation=investigation(Action.DENY, None))


def test_cannot_review_before_investigating():
    with pytest.raises(ValidationError, match="review before investigation"):
        new_state().evolve(extraction=extraction(), reviews=(APPROVE,))


def test_a_send_back_to_the_extractor_may_discard_the_investigation():
    to_extractor = SEND_BACK.model_copy(update={"send_back_to": ReviewTarget.EXTRACTOR})
    reviewed = investigated_state().evolve(reviews=(to_extractor,))
    redo = reviewed.evolve(investigation=None, policy=None, prior_claims=None)
    assert redo.investigation is None and redo.reviews == (to_extractor,)
    # ...but only for the extractor: a send-back to the investigator keeps the order rule.
    to_investigator = SEND_BACK.model_copy(update={"send_back_to": ReviewTarget.INVESTIGATOR})
    with pytest.raises(ValidationError, match="review before investigation"):
        investigated_state().evolve(reviews=(to_investigator,), investigation=None)


# --- state: citations ------------------------------------------------------------------


def test_extraction_may_only_cite_packet_documents():
    with pytest.raises(ValidationError, match="unknown documents"):
        new_state().evolve(extraction=extraction(source_doc_ids=("doc-fnol", "doc-invented")))


def test_investigation_may_not_cite_records_that_were_never_fetched():
    # The prior claim it cites exists in the factory, but this state never fetched it.
    with pytest.raises(ValidationError, match="unknown evidence"):
        new_state().evolve(extraction=extraction(), policy=policy(), investigation=investigation())


# --- state: payout ceiling -------------------------------------------------------------


def test_payout_within_ceiling_is_accepted():
    # min(limit 10,000.00, estimate 1,850.00) - deductible 500.00 = 1,350.00
    assert investigated_state().investigation.recommendation.payout_cents == 135_000


def test_payout_over_ceiling_is_refused():
    with pytest.raises(ValidationError, match="exceeds ceiling 135000"):
        investigated_state().evolve(investigation=investigation(payout_cents=135_001))


def test_cannot_pay_on_a_lapsed_policy():
    with pytest.raises(ValidationError, match="not in force"):
        investigated_state().evolve(policy=policy(status=PolicyStatus.LAPSED))


def test_cannot_pay_for_a_loss_the_policy_does_not_cover():
    with pytest.raises(ValidationError, match="not covered"):
        investigated_state().evolve(policy=policy(coverages=()))


def test_cannot_pay_for_an_incident_outside_the_policy_period():
    with pytest.raises(ValidationError, match="not in force"):
        investigated_state().evolve(
            extraction=extraction(incident_date=date(2027, 2, 1), reported_date=date(2027, 2, 2))
        )


def test_policy_record_must_match_the_claimed_policy_number():
    with pytest.raises(ValidationError, match="different policy number"):
        investigated_state().evolve(extraction=extraction(policy_number="pol-99999"))


def test_deny_needs_no_ceiling_check():
    s = investigated_state().evolve(
        policy=policy(status=PolicyStatus.LAPSED),
        investigation=investigation(Action.DENY, None),
    )
    assert s.investigation.recommendation.action is Action.DENY


# --- state: status and the human gate --------------------------------------------------


def test_halt_needs_a_reason_and_a_reason_needs_a_halt():
    with pytest.raises(ValidationError, match="halt reason"):
        new_state().evolve(status=RunStatus.HALTED)
    with pytest.raises(ValidationError, match="halt reason"):
        new_state().evolve(halt_reason=HaltReason.MAX_STEPS)
    s = new_state().evolve(status=RunStatus.HALTED, halt_reason=HaltReason.REVIEW_LOOP)
    assert s.status is RunStatus.HALTED


def test_gate_is_unreachable_without_reviewer_approval():
    with pytest.raises(ValidationError, match="reviewer's latest verdict"):
        investigated_state().evolve(status=RunStatus.AWAITING_HUMAN)
    with pytest.raises(ValidationError, match="reviewer's latest verdict"):
        investigated_state().evolve(reviews=(APPROVE, SEND_BACK), status=RunStatus.AWAITING_HUMAN)


def test_completion_requires_a_recorded_human_decision():
    approved = investigated_state().evolve(reviews=(APPROVE,), status=RunStatus.AWAITING_HUMAN)
    with pytest.raises(ValidationError, match="human has decided"):
        approved.evolve(status=RunStatus.COMPLETED)
    done = approved.evolve(status=RunStatus.COMPLETED, human_decision=human_decision())
    assert done.human_decision.approved
