"""Start, resume, replay and decide claim runs, with a snapshot after every step.

    uv run python -m casefile.runs list
    uv run python -m casefile.runs show <run_id>
    uv run python -m casefile.runs replay <run_id> [--from <seq>]
    uv run python -m casefile.runs resume <run_id>
    uv run python -m casefile.runs review <run_id>
    uv run python -m casefile.runs decide <run_id> --seen <seq> --approver <id> --approve|--reject
    uv run python -m casefile.runs settle <run_id>
    uv run python -m casefile.runs restore <results.json>

**Start** records every model answer to ``results/recordings/<run_id>.jsonl`` and saves a
snapshot after each step. **Resume** picks a stopped run up from its last snapshot, for when
a process dies mid-claim. **Replay** re-runs a claim from any snapshot with the recorded
answers instead of the model, writes nothing, and checks it ends exactly where the original
did. That's the proof that a stored run is a complete record of what happened.
**Restore** rebuilds an eval's runs in an empty database from their committed recordings,
under their original ids, with no model and no key: what a fresh clone needs before the
review UI has anything to show.

**The human gate** (step 7). A run that reaches the gate stops with its recommendation
parked: no process waits on it, because a person may take hours. **Review** prints what the
person is deciding on. **Decide** records their decision as a new snapshot, but only on the
exact snapshot they reviewed (``--seen``), so nobody approves something that changed after
they looked. An approval is then **settled**: written to the claims system, through the one
check in ``casefile.claims``. Settling is safe to repeat after a crash.

A known gap, kept visible: if a process dies after a model call was paid for but before its
step was saved, that call's cost is missing from the claim's usage. At most one call per
crash; closing it would need the cost written before the call returns.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from casefile.agents import RecordsSource, make_workers
from casefile.claims import ClaimsConflict, ClaimsSystem, NotApproved
from casefile.contracts import ClaimState, HumanDecision, RunStatus
from casefile.graph import run_claim
from casefile.model import ModelClient, RecordingClient, ReplayClient
from casefile.model.cassette import ReplayMismatch
from casefile.store import Run, Snapshot, SnapshotStore, latest, new_run_id
from casefile.tracing import configure as configure_tracing
from casefile.tracing import record_outcome, run_span

RECORDINGS_DIR = Path(__file__).resolve().parents[2] / "results" / "recordings"


def _drive(
    run_id: str,
    state: ClaimState,
    client: RecordingClient | ReplayClient,
    records: RecordsSource,
    store: SnapshotStore,
    next_seq: int,
) -> ClaimState:
    seq = next_seq

    def save(s: ClaimState) -> None:
        nonlocal seq
        store.save(Snapshot(run_id, seq, s, client.lines))
        seq += 1

    return run_claim(state, make_workers(client, records), on_step=save)


def start_run(
    state: ClaimState,
    *,
    client: ModelClient,
    records: RecordsSource,
    store: SnapshotStore,
    recordings_dir: Path = RECORDINGS_DIR,
) -> tuple[str, ClaimState]:
    """Run a new claim to the end. Returns the run id and the final state."""
    run_id = new_run_id(state.claim_id)
    recording = recordings_dir / f"{run_id}.jsonl"
    store.start_run(Run(run_id, state.claim_id, client.model, str(recording)))
    with run_span("claim.run", run_id, state.claim_id) as span:
        # Not gen_ai.request.model: trace viewers count spans with GenAI attributes as model
        # calls, and this span is the whole run.
        span.set_attribute("casefile.model", client.model)
        recorder = RecordingClient(client, recording)
        store.save(Snapshot(run_id, 0, state, 0))  # the claim as it arrived
        final = _drive(run_id, state, recorder, records, store, next_seq=1)
        record_outcome(span, final)
    return run_id, final


def resume_run(
    run_id: str, *, client: ModelClient, records: RecordsSource, store: SnapshotStore
) -> ClaimState:
    """Carry on from the last snapshot. A run that already stopped is returned as it is."""
    last = latest(store, run_id)
    if last.state.status is not RunStatus.RUNNING:
        return last.state
    recording = store.run(run_id).recording
    assert recording is not None
    with run_span("claim.resume", run_id, last.state.claim_id) as span:
        span.set_attribute("casefile.resumed_from_seq", last.seq)
        recorder = RecordingClient(client, Path(recording), keep=last.recording_offset)
        final = _drive(run_id, last.state, recorder, records, store, next_seq=last.seq + 1)
        record_outcome(span, final)
    return final


@dataclass(frozen=True)
class Replay:
    run_id: str
    from_seq: int
    final: ClaimState
    stored: ClaimState
    unused_answers: int

    @property
    def matches(self) -> bool:
        """Same final state as the stored run, and every recorded answer was needed."""
        return self.final == self.stored and self.unused_answers == 0


def replay_run(
    run_id: str, *, records: RecordsSource, store: SnapshotStore, from_seq: int = 0
) -> Replay:
    """Re-run from snapshot ``from_seq`` on the recorded answers. Writes nothing.

    A replay re-runs what the machine did, so it's compared with the last snapshot before a
    person decided. The decision and the settlement are inputs from outside, recorded in the
    snapshots after it, not something a replay can reproduce.
    """
    snaps = store.snapshots(run_id)
    start = next((s for s in snaps if s.seq == from_seq), None)
    if start is None:
        raise ValueError(f"run {run_id} has no snapshot {from_seq} (0 to {snaps[-1].seq})")
    machine = [s for s in snaps if s.state.human_decision is None]
    if start.seq > machine[-1].seq:
        raise ValueError(f"snapshot {from_seq} is after the human decision: nothing to replay")
    recording = store.run(run_id).recording
    assert recording is not None
    client = ReplayClient(Path(recording), skip=start.recording_offset)
    with run_span("claim.replay", run_id, start.state.claim_id, replay=True) as span:
        span.set_attribute("casefile.replayed_from_seq", from_seq)
        final = run_claim(start.state, make_workers(client, records))
        record_outcome(span, final)
    return Replay(run_id, from_seq, final, machine[-1].state, client.unused)


def restore_run(
    run_id: str,
    state: ClaimState,
    *,
    recording: Path,
    records: RecordsSource,
    store: SnapshotStore,
) -> ClaimState:
    """Rebuild a recorded run in a store that doesn't have it, from the recording alone.

    Same run id, same snapshots, same recording offsets, so the rebuilt run can be replayed
    from any snapshot like the original. It ends where the machine stopped: a person's
    decision isn't in the recording, so a restored claim waits at the gate again. Traced as a
    replay, so the committed trace files are left alone.
    """
    client = ReplayClient(recording)
    store.start_run(Run(run_id, state.claim_id, client.model, str(recording)))
    with run_span("claim.restore", run_id, state.claim_id, replay=True) as span:
        store.save(Snapshot(run_id, 0, state, 0))
        final = _drive(run_id, state, client, records, store, next_seq=1)
        record_outcome(span, final)
    if client.unused:
        raise ReplayMismatch(f"{run_id}: {client.unused} recorded answers were never asked for")
    return final


def restore_results(results: Path, store: SnapshotStore) -> list[tuple[str, ClaimState | None]]:
    """Restore every run an eval results file names. Runs already in the store are skipped."""
    from casefile.contracts import BudgetLimits
    from casefile.eval.cases import DEFAULT_DIR, load_case

    data = json.loads(results.read_text())
    limits = BudgetLimits(max_usd=data["max_usd"]) if data.get("max_usd") else BudgetLimits()
    have = {r.run_id for r in store.runs()}
    done: list[tuple[str, ClaimState | None]] = []
    for claim_id, run_id in data["runs"].items():
        if run_id in have:
            done.append((run_id, None))
            continue
        case = load_case(DEFAULT_DIR / f"{claim_id}.yaml")
        arrived = ClaimState(claim_id=case.case_id, packet=case.packet, limits=limits)
        final = restore_run(
            run_id,
            arrived,
            recording=RECORDINGS_DIR / f"{run_id}.jsonl",
            records=records_for(claim_id),
            store=store,
        )
        done.append((run_id, final))
    return done


# --- the human gate -------------------------------------------------------------------------


class NotAwaitingHuman(RuntimeError):
    """Only a claim parked at the gate can be decided."""


class StaleDecision(RuntimeError):
    """The claim changed after the person looked at it."""


def decide_run(
    run_id: str,
    *,
    store: SnapshotStore,
    seen_seq: int,
    approver: str,
    approved: bool,
    note: str | None = None,
    now: datetime | None = None,
) -> ClaimState:
    """Record a person's decision on the snapshot they reviewed. Writes nothing outside."""
    last = latest(store, run_id)
    if last.seq != seen_seq:
        raise StaleDecision(f"{run_id} is at snapshot {last.seq}; you reviewed {seen_seq}")
    if last.state.status is not RunStatus.AWAITING_HUMAN:
        raise NotAwaitingHuman(f"{run_id} is {last.state.status.value}, not awaiting a decision")
    with run_span("human.decision", run_id, last.state.claim_id) as span:
        span.set_attribute("casefile.approver", approver)
        span.set_attribute("casefile.approved", approved)
        span.set_attribute("casefile.decided_on_seq", seen_seq)
        decision = HumanDecision(
            approver=approver, approved=approved, note=note, decided_at=now or datetime.now(UTC)
        )
        state = last.state.evolve(human_decision=decision, status=RunStatus.COMPLETED)
        store.save(Snapshot(run_id, last.seq + 1, state, last.recording_offset))
    return state


def settle_run(run_id: str, *, store: SnapshotStore, claims: ClaimsSystem) -> ClaimState:
    """Write an approved claim to the claims system, once. Safe to call again."""
    last = latest(store, run_id)
    if last.state.settlement is not None:
        return last.state
    with run_span("claims_system.write", run_id, last.state.claim_id) as span:
        receipt = claims.write(last.state, run_id)  # the gate: raises unless a person approved
        span.set_attribute("casefile.settlement.reference", receipt.reference)
        span.set_attribute("casefile.settlement.action", receipt.action.value)
        if receipt.payout_cents is not None:
            span.set_attribute("casefile.settlement.payout_cents", receipt.payout_cents)
        state = last.state.evolve(settlement=receipt)
        store.save(Snapshot(run_id, last.seq + 1, state, last.recording_offset))
    return state


# Refusals: the gate doing its job. Callers show them plainly, as messages, not as crashes.
REFUSALS = (StaleDecision, NotAwaitingHuman, NotApproved, ClaimsConflict)


def decide_and_settle(
    run_id: str,
    *,
    store: SnapshotStore,
    claims: ClaimsSystem,
    seen_seq: int,
    approver: str,
    approved: bool,
    note: str | None = None,
) -> ClaimState:
    """A person's decision and, for an approval, the write to the claims system.

    What the command line's ``decide`` and the review UI's buttons both do, so neither has
    gate logic of its own. A rejection writes nothing outside.
    """
    state = decide_run(
        run_id, store=store, seen_seq=seen_seq, approver=approver, approved=approved, note=note
    )
    if approved:
        state = settle_run(run_id, store=store, claims=claims)
    return state


def review_text(state: ClaimState, seq: int) -> str:
    """What the person at the gate is deciding on, in one screen."""
    lines = [f"{state.claim_id}: {_describe(state)}, snapshot {seq}"]
    if state.investigation is None:
        return "\n".join([*lines, "No recommendation: this claim needs manual handling."])
    rec = state.investigation.recommendation
    payout = f" ${rec.payout_cents / 100:,.2f}" if rec.payout_cents is not None else ""
    lines += ["", f"Recommendation: {rec.action.value.upper()}{payout}", f"  {rec.rationale}"]
    lines.append(f"  evidence: {', '.join(rec.evidence)}")
    lines.append("Findings:" if state.investigation.findings else "Findings: none")
    for f in state.investigation.findings:
        lines.append(f"  [{f.severity.value}] {f.code.value}: {f.detail}")
        lines.append(f"      evidence: {', '.join(f.evidence)}")
    sends = sum(r.decision.value == "send_back" for r in state.reviews)
    lines.append(f"Reviewer: approved after {sends} send-back(s)")
    if state.human_decision is not None:
        d = state.human_decision
        verdict = "APPROVED" if d.approved else "REJECTED"
        lines.append(f"Decision: {verdict} by {d.approver} at {d.decided_at:%Y-%m-%d %H:%M} UTC")
        if d.note:
            lines.append(f"  note: {d.note}")
    if state.settlement is not None:
        lines.append(f"Written to the claims system: {state.settlement.reference}")
    return "\n".join(lines)


# --- command line -------------------------------------------------------------------------


def records_for(claim_id: str) -> RecordsSource:
    """In this project the eval cases are the systems of record."""
    from casefile.agents import InMemoryRecords
    from casefile.eval.cases import DEFAULT_DIR, load_case

    case = load_case(DEFAULT_DIR / f"{claim_id}.yaml")
    return InMemoryRecords([case.policy], case.prior_claims)


def open_store():
    from casefile.env import load_env
    from casefile.store import DATABASE_URL_ENV, PostgresStore

    load_env(RECORDINGS_DIR.parents[1] / ".env")
    store = PostgresStore.from_env()
    if store is None:
        raise SystemExit(f"{DATABASE_URL_ENV} is not set: run `make db` and see .env.example")
    return store


def open_claims_system():
    import os

    from casefile.claims import PostgresClaimsSystem
    from casefile.store import DATABASE_URL_ENV

    return PostgresClaimsSystem(os.environ[DATABASE_URL_ENV])


def _describe(s: ClaimState) -> str:
    halt = f" ({s.halt_reason.value})" if s.halt_reason else ""
    return f"{s.status.value}{halt}, {s.usage.steps} steps, ${s.usage.usd:.4f}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="every stored run and how it ended")
    show = sub.add_parser("show", help="a run's snapshots, step by step")
    show.add_argument("run_id")
    replay = sub.add_parser("replay", help="re-run from a snapshot on the recorded answers")
    replay.add_argument("run_id")
    replay.add_argument("--from", dest="from_seq", type=int, default=0)
    resume = sub.add_parser("resume", help="carry on a run that stopped mid-claim")
    resume.add_argument("run_id")
    review = sub.add_parser("review", help="what the person at the gate is deciding on")
    review.add_argument("run_id")
    decide = sub.add_parser("decide", help="record a person's decision, then settle approvals")
    decide.add_argument("run_id")
    decide.add_argument("--seen", type=int, required=True, help="the snapshot you reviewed")
    decide.add_argument("--approver", required=True)
    choice = decide.add_mutually_exclusive_group(required=True)
    choice.add_argument("--approve", action="store_true")
    choice.add_argument("--reject", action="store_true")
    decide.add_argument("--note")
    settle = sub.add_parser("settle", help="finish writing an approved claim after a crash")
    settle.add_argument("run_id")
    restore = sub.add_parser("restore", help="rebuild an eval's runs from their recordings")
    restore.add_argument("results", type=Path, help="an eval results file, e.g. results/....json")
    args = parser.parse_args()
    store = open_store()
    configure_tracing()
    try:
        _run_command(args, store)
    except REFUSALS as refused:
        # Expected refusals: the gate doing its job. Said plainly, not as a crash.
        raise SystemExit(f"refused: {refused}") from None


def _run_command(args: argparse.Namespace, store: SnapshotStore) -> None:
    if args.command == "list":
        for run in store.runs():
            print(f"{run.run_id}  {_describe(latest(store, run.run_id).state)}")
    elif args.command == "restore":
        for run_id, final in restore_results(args.results, store):
            print(f"{run_id}  " + (_describe(final) if final else "already stored, skipped"))
    elif args.command == "show":
        for snap in store.snapshots(args.run_id):
            node = snap.state.path[-1].value if snap.state.path else "(arrived)"
            print(f"{snap.seq:>3}  {node:<13} {_describe(snap.state)}")
    elif args.command == "replay":
        run = store.run(args.run_id)
        result = replay_run(
            args.run_id, records=records_for(run.claim_id), store=store, from_seq=args.from_seq
        )
        print(f"replayed {run.run_id} from snapshot {result.from_seq}")
        print(f"  stored:   {_describe(result.stored)}")
        print(f"  replayed: {_describe(result.final)}")
        print(
            f"  identical final state: {result.final == result.stored}; "
            f"recorded answers left unused: {result.unused_answers}"
        )
        if not result.matches:
            raise SystemExit(1)
    elif args.command == "resume":
        from casefile.model.gemini import GeminiClient

        run = store.run(args.run_id)
        # Carry on with the run's own settings: the recording's header says what they were.
        header = json.loads(Path(run.recording).read_text().splitlines()[0])
        final = resume_run(
            args.run_id,
            client=GeminiClient(run.model, reasoning=header.get("reasoning")),
            records=records_for(run.claim_id),
            store=store,
        )
        print(f"{run.run_id}  {_describe(final)}")
    elif args.command == "review":
        last = latest(store, args.run_id)
        print(review_text(last.state, last.seq))
    elif args.command == "decide":
        state = decide_and_settle(
            args.run_id,
            store=store,
            claims=open_claims_system(),
            seen_seq=args.seen,
            approver=args.approver,
            approved=args.approve,
            note=args.note,
        )
        print(review_text(state, latest(store, args.run_id).seq))
    elif args.command == "settle":
        state = settle_run(args.run_id, store=store, claims=open_claims_system())
        print(review_text(state, latest(store, args.run_id).seq))


if __name__ == "__main__":
    main()
