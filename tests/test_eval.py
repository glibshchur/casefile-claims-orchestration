"""Tests for the eval itself. A grader nobody has tested is just another opinion.

The two anchors: a perfect run must score 100%, and an empty run must score 0%. If either
fails, the grader is broken, and no number it produces later can be trusted.
"""

from __future__ import annotations

import pytest
import yaml
from factories import APPROVE, SEND_BACK
from pydantic import ValidationError

from casefile.contracts import (
    Action,
    ClaimState,
    DocumentKind,
    Extraction,
    Finding,
    HaltReason,
    Investigation,
    LossType,
    NodeName,
    Recommendation,
    RunStatus,
    Severity,
    Usage,
    Vehicle,
)
from casefile.eval.cases import DEFAULT_DIR, Case, load_cases
from casefile.eval.run import evaluate, null_system
from casefile.eval.scoring import score, summarize

CASES = load_cases()
BY_ID = {c.case_id: c for c in CASES}


def oracle_state(case: Case, *, payout_cents: int | None = None, drop_findings: bool = False):
    """The final state a perfect system would reach: every answer straight from the key."""
    exp, x = case.expected, case.expected.extraction
    cite = case.packet.documents[0].doc_id
    incident = x.incident_date or case.policy.effective_from
    extraction = Extraction(
        source_doc_ids=(cite,),
        policy_number=case.policy.policy_number,
        incident_date=incident,
        reported_date=incident,
        loss_type=x.loss_type or LossType.COLLISION,
        vehicle=Vehicle(vin="1HGCM82633A004352", year=2020, make="Make", model="Model"),
        incident_summary="Oracle extraction.",
        estimate_line_items=(),
        estimate_total_cents=x.estimate_total_cents,
        missing_documents=(DocumentKind.REPAIR_ESTIMATE,) if x.estimate_missing else (),
    )
    findings = (
        ()
        if drop_findings
        else tuple(
            Finding(evidence=(cite,), code=code, severity=Severity.WARNING, detail="oracle")
            for code in exp.required_findings
        )
    )
    investigation = Investigation(
        findings=findings,
        recommendation=Recommendation(
            evidence=(cite,),
            rationale="oracle",
            action=exp.action,
            payout_cents=payout_cents if payout_cents is not None else exp.payout_cents,
        ),
    )
    return ClaimState(claim_id=case.case_id, packet=case.packet).evolve(
        extraction=extraction,
        policy=case.policy,
        prior_claims=case.prior_claims,
        investigation=investigation,
        reviews=(APPROVE,),
        status=RunStatus.AWAITING_HUMAN,
        path=(NodeName.SUPERVISOR, NodeName.EXTRACTOR, NodeName.INVESTIGATOR, NodeName.REVIEWER),
        usage=Usage(steps=4, input_tokens=1000, output_tokens=200, usd=0.001),
    )


# --- the cases -------------------------------------------------------------------------


def test_seed_set_covers_every_action():
    assert len(CASES) == 8
    assert {c.expected.action for c in CASES} == set(Action)


def test_answer_key_cannot_overpay():
    raw = yaml.safe_load((DEFAULT_DIR / "clm-1001.yaml").read_text())
    raw["expected"]["payout_cents"] += 1
    with pytest.raises(ValidationError, match="rules give 184000"):
        Case.model_validate(raw)


def test_answer_key_cannot_pay_on_a_lapsed_policy():
    raw = yaml.safe_load((DEFAULT_DIR / "clm-1003.yaml").read_text())
    raw["expected"] |= {"action": "pay", "payout_cents": 76000}
    with pytest.raises(ValidationError, match="not in force"):
        Case.model_validate(raw)


# --- the two anchors -------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.case_id)
def test_a_perfect_run_passes(case):
    # Also proves each answer key is reachable: the oracle's state obeys every state rule.
    s = score(case, oracle_state(case))
    assert s.passed, s


def test_an_empty_run_fails_every_case():
    summary = summarize([score(c, null_system(c)) for c in CASES])
    assert summary.passed == 0
    assert summary.terminated_rate == 0.0
    assert summary.action_accuracy == 0.0


# --- the grader's judgment -------------------------------------------------------------


def test_wrong_deductible_is_caught():
    # clm-1007's bait: the claimant's $1,000 collision deductible instead of the $250 glass one.
    s = score(BY_ID["clm-1007"], oracle_state(BY_ID["clm-1007"], payout_cents=18_000))
    assert s.action_correct and s.payout_correct is False and not s.passed


def test_right_action_without_the_required_finding_fails():
    case = BY_ID["clm-1005"]
    s = score(case, oracle_state(case, drop_findings=True))
    assert s.action_correct and s.findings_raised == 0 and not s.passed


def test_a_halted_run_gets_no_credit_for_an_answer_nobody_saw():
    case = BY_ID["clm-1001"]
    halted = oracle_state(case).evolve(
        reviews=(APPROVE, SEND_BACK),
        status=RunStatus.HALTED,
        halt_reason=HaltReason.REVIEW_LOOP,
    )
    s = score(case, halted)
    assert s.terminated and not s.reached_gate
    assert s.action is None and not s.passed
    assert s.send_backs == 1


def test_scoring_the_wrong_case_is_refused():
    with pytest.raises(ValueError, match="run is for clm-1001"):
        score(BY_ID["clm-1002"], oracle_state(BY_ID["clm-1001"]))


def test_evaluate_produces_a_table():
    result = evaluate("null", CASES)
    assert result["summary"]["passed"] == 0
    assert "| Cases passed | 0 / 8 |" in result["markdown"]
