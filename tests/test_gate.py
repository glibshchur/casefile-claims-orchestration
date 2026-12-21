"""The human gate: nothing leaves Casefile without a person's recorded approval.

Most of these tests are attempts to get around the gate: deciding a claim that isn't at the
gate, approving something that changed after it was reviewed, handing the claims system a
state built without validation, writing twice, writing something different. Each must fail.
The claims-system tests run against both the in-memory stand-in and Postgres.
"""

from __future__ import annotations

import random
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from factories import human_decision, investigated_state
from fakes import approve, send_back, workers
from pydantic import ValidationError
from test_graph import PAYOUT, RECORDS
from test_runs import CrashingStore, arrived, script_with_send_back, start

from casefile.claims import (
    ClaimsConflict,
    MemoryClaimsSystem,
    NotApproved,
    PostgresClaimsSystem,
    approved_instruction,
)
from casefile.contracts import (
    Action,
    ClaimState,
    ReviewIssueCode,
    ReviewTarget,
    RunStatus,
    Settlement,
)
from casefile.graph import run_claim
from casefile.runs import (
    NotAwaitingHuman,
    StaleDecision,
    decide_run,
    replay_run,
    review_text,
    settle_run,
)
from casefile.store import latest

SRC = Path(__file__).resolve().parents[1] / "src" / "casefile"
WHEN = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)


@pytest.fixture(params=["memory", "postgres"])
def claims(request):
    if request.param == "memory":
        yield MemoryClaimsSystem()
        return
    system = PostgresClaimsSystem(request.getfixturevalue("pg_url"))
    yield system
    system.close()


def at_gate(tmp_path):
    """A stored run parked at the gate, recommending a payout of PAYOUT."""
    store, run_id, final = start(tmp_path, script_with_send_back())
    assert final.status is RunStatus.AWAITING_HUMAN
    return store, run_id, latest(store, run_id).seq


def approved_state() -> ClaimState:
    """A completed, approved claim, built directly from the contract factories."""
    from factories import APPROVE

    return investigated_state().evolve(
        reviews=(APPROVE,), status=RunStatus.COMPLETED, human_decision=human_decision()
    )


# --- the graph never decides for a person -------------------------------------------------


@pytest.mark.parametrize("seed", range(100))
def test_no_run_of_the_graph_ever_completes_a_claim_on_its_own(seed):
    from factories import new_state

    rng = random.Random(seed)
    script = [
        approve()
        if rng.random() < 0.4
        else send_back(rng.choice(list(ReviewTarget)), rng.choice(list(ReviewIssueCode)))
        for _ in range(20)
    ]
    final = run_claim(new_state(), workers(iter(script)))
    assert final.status is not RunStatus.COMPLETED
    assert final.human_decision is None and final.settlement is None


def test_only_the_runs_module_knows_the_claims_system_exists():
    # Agents, graph, supervisor, model and store can't write out: they never import it.
    users = {
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if re.search(r"casefile\.claims|from casefile import claims", p.read_text())
    }
    assert users == {"runs.py"}


# --- deciding -----------------------------------------------------------------------------


def test_an_approval_is_recorded_and_settled_exactly_as_recommended(tmp_path):
    store, run_id, seen = at_gate(tmp_path)
    claims = MemoryClaimsSystem()

    decided = decide_run(
        run_id,
        store=store,
        seen_seq=seen,
        approver="adj-ksmith",
        approved=True,
        note="Checked photos.",
        now=WHEN,
    )
    assert decided.status is RunStatus.COMPLETED
    assert decided.human_decision.approver == "adj-ksmith"
    assert claims.writes() == []  # deciding alone writes nothing outside

    settled = settle_run(run_id, store=store, claims=claims)
    (write,) = claims.writes()
    assert (write.action, write.payout_cents, write.approver) == ("pay", PAYOUT, "adj-ksmith")
    assert settled.settlement.payout_cents == PAYOUT
    snaps = store.snapshots(run_id)
    assert [s.state.status for s in snaps[-3:]] == [
        RunStatus.AWAITING_HUMAN,
        RunStatus.COMPLETED,
        RunStatus.COMPLETED,
    ]


def test_a_rejection_completes_the_claim_and_nothing_is_written(tmp_path):
    store, run_id, seen = at_gate(tmp_path)
    claims = MemoryClaimsSystem()
    decide_run(run_id, store=store, seen_seq=seen, approver="adj-ksmith", approved=False)
    with pytest.raises(NotApproved, match="rejected by adj-ksmith"):
        settle_run(run_id, store=store, claims=claims)
    assert claims.writes() == []


def test_a_decision_on_a_changed_claim_is_refused(tmp_path):
    store, run_id, seen = at_gate(tmp_path)
    with pytest.raises(StaleDecision):
        decide_run(run_id, store=store, seen_seq=seen - 1, approver="adj-ksmith", approved=True)


def test_a_claim_can_be_decided_only_once(tmp_path):
    store, run_id, seen = at_gate(tmp_path)
    decide_run(run_id, store=store, seen_seq=seen, approver="adj-ksmith", approved=False)
    with pytest.raises(NotAwaitingHuman):
        decide_run(run_id, store=store, seen_seq=seen + 1, approver="adj-other", approved=True)


def test_a_halted_claim_cannot_be_approved(tmp_path):
    nag = send_back(ReviewTarget.INVESTIGATOR, ReviewIssueCode.MISSED_FINDING, "findings")
    from test_graph import extraction, investigation

    store, run_id, final = start(
        tmp_path, [extraction(), investigation(), nag, investigation(), nag]
    )
    assert final.status is RunStatus.HALTED
    seen = latest(store, run_id).seq
    with pytest.raises(NotAwaitingHuman):
        decide_run(run_id, store=store, seen_seq=seen, approver="adj-ksmith", approved=True)


# --- the claims system's own check ---------------------------------------------------------


def test_the_claims_system_refuses_a_claim_still_at_the_gate(claims, tmp_path):
    store, run_id, _ = at_gate(tmp_path)
    with pytest.raises(NotApproved):
        claims.write(latest(store, run_id).state, run_id)
    assert claims.writes() == []


def test_the_claims_system_refuses_a_state_built_without_validation(claims):
    # model_construct skips every check: "completed" with no human decision at all.
    forged = ClaimState.model_construct(
        **{**dict(investigated_state()), "status": RunStatus.COMPLETED, "human_decision": None}
    )
    with pytest.raises(ValidationError, match="human has decided"):
        claims.write(forged, "run-x")
    assert claims.writes() == []


def test_the_claims_system_refuses_a_forged_oversized_payout(claims):
    honest = approved_state()
    rec = honest.investigation.recommendation.model_copy(update={"payout_cents": 99_000_000})
    inv = honest.investigation.model_copy(update={"recommendation": rec})
    forged = ClaimState.model_construct(**{**dict(honest), "investigation": inv})
    with pytest.raises(ValidationError, match="exceeds ceiling"):
        claims.write(forged, "run-x")
    assert claims.writes() == []


def test_writing_the_same_outcome_twice_returns_the_first_receipt(claims):
    first = claims.write(approved_state(), "run-x")
    again = claims.write(approved_state(), "run-x")
    assert again.reference == first.reference
    assert len(claims.writes()) == 1


def test_a_different_outcome_for_a_written_claim_is_refused(claims):
    claims.write(approved_state(), "run-x")
    with pytest.raises(ClaimsConflict):
        claims.write(approved_state(), "run-y")  # same claim, another run
    assert len(claims.writes()) == 1


def test_the_instruction_carries_who_approved(claims):
    instruction = approved_instruction(approved_state(), "run-x")
    assert instruction.approver == "adj-ksmith"
    assert instruction.action == Action.PAY.value


# --- the state's own rules about settlements ---------------------------------------------


def receipt(**overrides) -> Settlement:
    fields = dict(reference="cs-1", action=Action.PAY, payout_cents=135_000, written_at=WHEN)
    return Settlement(**(fields | overrides))


def test_a_settlement_without_approval_cannot_exist():
    rejected = approved_state().evolve(human_decision=human_decision(approved=False))
    with pytest.raises(ValidationError, match="approving human decision"):
        rejected.evolve(settlement=receipt())


def test_a_settlement_must_match_what_was_approved():
    with pytest.raises(ValidationError, match="differs from the approved"):
        approved_state().evolve(settlement=receipt(payout_cents=134_999))
    with pytest.raises(ValidationError, match="differs from the approved"):
        approved_state().evolve(settlement=receipt(action=Action.DENY, payout_cents=None))
    assert approved_state().evolve(settlement=receipt()).settlement is not None


# --- crashes and replays around the gate -----------------------------------------------


def test_settling_again_after_a_crash_writes_once(tmp_path):
    store, run_id, _ = start(tmp_path, script_with_send_back(), store=CrashingStore(-1))
    seen = latest(store, run_id).seq
    decide_run(run_id, store=store, seen_seq=seen, approver="adj-ksmith", approved=True)
    claims = MemoryClaimsSystem()
    store._crash_on = seen + 2  # die saving the settlement, after the claims system wrote

    with pytest.raises(Exception, match="died saving"):
        settle_run(run_id, store=store, claims=claims)
    assert len(claims.writes()) == 1
    assert latest(store, run_id).state.settlement is None  # the receipt wasn't saved

    settled = settle_run(run_id, store=store, claims=claims)
    assert len(claims.writes()) == 1  # not written twice
    assert settled.settlement is not None
    assert settle_run(run_id, store=store, claims=claims) == settled  # and safe to repeat


def test_a_decided_run_still_replays_up_to_the_gate(tmp_path):
    store, run_id, seen = at_gate(tmp_path)
    decide_run(run_id, store=store, seen_seq=seen, approver="adj-ksmith", approved=True)
    settle_run(run_id, store=store, claims=MemoryClaimsSystem())

    result = replay_run(run_id, records=RECORDS, store=store)
    assert result.matches
    assert result.final.status is RunStatus.AWAITING_HUMAN
    with pytest.raises(ValueError, match="after the human decision"):
        replay_run(run_id, records=RECORDS, store=store, from_seq=seen + 1)


def test_the_review_screen_shows_what_is_being_decided(tmp_path):
    store, run_id, seen = at_gate(tmp_path)
    text = review_text(latest(store, run_id).state, seen)
    assert f"snapshot {seen}" in text
    assert "Recommendation: PAY $1,840.00" in text
    assert "evidence: doc-1001-estimate, rec-pol-30418" in text
    assert "approved after 1 send-back(s)" in text


def test_the_review_screen_says_when_there_is_nothing_to_approve():
    assert "manual handling" in review_text(arrived(), 0)


def test_the_review_screen_shows_the_decision_and_its_note(tmp_path):
    store, run_id, seen = at_gate(tmp_path)
    state = decide_run(
        run_id,
        store=store,
        seen_seq=seen,
        approver="adj-ksmith",
        approved=False,
        note="Calling the shop first.",
        now=WHEN,
    )
    text = review_text(state, seen + 1)
    assert "REJECTED by adj-ksmith at 2026-12-21 15:00 UTC" in text
    assert "note: Calling the shop first." in text
