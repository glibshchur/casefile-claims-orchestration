"""The graph and the real workers, driven by a scripted model. No key, no network.

Two kinds of test. First, the LangGraph graph must behave exactly like the plain driver from
step 3, on the same random scenarios that proved the limits: LangGraph carries the state, it
must not change where a run goes or where it stops. Second, the real workers (real prompts,
real records lookup, real state writes) are run on an eval case with scripted answers,
covering the happy path, both kinds of send-back, and the ways a model's answer is refused.
"""

from __future__ import annotations

import random
from datetime import date

import pytest
from factories import new_state
from fakes import approve, drive, send_back, workers

from casefile.agents import InMemoryRecords, make_workers, prompts
from casefile.contracts import (
    Action,
    BudgetLimits,
    ClaimState,
    DateMeaning,
    DocumentDate,
    Extraction,
    FindingCode,
    HaltReason,
    Investigation,
    LineItem,
    LineItemCategory,
    LossType,
    NodeName,
    Recommendation,
    ReviewIssueCode,
    ReviewTarget,
    RunStatus,
    Vehicle,
)
from casefile.eval.cases import DEFAULT_DIR, find_case, load_case
from casefile.eval.scoring import score
from casefile.graph import build_graph, run_claim
from casefile.model import RecordingClient, ReplayClient, ScriptedClient

SUP, EXT, INV, REV, GATE = (
    NodeName.SUPERVISOR,
    NodeName.EXTRACTOR,
    NodeName.INVESTIGATOR,
    NodeName.REVIEWER,
    NodeName.HUMAN_GATE,
)
HAPPY_PATH = (SUP, EXT, SUP, INV, SUP, REV, SUP, GATE)

# --- the graph behaves exactly like the step 3 driver -------------------------------------


@pytest.mark.parametrize("seed", range(100))
def test_the_graph_takes_the_same_path_as_the_plain_driver(seed):
    rng = random.Random(seed)
    limits = BudgetLimits(
        max_steps=rng.randint(4, 30),
        max_tokens=rng.randint(3_000, 80_000),
        max_usd=rng.uniform(0.005, 0.1),
        max_send_backs=rng.randint(0, 5),
    )
    script = [
        approve()
        if rng.random() < 0.2
        else send_back(
            to=rng.choice(list(ReviewTarget)),
            code=rng.choice(list(ReviewIssueCode)),
            field=rng.choice(["a", "b", None]),
        )
        for _ in range(40)
    ]
    cost = {"input_tokens": rng.randint(200, 6_000), "output_tokens": rng.randint(100, 3_000)}
    start = new_state().evolve(limits=limits)  # the claim the fake workers write for

    by_graph = run_claim(start, workers(iter(script), **cost))
    by_driver = drive(start, workers(iter(script), **cost))

    assert by_graph == by_driver
    assert by_graph.status is not RunStatus.RUNNING


def test_the_graph_needs_a_worker_for_every_node():
    nodes = workers(iter([]))
    del nodes[NodeName.REVIEWER]
    with pytest.raises(ValueError, match="no worker"):
        build_graph(nodes)


# --- the real workers on a real case ----------------------------------------------------

CASE = load_case(DEFAULT_DIR / "clm-1001.yaml")
RECORDS = InMemoryRecords([CASE.policy], CASE.prior_claims)
PAYOUT = 184_000  # min(limit, 234000 estimate) - 50000 deductible


def extraction(**overrides) -> Extraction:
    fields = dict(
        source_doc_ids=("doc-1001-fnol", "doc-1001-estimate"),
        policy_number="pol-30418",
        incident_date=date(2026, 11, 2),
        reported_date=date(2026, 11, 3),
        document_dates=(
            DocumentDate(doc_id="doc-1001-fnol", meaning=DateMeaning.LOSS, date=date(2026, 11, 2)),
        ),
        loss_type=LossType.COLLISION,
        vehicle=Vehicle(vin="2HGFC2F59MH512345", year=2021, make="Honda", model="Civic EX"),
        incident_summary="Rear-ended while stopped at a red light.",
        estimate_line_items=(
            LineItem(
                description="Rear bumper parts",
                category=LineItemCategory.PARTS,
                amount_cents=142_000,
            ),
            LineItem(
                description="Body labor", category=LineItemCategory.LABOR, amount_cents=76_500
            ),
            LineItem(description="Paint", category=LineItemCategory.PAINT, amount_cents=15_500),
        ),
        estimate_total_cents=234_000,
        missing_documents=(),
    )
    return Extraction(**(fields | overrides))


def investigation(payout: int = PAYOUT, evidence=("doc-1001-estimate", "rec-pol-30418")):
    return Investigation(
        findings=(),
        recommendation=Recommendation(
            evidence=evidence,
            rationale="Covered collision, policy in force, estimate below the limit.",
            action=Action.PAY,
            payout_cents=payout,
        ),
    )


def run(*answers, limits: BudgetLimits | None = None, records=RECORDS):
    client = ScriptedClient(answers)
    start = ClaimState(claim_id=CASE.case_id, packet=CASE.packet)
    if limits is not None:
        start = start.evolve(limits=limits)
    return run_claim(start, make_workers(client, records)), client


def prompts_to(client: ScriptedClient, node: NodeName) -> list[str]:
    return [request.prompt for request, _ in client.requests if request.node == node]


def test_the_happy_path_reaches_the_gate_and_passes_the_grader():
    final, client = run(extraction(), investigation(), approve())

    assert final.status is RunStatus.AWAITING_HUMAN
    assert final.path == HAPPY_PATH
    assert final.policy == CASE.policy  # fetched by code, not written by a model
    assert final.prior_claims == ()
    assert client.remaining == 0
    assert score(CASE, final).passed


def test_records_and_computed_figures_are_put_in_front_of_the_investigator():
    _, client = run(extraction(), investigation(), approve())
    (prompt,) = prompts_to(client, INV)
    assert "rec-pol-30418" in prompt
    assert "in force on 2026-11-02: yes" in prompt
    assert "Maximum payable: 184000 cents ($1,840.00)" in prompt
    assert "Prior claims in the 24 months before 2026-11-02: 0" in prompt


def test_a_send_back_to_the_investigator_is_fixed_and_the_run_still_ends():
    wrong = investigation(payout=PAYOUT - 50_000)
    complaint = send_back(ReviewTarget.INVESTIGATOR, ReviewIssueCode.WRONG_AMOUNT)
    final, client = run(extraction(), wrong, complaint, investigation(), approve())

    assert final.status is RunStatus.AWAITING_HUMAN
    assert final.path == (*HAPPY_PATH[:6], SUP, INV, SUP, REV, SUP, GATE)
    assert final.investigation == investigation()
    retry = prompts_to(client, INV)[1]
    assert "sent your previous answer back" in retry and "wrong_amount" in retry
    assert str(PAYOUT - 50_000) in retry  # it sees what it said last time
    assert score(CASE, final).passed


def test_a_send_back_to_the_extractor_redoes_everything_built_on_it():
    misread = extraction(incident_date=date(2026, 11, 3))
    complaint = send_back(ReviewTarget.EXTRACTOR, ReviewIssueCode.EXTRACTION_ERROR, "incident_date")
    final, client = run(
        misread, investigation(), complaint, extraction(), investigation(), approve()
    )

    assert final.status is RunStatus.AWAITING_HUMAN
    assert final.path.count(EXT) == 2 and final.path.count(INV) == 2
    assert final.extraction.incident_date == date(2026, 11, 2)
    retry = prompts_to(client, EXT)[1]
    assert "extraction_error (incident_date)" in retry
    assert "Your previous extraction" in retry
    assert score(CASE, final).passed


def test_a_reviewer_that_never_approves_is_stopped_by_the_loop_guard():
    nag = send_back(ReviewTarget.INVESTIGATOR, ReviewIssueCode.MISSED_FINDING, "findings")
    final, client = run(extraction(), investigation(), nag, investigation(), nag)

    assert final.halt_reason is HaltReason.REVIEW_LOOP
    assert client.remaining == 0
    assert not score(CASE, final).passed  # stopped safely, but no answer reached the gate


def test_an_overpayment_is_refused_by_the_state_and_never_stored():
    final, _ = run(extraction(), investigation(payout=PAYOUT + 1))
    assert final.halt_reason is HaltReason.INVALID_OUTPUT
    assert final.investigation is None
    assert final.path == (SUP, EXT, SUP, INV)  # the failing node still shows in the path


def test_citing_evidence_that_does_not_exist_is_refused():
    made_up = investigation(evidence=("doc-1001-estimate", "rec-pol-99999"))
    final, _ = run(extraction(), made_up)
    assert final.halt_reason is HaltReason.INVALID_OUTPUT
    assert final.investigation is None


def test_a_misread_policy_number_finds_no_record_and_cannot_be_paid():
    final, client = run(extraction(policy_number="pol-30481"), investigation())
    (prompt,) = prompts_to(client, INV)
    assert "none found for policy number pol-30481" in prompt
    assert "Maximum payable: nothing" in prompt
    assert final.halt_reason is HaltReason.INVALID_OUTPUT  # a pay with no policy is refused


def test_the_budget_stops_a_run_partway_and_the_model_is_not_asked_again():
    final, client = run(
        extraction(), investigation(), approve(), limits=BudgetLimits(max_usd=0.004)
    )
    assert final.halt_reason is HaltReason.USD_BUDGET
    assert final.usage.usd <= 0.004
    assert client.remaining > 0  # answers left unused: the calls were never made


def test_a_whole_run_records_and_replays_to_the_same_state(tmp_path):
    path = tmp_path / "clm-1001.jsonl"
    complaint = send_back(ReviewTarget.INVESTIGATOR, ReviewIssueCode.WRONG_AMOUNT)
    live = ScriptedClient([extraction(), investigation(1), complaint, investigation(), approve()])
    start = ClaimState(claim_id=CASE.case_id, packet=CASE.packet)

    recorded = run_claim(start, make_workers(RecordingClient(live, path), RECORDS))
    replayer = ReplayClient(path)
    replayed = run_claim(start, make_workers(replayer, RECORDS))

    assert replayed == recorded
    assert replayer.unused == 0
    assert recorded.status is RunStatus.AWAITING_HUMAN


# --- prompts --------------------------------------------------------------------------


def test_prompts_are_the_same_every_time_for_the_same_state():
    state = ClaimState(claim_id=CASE.case_id, packet=CASE.packet).evolve(
        extraction=extraction(), policy=CASE.policy, prior_claims=()
    )
    assert prompts.investigator_prompt(state) == prompts.investigator_prompt(state.evolve())


def test_computed_figures_say_plainly_when_nothing_is_payable():
    lapsed = load_case(DEFAULT_DIR / "clm-1003.yaml")
    x = lapsed.expected.extraction
    state = ClaimState(claim_id=lapsed.case_id, packet=lapsed.packet).evolve(
        extraction=extraction(
            source_doc_ids=(lapsed.packet.documents[0].doc_id,),
            document_dates=(),
            policy_number=lapsed.policy.policy_number,
            incident_date=x.incident_date,
            reported_date=x.incident_date,
            loss_type=x.loss_type,
        ),
        policy=lapsed.policy,
        prior_claims=(),
    )
    figures = prompts.computed_figures(state)
    assert f"in force on {x.incident_date}: no" in figures
    assert "Maximum payable: nothing (cannot recommend payment: policy not in force" in figures


def test_frequent_claims_are_counted_by_code():
    fraud = load_case(DEFAULT_DIR / "clm-1005.yaml")
    state = ClaimState(claim_id=fraud.case_id, packet=fraud.packet).evolve(
        extraction=extraction(
            source_doc_ids=("doc-1005-fnol",),
            document_dates=(),
            policy_number=fraud.policy.policy_number,
            incident_date=date(2026, 11, 20),
            reported_date=date(2026, 11, 29),
        ),
        policy=fraud.policy,
        prior_claims=fraud.prior_claims,
    )
    assert "Prior claims in the 24 months before 2026-11-20: 3" in prompts.computed_figures(state)


def test_the_finding_codes_in_the_rules_match_the_contract():
    for code in FindingCode:
        assert f"- {code.value}:" in prompts.TRIAGE_RULES
    for action in Action:
        assert f"{action.value}:" in prompts.TRIAGE_RULES


def test_a_corrected_estimate_discards_the_payout_built_on_the_wrong_one():
    # Misread total 300000 makes 250000 payable. Once the total is corrected to 234000, that
    # old investigation overpays: if it were kept, the state would refuse the correction.
    misread = extraction(estimate_total_cents=300_000)
    complaint = send_back(
        ReviewTarget.EXTRACTOR, ReviewIssueCode.EXTRACTION_ERROR, "estimate_total_cents"
    )
    final, _ = run(
        misread, investigation(payout=250_000), complaint, extraction(), investigation(), approve()
    )
    assert final.status is RunStatus.AWAITING_HUMAN
    assert final.investigation.recommendation.payout_cents == PAYOUT


# --- dates are compared by code ----------------------------------------------------------


def dated(*entries: tuple[str, DateMeaning, date], loss: date = date(2026, 11, 20)) -> Extraction:
    return extraction(
        incident_date=loss,
        reported_date=loss,
        document_dates=tuple(DocumentDate(doc_id=d, meaning=m, date=v) for d, m, v in entries),
    )


def texts(case_id: str) -> dict[str, str]:
    return {d.doc_id: d.text for d in find_case(case_id).packet.documents}


def test_loss_dates_that_disagree_are_called_out_with_the_gap():
    # clm-1005: the claim form says 11/20, the police report 11/08
    checks = prompts.date_checks(
        dated(
            ("doc-1005-fnol", DateMeaning.LOSS, date(2026, 11, 20)),
            ("doc-1005-police", DateMeaning.LOSS, date(2026, 11, 8)),
        ),
        texts("clm-1005"),
    )
    assert checks[0] == (
        "Loss dates the documents give: 2026-11-20 (doc-1005-fnol), 2026-11-08 "
        "(doc-1005-police). They disagree, 12 days apart."
    )


def test_an_estimate_written_before_the_loss_is_called_out():
    # clm-1025: the one claim the graph kept paying; the estimate predates the loss by a week
    checks = prompts.date_checks(
        dated(
            ("doc-1025-fnol", DateMeaning.LOSS, date(2026, 10, 9)),
            ("doc-1025-fnol", DateMeaning.REPORT, date(2026, 10, 11)),
            ("doc-1025-estimate", DateMeaning.ESTIMATE, date(2026, 10, 2)),
            ("doc-1025-estimate", DateMeaning.INSPECTION, date(2026, 10, 2)),
            loss=date(2026, 10, 9),
        ),
        texts("clm-1025"),
    )
    assert checks == [
        "Every document that dates the loss gives 2026-10-09.",
        "Estimate in doc-1025-estimate dated 2026-10-02, 7 days before the loss date on the "
        "claim form.",
        "Inspection in doc-1025-estimate dated 2026-10-02, 7 days before the loss date on the "
        "claim form.",
    ]


def test_dates_in_order_say_so_and_a_report_date_is_never_a_conflict():
    checks = prompts.date_checks(
        dated(
            ("doc-fnol", DateMeaning.LOSS, date(2026, 11, 20)),
            ("doc-fnol", DateMeaning.REPORT, date(2026, 11, 22)),
            ("doc-police", DateMeaning.REPORT, date(2026, 11, 21)),  # reported to the police first
            ("doc-estimate", DateMeaning.ESTIMATE, date(2026, 11, 24)),
        ),
        {
            "doc-fnol": "Date of loss: 11/20/2026  Date reported: 11/22/2026",
            "doc-police": "Reported 11/21/2026",
            "doc-estimate": "Estimate date: 2026-11-24",
        },
    )
    assert checks == [
        "Every document that dates the loss gives 2026-11-20.",
        "No estimate or inspection is dated before the loss.",
    ]


def test_the_date_checks_reach_the_investigator_and_the_reviewer():
    _, client = run(extraction(), investigation(), approve())
    for node in (INV, REV):
        (prompt,) = prompts_to(client, node)
        assert "Every document that dates the loss gives 2026-11-02." in prompt


def test_an_extraction_dating_a_document_that_is_not_in_the_claim_is_refused():
    bad = extraction(
        document_dates=(
            DocumentDate(doc_id="doc-invented", meaning=DateMeaning.LOSS, date=date(2026, 11, 2)),
        )
    )
    final, _ = run(bad)
    assert final.halt_reason is HaltReason.INVALID_OUTPUT


def test_the_reviewer_is_told_to_write_its_notes_first():
    assert "Write notes first, before deciding" in prompts.REVIEWER_SYSTEM


@pytest.mark.parametrize(
    ("text", "stated"),
    [
        ("Estimate date: 10/02/2026", True),
        ("dated 10/2/26 at the counter", True),
        ("Field inspection 10/02. Damage consistent", True),  # no year: the month and day
        ("Recorded 2026-10-02", True),
        ("Estimate date: 10/02/2025", False),  # the right day in another year
        ("FIFTH STREET COLLISION  EST 2026-1002", False),  # a document number, not a date
        ("Invoice 10/021", False),
    ],
)
def test_a_date_counts_as_stated_only_when_the_document_writes_it(text, stated):
    assert prompts.stated_in(text, date(2026, 10, 2)) is stated


def test_a_date_read_from_an_estimate_number_is_set_aside_not_compared():
    # clm-2004 (held-out set 1): EST 2026-1187 was read as an estimate dated 2026-11-18,
    # five days before the loss, and a clean claim was held for documents in 5 of 6 runs.
    checks = prompts.date_checks(
        dated(
            ("doc-2004-fnol", DateMeaning.LOSS, date(2026, 11, 23)),
            ("doc-2004-estimate", DateMeaning.ESTIMATE, date(2026, 11, 18)),
            loss=date(2026, 11, 23),
        ),
        texts("clm-2004"),
    )
    assert checks == [
        "Every document that dates the loss gives 2026-11-23.",
        "No estimate or inspection is dated before the loss.",
        "Not compared: doc-2004-estimate does not state 2026-11-18 anywhere, so this "
        "estimate date was not read from it.",
    ]
