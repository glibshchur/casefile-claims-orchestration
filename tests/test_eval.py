"""Tests for the eval itself. A grader nobody has tested is just another opinion.

The two anchors: a perfect run must score 100%, and an empty run must score 0%. If either
fails, the grader is broken, and no number it produces later can be trusted.
"""

from __future__ import annotations

import json

import pytest
import yaml
from factories import APPROVE, SEND_BACK
from pydantic import ValidationError

from casefile.agents.prompts import FREQUENT_CLAIMS_WINDOW
from casefile.contracts import (
    Action,
    ClaimState,
    DocumentKind,
    Extraction,
    Finding,
    FindingCode,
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
from casefile.contracts.records import coverage_kind_for
from casefile.eval.cases import (
    DEFAULT_DIR,
    HOLDOUT_DIR,
    SPENT_HOLDOUT_DIR,
    Case,
    find_case,
    load_cases,
)
from casefile.eval.run import evaluate, null_system
from casefile.eval.scoring import score, summarize

CASES = load_cases()
SPENT = load_cases(SPENT_HOLDOUT_DIR)
HOLDOUT = load_cases(HOLDOUT_DIR)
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
        document_dates=(),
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


def test_the_set_covers_every_action_finding_and_loss_type():
    assert len(CASES) == 30
    assert {c.expected.action for c in CASES} == set(Action)
    assert {f for c in CASES for f in c.expected.required_findings} == set(FindingCode)
    assert {c.expected.extraction.loss_type for c in CASES} == set(LossType)


def test_the_held_out_set_is_separate_and_findable():
    assert len(HOLDOUT) == 12
    ids = [c.case_id for c in CASES + SPENT + HOLDOUT]
    assert len(ids) == len(set(ids)) == 54
    assert {c.expected.action for c in HOLDOUT} == set(Action)  # every action, held out too
    assert find_case("clm-2008") == next(c for c in SPENT if c.case_id == "clm-2008")
    assert find_case("clm-3008") == next(c for c in HOLDOUT if c.case_id == "clm-3008")
    assert find_case("clm-1025") == BY_ID["clm-1025"]


def _action_from_findings(found: set[FindingCode]) -> Action:
    """The triage rules' order, applied to an answer key's own findings."""
    F = FindingCode
    if found & {F.POLICY_NOT_IN_FORCE, F.NOT_COVERED}:
        return Action.DENY
    conflict = found & {F.DATE_INCONSISTENCY, F.VEHICLE_MISMATCH}
    if F.FREQUENT_CLAIMS in found and conflict:
        return Action.REFER_TO_SIU
    if conflict or found & {F.MISSING_DOCUMENT, F.ESTIMATE_ABOVE_BENCHMARK}:
        return Action.REQUEST_DOCUMENTS
    return Action.PAY


@pytest.mark.parametrize("case", CASES + SPENT + HOLDOUT, ids=lambda c: c.case_id)
def test_each_answer_follows_the_rules_from_its_findings(case):
    assert case.expected.action is _action_from_findings(set(case.expected.required_findings))


@pytest.mark.parametrize("case", CASES + SPENT + HOLDOUT, ids=lambda c: c.case_id)
def test_each_answer_agrees_with_what_code_can_compute(case):
    """Findings that code can decide from the records must be in the key exactly when true."""
    x, found = case.expected.extraction, set(case.expected.required_findings)
    assert x.loss_type is not None and x.incident_date is not None

    in_force = case.policy.in_force_on(x.incident_date)
    assert (FindingCode.POLICY_NOT_IN_FORCE in found) is not in_force

    covered = case.policy.coverage(coverage_kind_for(x.loss_type)) is not None
    assert (FindingCode.NOT_COVERED in found) is not covered

    since = x.incident_date - FREQUENT_CLAIMS_WINDOW
    recent = [p for p in case.prior_claims if since <= p.incident_date < x.incident_date]
    assert (FindingCode.FREQUENT_CLAIMS in found) is (len(recent) >= 3)

    if in_force and covered and x.estimate_total_cents is not None:
        limit = case.policy.coverage(coverage_kind_for(x.loss_type)).limit_cents
        assert (FindingCode.OVER_LIMIT in found) is (x.estimate_total_cents > limit)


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


@pytest.mark.parametrize("case", CASES + SPENT + HOLDOUT, ids=lambda c: c.case_id)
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
    assert "| Cases passed | 0 / 30 |" in result["markdown"]


def test_a_payment_that_should_not_be_there_is_counted_as_a_wrong_payment():
    deny_case = next(c for c in CASES if c.expected.action is Action.DENY)
    pay_case = next(c for c in CASES if c.expected.action is Action.PAY)
    right = score(pay_case, oracle_state(pay_case))
    assert right.passed and not right.wrong_payment
    short = score(pay_case, oracle_state(pay_case, payout_cents=1_000))
    assert short.wrong_payment  # the right action at the wrong amount still costs money
    # Nothing reached the human: no payment, right or wrong.
    assert not score(deny_case, null_system(deny_case)).wrong_payment
    assert summarize([right]).wrong_payments == 0


def test_compare_recomputes_from_the_grades(tmp_path):
    from casefile.eval.compare import render, row

    result = evaluate("null", CASES)
    path = tmp_path / "r.json"
    path.write_text(json.dumps(result))
    r = row(path)
    assert (r["passed"], r["cases"], r["wrong_payments"], r["halted"]) == (0, 30, 0, 0)
    assert "| r.json | `null` | 0 / 30 | 0 |" in render([r])


def test_repeated_runs_show_the_spread_and_which_claims_always_fail(tmp_path):
    from casefile.eval.compare import repeated

    def run(failing: set[str], cases=CASES) -> dict:
        result = evaluate("null", cases)
        for s in result["scores"]:
            s["passed"] = s["case_id"] not in failing
        return result

    paths = []
    for i, (cases, failing) in enumerate(
        [
            (CASES, {"clm-1025", "clm-1009"}),
            (CASES, {"clm-1025"}),
            (HOLDOUT, set()),
        ]
    ):
        paths.append(tmp_path / f"{i}.json")
        paths[-1].write_text(json.dumps(run(failing, cases)))
    table = repeated(paths)
    assert "| `null` | main (30) | 2 | 28, 29 | 28.5 |" in table
    assert "| clm-1025 | clm-1009 |" in table  # every run, then only some runs
    assert "| `null` | held-out 2 (12) | 1 | 12 | 12.0 |" in table


def test_the_cost_chart_draws_and_refuses_a_run_that_broke_its_ceiling(tmp_path):
    from casefile.eval.chart import draw

    result = evaluate("null", CASES)
    run, capped = tmp_path / "run.json", tmp_path / "capped.json"
    run.write_text(json.dumps(result))
    capped.write_text(json.dumps({**result, "max_usd": 0.003}))
    draw(run, capped, tmp_path / "chart.png")
    assert (tmp_path / "chart.png").stat().st_size > 10_000

    result["scores"][0]["usd"] = 0.0031  # one claim over a $0.003 ceiling
    capped.write_text(json.dumps({**result, "max_usd": 0.003}))
    with pytest.raises(SystemExit, match="over the ceiling"):
        draw(run, capped, tmp_path / "chart2.png")
