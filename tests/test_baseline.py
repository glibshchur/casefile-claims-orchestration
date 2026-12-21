"""The single-prompt baseline: one call, the same inputs and rules, graded the same way."""

from __future__ import annotations

from test_graph import CASE, PAYOUT, extraction, investigation

from casefile import baseline
from casefile.agents import prompts
from casefile.baseline import SingleAnswer, run_single_prompt
from casefile.contracts import Action, ClaimState, HaltReason, RunStatus
from casefile.eval.scoring import score
from casefile.model import ScriptedClient


def arrived() -> ClaimState:
    return ClaimState(claim_id=CASE.case_id, packet=CASE.packet)


def answer(payout: int = PAYOUT, **extraction_overrides) -> str:
    return SingleAnswer(
        extraction=extraction(**extraction_overrides), investigation=investigation(payout)
    ).model_dump_json()


def run(*answers: str) -> tuple[ClaimState, ScriptedClient]:
    client = ScriptedClient(answers)
    return run_single_prompt(arrived(), client, CASE.policy, CASE.prior_claims), client


def test_a_right_answer_passes_in_one_call():
    final, client = run(answer())
    assert len(client.requests) == 1 and client.remaining == 0
    assert final.status is RunStatus.RUNNING  # nothing in the graph's sense moved it on
    graded = score(CASE, final, no_reviewer=True)
    assert graded.passed and graded.reached_gate and graded.action is Action.PAY
    assert graded.usd == final.usage.usd > 0


def test_without_the_flag_the_same_state_does_not_reach_the_gate():
    # The flag is what lets an unreviewed answer count; the graph's runs never get it.
    final, _ = run(answer())
    assert not score(CASE, final).reached_gate


def test_an_overpaying_answer_is_refused_by_the_same_state_rules():
    final, _ = run(answer(payout=PAYOUT + 1))
    assert final.status is RunStatus.HALTED
    assert final.halt_reason is HaltReason.INVALID_OUTPUT
    graded = score(CASE, final, no_reviewer=True)
    assert not graded.passed and not graded.reached_gate


def test_an_answer_that_is_not_the_contract_halts():
    final, _ = run("{}")
    assert final.halt_reason is HaltReason.INVALID_OUTPUT


def test_an_underpaying_answer_reaches_the_human_and_fails_on_the_amount():
    final, _ = run(answer(payout=PAYOUT - 10_000))
    graded = score(CASE, final, no_reviewer=True)
    assert graded.reached_gate and graded.action_correct
    assert graded.payout_correct is False and not graded.passed


def test_it_gets_the_same_documents_records_and_rules_but_no_computed_figures():
    _, client = run(answer())
    ((request, cap),) = client.requests
    assert request.node == baseline.NODE
    assert prompts.TRIAGE_RULES in request.system
    assert all(d.doc_id in request.prompt for d in CASE.packet.documents)
    assert CASE.policy.record_id in request.prompt
    assert "Maximum payable:" not in request.prompt  # the graph's code-computed line
    assert cap == 4_096
