"""Grade a finished run against its case.

A run is graded on its final ClaimState only: the same object the store snapshots. That
keeps the eval honest; it can't be passed by anything that didn't end up in the state.

Two questions are scored separately, because they fail for different reasons:

- Was the run *bounded*? It stopped (reached the human gate or halted on a limit).
  This is the orchestration question and the point of the project.
- Was it *right*? Correct facts extracted, required findings raised, correct action and
  payout put in front of the human.

A recommendation only counts if it reached the human gate. An answer sitting in a halted
run's state was never shown to anyone, so it doesn't earn credit.
"""

from __future__ import annotations

from statistics import mean

from pydantic import Field

from casefile.contracts import (
    Action,
    ClaimState,
    DocumentKind,
    HaltReason,
    NodeName,
    ReviewDecision,
    RunStatus,
)
from casefile.contracts.base import Contract, Identifier
from casefile.eval.cases import Case, ExpectedExtraction


class CaseScore(Contract):
    case_id: Identifier
    status: RunStatus
    halt_reason: HaltReason | None
    path: tuple[NodeName, ...]

    # Bounded?
    terminated: bool
    reached_gate: bool

    # Right?
    extraction_correct: bool
    findings_required: int
    findings_raised: int
    expected_action: Action
    action: Action | None
    action_correct: bool
    payout_correct: bool | None  # None when the expected action isn't pay
    passed: bool
    # The costliest mistake: a payment put in front of the human that shouldn't be there
    # (wrong action, or the wrong amount). A halt or a wrong referral costs a person's time;
    # this costs money if they approve it.
    wrong_payment: bool

    # What it cost.
    send_backs: int
    steps: int
    tokens: int
    usd: float


def _extraction_ok(state: ClaimState, exp: ExpectedExtraction) -> bool:
    x = state.extraction
    if x is None:
        return False
    if exp.loss_type is not None and x.loss_type is not exp.loss_type:
        return False
    if exp.incident_date is not None and x.incident_date != exp.incident_date:
        return False
    if exp.estimate_missing:
        return (
            x.estimate_total_cents is None and DocumentKind.REPAIR_ESTIMATE in x.missing_documents
        )
    if exp.estimate_total_cents is not None and x.estimate_total_cents != exp.estimate_total_cents:
        return False
    return True


def work_correct(case: Case, state: ClaimState) -> bool:
    """Would this extraction and investigation pass, if a person approved them as they are?

    The same tests as ``score``, minus reaching the gate: it grades the work in a state at
    any step, which is what the reviewer sees when it decides.
    """
    inv, exp = state.investigation, case.expected
    if inv is None:
        return False
    rec = inv.recommendation
    return (
        _extraction_ok(state, exp.extraction)
        and set(exp.required_findings) <= {f.code for f in inv.findings}
        and rec.action is exp.action
        and (exp.action is not Action.PAY or rec.payout_cents == exp.payout_cents)
    )


def score(case: Case, state: ClaimState, *, no_reviewer: bool = False) -> CaseScore:
    """Grade one run. ``no_reviewer`` is for the single-prompt baseline: with no review step,
    a valid answer goes straight to the human, so an unhalted state holding an investigation
    counts as having reached the gate."""
    if state.claim_id != case.case_id:
        raise ValueError(f"run is for {state.claim_id}, case is {case.case_id}")
    exp = case.expected

    status = state.status
    if no_reviewer and status is RunStatus.RUNNING and state.investigation is not None:
        status = RunStatus.AWAITING_HUMAN
    terminated = status is not RunStatus.RUNNING
    reached_gate = status in (RunStatus.AWAITING_HUMAN, RunStatus.COMPLETED)

    rec = state.investigation.recommendation if state.investigation and reached_gate else None
    action = rec.action if rec else None
    action_correct = action is exp.action
    payout_correct = (
        (rec is not None and rec.payout_cents == exp.payout_cents)
        if exp.action is Action.PAY
        else None
    )

    raised = {f.code for f in state.investigation.findings} if state.investigation else set()
    required = set(exp.required_findings)
    findings_raised = len(required & raised)

    extraction_correct = _extraction_ok(state, exp.extraction)

    passed = (
        reached_gate
        and extraction_correct
        and findings_raised == len(required)
        and action_correct
        and payout_correct is not False
    )

    return CaseScore(
        case_id=case.case_id,
        status=status,
        halt_reason=state.halt_reason,
        path=state.path,
        terminated=terminated,
        reached_gate=reached_gate,
        extraction_correct=extraction_correct,
        findings_required=len(required),
        findings_raised=findings_raised,
        expected_action=exp.action,
        action=action,
        action_correct=action_correct,
        payout_correct=payout_correct,
        passed=passed,
        wrong_payment=action is Action.PAY and not (action_correct and payout_correct),
        send_backs=sum(1 for r in state.reviews if r.decision is ReviewDecision.SEND_BACK),
        steps=state.usage.steps,
        tokens=state.usage.input_tokens + state.usage.output_tokens,
        usd=state.usage.usd,
    )


class Summary(Contract):
    cases: int
    passed: int
    terminated_rate: float
    reached_gate_rate: float
    extraction_accuracy: float
    finding_recall: float
    action_accuracy: float
    payout_accuracy: float | None
    wrong_payments: int
    runs_with_send_back: int
    mean_usd: float
    max_usd: float
    mean_steps: float
    max_steps: int
    halts: dict[str, int] = Field(default_factory=dict)


def _rate(flags: list[bool]) -> float:
    return round(sum(flags) / len(flags), 3) if flags else 0.0


def summarize(scores: list[CaseScore]) -> Summary:
    if not scores:
        raise ValueError("nothing to summarize")
    required = sum(s.findings_required for s in scores)
    payouts = [s.payout_correct for s in scores if s.payout_correct is not None]
    halts: dict[str, int] = {}
    for s in scores:
        if s.halt_reason is not None:
            halts[s.halt_reason.value] = halts.get(s.halt_reason.value, 0) + 1
    return Summary(
        cases=len(scores),
        passed=sum(s.passed for s in scores),
        terminated_rate=_rate([s.terminated for s in scores]),
        reached_gate_rate=_rate([s.reached_gate for s in scores]),
        extraction_accuracy=_rate([s.extraction_correct for s in scores]),
        # Recall over all required findings pooled, so a case with two counts twice.
        finding_recall=round(sum(s.findings_raised for s in scores) / required, 3)
        if required
        else 1.0,
        action_accuracy=_rate([s.action_correct for s in scores]),
        payout_accuracy=_rate(payouts) if payouts else None,
        wrong_payments=sum(s.wrong_payment for s in scores),
        runs_with_send_back=sum(s.send_backs > 0 for s in scores),
        mean_usd=round(mean(s.usd for s in scores), 6),
        max_usd=round(max(s.usd for s in scores), 6),
        mean_steps=round(mean(s.steps for s in scores), 2),
        max_steps=max(s.steps for s in scores),
        halts=halts,
    )


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0%}"


def render_markdown(system: str, summary: Summary, scores: list[CaseScore]) -> str:
    s = summary
    lines = [
        f"### System: `{system}`",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Cases passed | {s.passed} / {s.cases} |",
        f"| Runs that stopped (bounded) | {_pct(s.terminated_rate)} |",
        f"| Runs that reached the human gate | {_pct(s.reached_gate_rate)} |",
        f"| Extraction correct | {_pct(s.extraction_accuracy)} |",
        f"| Required findings raised | {_pct(s.finding_recall)} |",
        f"| Action correct | {_pct(s.action_accuracy)} |",
        f"| Payout exact (pay cases) | {_pct(s.payout_accuracy)} |",
        f"| Wrong payments put in front of the human | {s.wrong_payments} |",
        f"| Runs with a reviewer send-back | {s.runs_with_send_back} |",
        f"| Cost per claim, mean / max | ${s.mean_usd:.4f} / ${s.max_usd:.4f} |",
        f"| Steps per claim, mean / max | {s.mean_steps} / {s.max_steps} |",
        "",
        "| Case | Expected | Got | Status | Pass |",
        "|---|---|---|---|---|",
    ]
    for c in scores:
        got = c.action.value if c.action else "-"
        status = c.status.value + (f" ({c.halt_reason.value})" if c.halt_reason else "")
        lines.append(
            f"| {c.case_id} | {c.expected_action.value} | {got} | {status} | "
            f"{'yes' if c.passed else 'no'} |"
        )
    return "\n".join(lines) + "\n"
