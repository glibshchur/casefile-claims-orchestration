"""Stored runs: a snapshot per step, resume after a crash, replay from any snapshot.

Everything runs on the scripted model and the in-memory store, so it's fast and free. The
store itself is checked against Postgres in ``test_store.py``; these tests are about what a
sequence of snapshots lets you do.
"""

from __future__ import annotations

import json

import pytest
from fakes import send_back
from test_graph import CASE, RECORDS, extraction, investigation

from casefile.contracts import (
    BudgetLimits,
    ClaimState,
    HaltReason,
    NodeName,
    ReviewDecision,
    ReviewIssueCode,
    ReviewTarget,
    RunStatus,
)
from casefile.eval.reviews import grade_results, grade_run, render
from casefile.model import ModelReply, ModelRequest, ScriptedClient
from casefile.model.cassette import ReplayMismatch
from casefile.runs import replay_run, restore_run, resume_run, start_run
from casefile.store import MemoryStore, Snapshot, latest

APPROVE_JSON = (
    '{"notes": "All checks out.", "issues": [], "decision": "approve", "send_back_to": null}'
)


def script_with_send_back():
    """A run with a send-back in it, so a replay has a loop to get right."""
    complaint = send_back(ReviewTarget.INVESTIGATOR, ReviewIssueCode.WRONG_AMOUNT)
    return [extraction(), investigation(1), complaint, investigation(), APPROVE_JSON]


def arrived(**limits) -> ClaimState:
    state = ClaimState(claim_id=CASE.case_id, packet=CASE.packet)
    return state.evolve(limits=BudgetLimits(**limits)) if limits else state


def start(tmp_path, answers, store=None, **limits):
    store = store or MemoryStore()
    run_id, final = start_run(
        arrived(**limits),
        client=ScriptedClient(answers),
        records=RECORDS,
        store=store,
        recordings_dir=tmp_path,
    )
    return store, run_id, final


# --- a snapshot per step -----------------------------------------------------------------


def test_every_step_is_saved_starting_with_the_claim_as_it_arrived(tmp_path):
    store, run_id, final = start(tmp_path, script_with_send_back())
    snaps = store.snapshots(run_id)

    assert snaps[0].state == arrived()
    assert snaps[-1].state == final
    assert final.status is RunStatus.AWAITING_HUMAN
    assert len(snaps) == len(final.path) + 1  # one per node visit, plus the arrival
    for before, after in zip(snaps, snaps[1:], strict=False):
        # History only grows: each snapshot's path extends the one before it.
        assert after.state.path[: len(before.state.path)] == before.state.path
        assert after.recording_offset >= before.recording_offset


def test_a_halt_by_the_supervisor_is_saved_too(tmp_path):
    nag = send_back(ReviewTarget.INVESTIGATOR, ReviewIssueCode.MISSED_FINDING, "findings")
    store, run_id, final = start(
        tmp_path, [extraction(), investigation(), nag, investigation(), nag]
    )
    assert final.halt_reason is HaltReason.REVIEW_LOOP
    assert latest(store, run_id).state == final  # the halt itself is a snapshot


# --- replay ------------------------------------------------------------------------------


def test_replay_from_every_snapshot_ends_in_the_same_state(tmp_path):
    store, run_id, final = start(tmp_path, script_with_send_back())
    for snap in store.snapshots(run_id):
        result = replay_run(run_id, records=RECORDS, store=store, from_seq=snap.seq)
        assert result.final == final, f"diverged when replayed from snapshot {snap.seq}"
        assert result.unused_answers == 0
        assert result.matches


def test_a_replay_writes_nothing(tmp_path):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    before = store.snapshots(run_id)
    replay_run(run_id, records=RECORDS, store=store, from_seq=3)
    assert store.snapshots(run_id) == before


def test_a_replay_catches_an_edited_recording(tmp_path):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    recording = tmp_path / f"{run_id}.jsonl"
    lines = recording.read_text().splitlines()
    # Rewrite history: the reviewer's first verdict becomes an approval.
    first_review = next(i for i, s in enumerate(lines) if '"node": "reviewer"' in s)
    edited = json.loads(lines[first_review]) | {"text": APPROVE_JSON}
    lines[first_review] = json.dumps(edited)
    recording.write_text("\n".join(lines) + "\n")

    result = replay_run(run_id, records=RECORDS, store=store)
    assert not result.matches
    assert result.final != result.stored


def test_a_run_is_restored_into_an_empty_store_exactly_from_its_recording(tmp_path):
    # A fresh clone has the recordings but no database: restore must rebuild the same run.
    store, run_id, final = start(tmp_path, script_with_send_back())
    fresh = MemoryStore()
    restored = restore_run(
        run_id,
        arrived(),
        recording=tmp_path / f"{run_id}.jsonl",
        records=RECORDS,
        store=fresh,
    )
    assert restored == final
    assert fresh.snapshots(run_id) == store.snapshots(run_id)  # states and recording offsets
    for snap in fresh.snapshots(run_id):  # and it replays from anywhere, like the original
        assert replay_run(run_id, records=RECORDS, store=fresh, from_seq=snap.seq).matches


def test_a_restore_is_refused_when_the_claim_no_longer_matches_its_recording(tmp_path):
    # e.g. a case file edited after the run: the recorded answers were to other questions
    _, run_id, _ = start(tmp_path, script_with_send_back())
    first, *rest = CASE.packet.documents
    edited = CASE.packet.model_copy(
        update={"documents": (first.model_copy(update={"text": first.text + " Edited."}), *rest)}
    )
    with pytest.raises(ReplayMismatch):
        restore_run(
            run_id,
            ClaimState(claim_id=CASE.case_id, packet=edited),
            recording=tmp_path / f"{run_id}.jsonl",
            records=RECORDS,
            store=MemoryStore(),
        )


def test_replay_from_a_snapshot_that_does_not_exist_is_refused(tmp_path):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    with pytest.raises(ValueError, match="no snapshot 99"):
        replay_run(run_id, records=RECORDS, store=store, from_seq=99)


# --- resume after a crash ----------------------------------------------------------------


class Crash(RuntimeError):
    pass


class CrashingClient(ScriptedClient):
    """Dies on the n-th model call, as a process would if the machine went away."""

    def __init__(self, answers, crash_on_call: int):
        super().__init__(answers)
        self._crash_on = crash_on_call
        self._calls = 0

    def generate(self, request: ModelRequest, max_output_tokens: int) -> ModelReply:
        self._calls += 1
        if self._calls == self._crash_on:
            raise Crash(f"died during call {self._calls} ({request.node})")
        return super().generate(request, max_output_tokens)


class CrashingStore(MemoryStore):
    """Dies while saving snapshot n: after the model was paid, before the step was saved."""

    def __init__(self, crash_on_seq: int):
        super().__init__()
        self._crash_on = crash_on_seq

    def save(self, snapshot: Snapshot) -> None:
        if snapshot.seq == self._crash_on:
            self._crash_on = -1  # only once
            raise Crash(f"died saving snapshot {snapshot.seq}")
        super().save(snapshot)


def uninterrupted(tmp_path):
    return start(tmp_path / "clean", script_with_send_back())[2]


@pytest.mark.parametrize("crash_on_call", [1, 2, 3, 4, 5])
def test_a_run_that_dies_during_a_model_call_resumes_to_the_same_end(tmp_path, crash_on_call):
    store = MemoryStore()
    client = CrashingClient(script_with_send_back(), crash_on_call)
    with pytest.raises(Crash):
        start_run(arrived(), client=client, records=RECORDS, store=store, recordings_dir=tmp_path)
    (run,) = store.runs()
    assert latest(store, run.run_id).state.status is RunStatus.RUNNING  # stopped mid-claim

    # A new process: same answers still to come, starting with the call that died.
    remaining = script_with_send_back()[crash_on_call - 1 :]
    final = resume_run(run.run_id, client=ScriptedClient(remaining), records=RECORDS, store=store)

    assert final == uninterrupted(tmp_path)
    # And the resumed run is still a faithful record: it replays from the very start.
    assert replay_run(run.run_id, records=RECORDS, store=store).matches


def test_a_run_that_dies_after_paying_but_before_saving_redoes_that_step(tmp_path):
    # Snapshot 4 is the investigator's: its answer is already recorded when the save fails.
    store = CrashingStore(crash_on_seq=4)
    with pytest.raises(Crash):
        start_run(
            arrived(),
            client=ScriptedClient(script_with_send_back()),
            records=RECORDS,
            store=store,
            recordings_dir=tmp_path,
        )
    (run,) = store.runs()
    last = latest(store, run.run_id)
    lines_on_disk = len((tmp_path / f"{run.run_id}.jsonl").read_text().splitlines()) - 1
    assert lines_on_disk > last.recording_offset  # an answer the snapshots don't know about

    final = resume_run(
        run.run_id,
        client=ScriptedClient(script_with_send_back()[1:]),
        records=RECORDS,
        store=store,
    )
    assert final == uninterrupted(tmp_path)
    assert replay_run(run.run_id, records=RECORDS, store=store).matches


def test_resuming_a_finished_run_changes_nothing(tmp_path):
    store, run_id, final = start(tmp_path, script_with_send_back())
    count = len(store.snapshots(run_id))
    client = ScriptedClient([])
    assert resume_run(run_id, client=client, records=RECORDS, store=store) == final
    assert len(store.snapshots(run_id)) == count
    assert client.requests == []


def test_a_resumed_run_goes_on_from_the_node_the_supervisor_chose(tmp_path):
    # Die on the investigator's call: the last snapshot is the supervisor visit that chose
    # the investigator. Resuming must go straight there, not visit the supervisor again.
    store = MemoryStore()
    with pytest.raises(Crash):
        start_run(
            arrived(),
            client=CrashingClient(script_with_send_back(), crash_on_call=2),
            records=RECORDS,
            store=store,
            recordings_dir=tmp_path,
        )
    (run,) = store.runs()
    resume_run(
        run.run_id,
        client=ScriptedClient(script_with_send_back()[1:]),
        records=RECORDS,
        store=store,
    )
    path = latest(store, run.run_id).state.path
    sups = [i for i, n in enumerate(path) if n is NodeName.SUPERVISOR]
    assert all(b - a == 2 for a, b in zip(sups, sups[1:], strict=False))  # never two in a row
    assert latest(store, run.run_id).state.reviews[-1].decision is ReviewDecision.APPROVE


# --- grading the reviewer ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("answers", "grades"),
    [
        # wrong payout sent back, then the fixed one approved
        (script_with_send_back(), ["caught", "right"]),
        # a correct investigation sent back anyway, then approved
        (
            [
                extraction(),
                investigation(),
                send_back(ReviewTarget.INVESTIGATOR, ReviewIssueCode.WRONG_AMOUNT),
                investigation(),
                APPROVE_JSON,
            ],
            ["needless", "right"],
        ),
        # a wrong payout waved through
        ([extraction(), investigation(1), APPROVE_JSON], ["missed"]),
    ],
)
def test_each_review_is_graded_on_the_work_it_was_shown(tmp_path, answers, grades):
    store, run_id, _ = start(tmp_path, answers)
    graded = grade_run(CASE, run_id, store.snapshots(run_id))
    assert [g.grade.value for g in graded] == grades
    assert [g.review for g in graded] == list(range(1, len(grades) + 1))


def test_the_reviewer_is_graded_from_a_results_file_alone(tmp_path, monkeypatch):
    # No database and no model: the runs are rebuilt from their recordings.
    import casefile.runs as runs

    _, run_id, _ = start(tmp_path, script_with_send_back())
    monkeypatch.setattr(runs, "RECORDINGS_DIR", tmp_path)
    results = tmp_path / "results.json"
    results.write_text(json.dumps({"runs": {CASE.case_id: run_id}, "max_usd": None}))
    graded = grade_results(results)
    assert [g.grade.value for g in graded] == ["caught", "right"]
    assert "| results.json | 2 | 1 | 0 | 1 | 0 | 100% | 1 of 1 |" in render(
        [("results.json", graded)]
    )
