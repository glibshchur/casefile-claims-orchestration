"""The trace tells the same story as the claim: same path, same cost, same ending.

The ship gate reads each run's node path from its trace. So the property tested here, again
and again, is ``path_from_trace(run) == final.path``: on the happy path, with send-backs,
through a crash and its resume, when a limit stops the run, and across 100 random runs.
"""

from __future__ import annotations

import json
import random

import pytest
from factories import new_state
from fakes import approve, send_back, workers
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from test_graph import RECORDS, extraction, investigation
from test_runs import Crash, CrashingClient, arrived, script_with_send_back

from casefile import tracing
from casefile.claims import MemoryClaimsSystem
from casefile.contracts import BudgetLimits, NodeName, ReviewIssueCode, ReviewTarget, RunStatus
from casefile.graph import run_claim
from casefile.model import ScriptedClient
from casefile.runs import decide_run, replay_run, resume_run, settle_run, start_run
from casefile.store import MemoryStore, latest
from casefile.tracing import RunFileExporter, path_from_spans, path_from_trace


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    tracing.use(SimpleSpanProcessor(exporter))
    yield lambda: [json.loads(s.to_json(indent=None)) for s in exporter.get_finished_spans()]
    tracing.use()


@pytest.fixture
def files(tmp_path):
    directory = tmp_path / "traces"
    tracing.use(SimpleSpanProcessor(RunFileExporter(directory)))
    yield directory
    tracing.use()


def started(tmp_path, answers, **limits):
    store = MemoryStore()
    state = arrived().evolve(limits=BudgetLimits(**limits)) if limits else arrived()
    run_id, final = start_run(
        state,
        client=ScriptedClient(answers),
        records=RECORDS,
        store=store,
        recordings_dir=tmp_path,
    )
    return store, run_id, final


def named(all_spans, name):
    return [s for s in all_spans if s["name"] == name]


# --- the path ------------------------------------------------------------------------------


def test_the_trace_path_is_the_claims_path(tmp_path, spans):
    _, run_id, final = started(tmp_path, script_with_send_back())
    assert path_from_spans(spans()) == final.path
    assert len(final.path) == 12  # a send-back is in there


@pytest.mark.parametrize("seed", range(100))
def test_the_trace_path_matches_on_random_runs(seed, spans):
    rng = random.Random(seed)
    limits = BudgetLimits(
        max_steps=rng.randint(4, 30),
        max_usd=rng.uniform(0.005, 0.1),
        max_send_backs=rng.randint(0, 4),
    )
    script = [
        approve()
        if rng.random() < 0.3
        else send_back(rng.choice(list(ReviewTarget)), rng.choice(list(ReviewIssueCode)))
        for _ in range(30)
    ]
    final = run_claim(new_state().evolve(limits=limits), workers(iter(script)))
    assert path_from_spans(spans()) == final.path


def test_a_halt_shows_on_the_supervisor_check_that_made_it(tmp_path, spans):
    nag = send_back(ReviewTarget.INVESTIGATOR, ReviewIssueCode.MISSED_FINDING, "findings")
    _, _, final = started(tmp_path, [extraction(), investigation(), nag, investigation(), nag])
    assert final.halt_reason.value == "review_loop"

    last_check = named(spans(), "supervisor")[-1]
    assert last_check["attributes"]["casefile.counted"] is False  # not a step of the path
    assert last_check["attributes"]["casefile.halt_reason"] == "review_loop"
    assert last_check["status"]["status_code"] == "ERROR"
    (run,) = named(spans(), "claim.run")
    assert run["attributes"]["casefile.halt_reason"] == "review_loop"
    assert path_from_spans(spans()) == final.path


# --- what the spans carry ----------------------------------------------------------------


def test_every_span_carries_the_run_and_claim_ids(tmp_path, spans):
    _, run_id, _ = started(tmp_path, script_with_send_back())
    for span in spans():
        assert span["attributes"]["casefile.run_id"] == run_id, span["name"]
        assert span["attributes"]["casefile.claim_id"] == "clm-1001"


def test_model_calls_are_children_of_their_node_and_add_up_to_the_bill(tmp_path, spans):
    _, _, final = started(tmp_path, script_with_send_back())
    all_spans = spans()
    by_id = {s["context"]["span_id"]: s for s in all_spans}
    chats = [s for s in all_spans if s["name"].startswith("chat ")]
    assert len(chats) == 5
    assert {by_id[c["parent_id"]]["name"] for c in chats} == {
        "extractor",
        "investigator",
        "reviewer",
    }
    tokens = sum(
        c["attributes"]["gen_ai.usage.input_tokens"] + c["attributes"]["gen_ai.usage.output_tokens"]
        for c in chats
    )
    assert tokens == final.usage.input_tokens + final.usage.output_tokens
    steps_usd = sum(
        s["attributes"]["casefile.usd"] for s in all_spans if "casefile.usd" in s["attributes"]
    )
    assert steps_usd == pytest.approx(final.usage.usd)
    assert chats[0]["attributes"]["gen_ai.request.max_tokens"] == 2_048


def test_a_send_back_is_visible_on_the_reviewer_span(tmp_path, spans):
    started(tmp_path, script_with_send_back())
    first, second = named(spans(), "reviewer")
    assert first["attributes"]["casefile.review.decision"] == "send_back"
    assert first["attributes"]["casefile.review.send_back_to"] == "investigator"
    assert first["attributes"]["casefile.review.issues"] == ["wrong_amount"]
    assert second["attributes"]["casefile.review.decision"] == "approve"


def test_a_refused_answer_is_an_error_on_its_model_call(tmp_path, spans):
    _, _, final = started(tmp_path, [extraction(), "not json"])
    assert final.halt_reason.value == "invalid_output"
    chat = [s for s in spans() if s["name"].startswith("chat ")][-1]
    assert chat["status"]["status_code"] == "ERROR"
    assert "Investigation" in chat["attributes"]["casefile.error"]
    (inv,) = named(spans(), "investigator")
    assert inv["attributes"]["casefile.halt_reason"] == "invalid_output"


# --- trace files -------------------------------------------------------------------------


def test_each_run_gets_its_own_trace_file(tmp_path, files):
    _, a, final_a = started(tmp_path, script_with_send_back())
    _, b, final_b = started(tmp_path, [extraction(), investigation(), approve()])
    assert sorted(p.stem for p in files.iterdir()) == sorted([a, b])
    assert path_from_trace(files / f"{a}.jsonl") == final_a.path
    assert path_from_trace(files / f"{b}.jsonl") == final_b.path


def test_a_crashed_and_resumed_run_has_one_trace_with_each_step_once(tmp_path, files):
    store = MemoryStore()
    with pytest.raises(Crash):
        start_run(
            arrived(),
            client=CrashingClient(script_with_send_back(), 3),
            records=RECORDS,
            store=store,
            recordings_dir=tmp_path,
        )
    (run,) = store.runs()
    final = resume_run(
        run.run_id, client=ScriptedClient(script_with_send_back()[2:]), records=RECORDS, store=store
    )

    trace = tracing.read_trace(files / f"{run.run_id}.jsonl")
    assert path_from_spans(trace) == final.path
    names = [s["name"] for s in trace if s["parent_id"] is None]
    assert names == ["claim.run", "claim.resume"]  # two processes, one file
    crashed = [s for s in trace if s["status"]["status_code"] == "ERROR"]
    assert any(e["name"] == "exception" for s in crashed for e in s["events"])


def test_a_replay_is_traced_but_never_written_to_the_runs_file(tmp_path, files, spans):
    # Both processors at once: the file exporter and the in-memory one.
    exporter = InMemorySpanExporter()
    tracing.use(SimpleSpanProcessor(RunFileExporter(files)), SimpleSpanProcessor(exporter))
    store, run_id, _ = started(tmp_path, script_with_send_back())
    before = (files / f"{run_id}.jsonl").read_text()

    assert replay_run(run_id, records=RECORDS, store=store, from_seq=3).matches
    assert (files / f"{run_id}.jsonl").read_text() == before
    replays = [s for s in exporter.get_finished_spans() if s.name == "claim.replay"]
    assert len(replays) == 1 and replays[0].attributes["casefile.replay"] == "true"


def test_the_gate_is_in_the_runs_trace(tmp_path, files):
    store, run_id, final = started(tmp_path, script_with_send_back())
    seen = latest(store, run_id).seq
    decide_run(run_id, store=store, seen_seq=seen, approver="adj-ksmith", approved=True)
    settle_run(run_id, store=store, claims=MemoryClaimsSystem())

    trace = tracing.read_trace(files / f"{run_id}.jsonl")
    (decision,) = [s for s in trace if s["name"] == "human.decision"]
    assert decision["attributes"]["casefile.approver"] == "adj-ksmith"
    assert decision["attributes"]["casefile.decided_on_seq"] == seen
    (write,) = [s for s in trace if s["name"] == "claims_system.write"]
    assert write["attributes"]["casefile.settlement.payout_cents"] == 184_000
    assert path_from_spans(trace) == final.path  # the gate adds no steps to the path


def test_a_trace_with_a_gap_or_a_repeat_is_refused():
    def step(n, name="supervisor"):
        return {"name": name, "attributes": {"casefile.step": n}}

    with pytest.raises(ValueError, match="missing steps"):
        path_from_spans([step(1), step(3)])
    with pytest.raises(ValueError, match="twice"):
        path_from_spans([step(1), step(1)])
    assert path_from_spans([step(2, "extractor"), step(1)]) == (
        NodeName.SUPERVISOR,
        NodeName.EXTRACTOR,
    )


def test_tracing_changes_nothing_about_the_run(tmp_path, spans):
    _, _, traced = started(tmp_path, script_with_send_back())
    tracing.use()
    _, _, untraced = started(tmp_path, script_with_send_back())
    assert traced == untraced
    assert traced.status is RunStatus.AWAITING_HUMAN


def test_a_step_redone_after_a_failed_save_appears_once(tmp_path, files):
    from test_runs import CrashingStore

    store = CrashingStore(crash_on_seq=4)  # the investigator's work is done, its save fails
    with pytest.raises(Crash):
        start_run(
            arrived(),
            client=ScriptedClient(script_with_send_back()),
            records=RECORDS,
            store=store,
            recordings_dir=tmp_path,
        )
    (run,) = store.runs()
    final = resume_run(
        run.run_id, client=ScriptedClient(script_with_send_back()[1:]), records=RECORDS, store=store
    )
    assert path_from_trace(files / f"{run.run_id}.jsonl") == final.path


def test_the_results_check_compares_every_graded_run_with_its_trace(tmp_path, files):
    _, good, final = started(tmp_path, script_with_send_back())
    _, other, _ = started(tmp_path, [extraction(), investigation(), approve()])
    results = tmp_path / "results.json"

    def write(path_for_b):
        results.write_text(
            json.dumps(
                {
                    "scores": [
                        {"case_id": "a", "path": [n.value for n in final.path]},
                        {"case_id": "b", "path": path_for_b},
                        {"case_id": "c", "path": []},
                    ],
                    "runs": {"a": good, "b": other, "c": "clm-1001-nothere"},
                }
            )
        )

    write(["supervisor", "extractor"])  # a graded path the trace doesn't show
    lines = tracing.check_results(results, files)
    assert lines[0].startswith("ok") and "12 steps" in lines[0]
    assert lines[1].startswith("MISMATCH")
    assert lines[2].startswith("MISSING")


def test_only_model_calls_carry_genai_attributes(tmp_path, spans):
    # Trace viewers count spans with gen_ai.* attributes as model calls.
    started(tmp_path, script_with_send_back())
    genai = {s["name"] for s in spans() if any(k.startswith("gen_ai.") for k in s["attributes"])}
    assert genai == {"chat scripted"}
