"""Start, resume and replay claim runs, with a snapshot after every step.

    uv run python -m casefile.runs list
    uv run python -m casefile.runs show <run_id>
    uv run python -m casefile.runs replay <run_id> [--from <seq>]
    uv run python -m casefile.runs resume <run_id>

**Start** records every model answer to ``results/recordings/<run_id>.jsonl`` and saves a
snapshot after each step. **Resume** picks a stopped run up from its last snapshot, for when
a process dies mid-claim. **Replay** re-runs a claim from any snapshot with the recorded
answers instead of the model, writes nothing, and checks it ends exactly where the original
did. That's the proof that a stored run is a complete record of what happened.

A known gap, kept visible: if a process dies after a model call was paid for but before its
step was saved, that call's cost is missing from the claim's usage. At most one call per
crash; closing it would need the cost written before the call returns.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from casefile.agents import RecordsSource, make_workers
from casefile.contracts import ClaimState, RunStatus
from casefile.graph import run_claim
from casefile.model import ModelClient, RecordingClient, ReplayClient
from casefile.store import Run, Snapshot, SnapshotStore, latest, new_run_id

RECORDINGS_DIR = Path(__file__).resolve().parents[2] / "results" / "recordings"


def _drive(
    run_id: str,
    state: ClaimState,
    client: RecordingClient,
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
    recorder = RecordingClient(client, recording)
    store.save(Snapshot(run_id, 0, state, 0))  # the claim as it arrived
    return run_id, _drive(run_id, state, recorder, records, store, next_seq=1)


def resume_run(
    run_id: str, *, client: ModelClient, records: RecordsSource, store: SnapshotStore
) -> ClaimState:
    """Carry on from the last snapshot. A run that already stopped is returned as it is."""
    last = latest(store, run_id)
    if last.state.status is not RunStatus.RUNNING:
        return last.state
    recording = store.run(run_id).recording
    assert recording is not None
    recorder = RecordingClient(client, Path(recording), keep=last.recording_offset)
    return _drive(run_id, last.state, recorder, records, store, next_seq=last.seq + 1)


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
    """Re-run from snapshot ``from_seq`` on the recorded answers. Writes nothing."""
    snaps = store.snapshots(run_id)
    start = next((s for s in snaps if s.seq == from_seq), None)
    if start is None:
        raise ValueError(f"run {run_id} has no snapshot {from_seq} (0 to {snaps[-1].seq})")
    recording = store.run(run_id).recording
    assert recording is not None
    client = ReplayClient(Path(recording), skip=start.recording_offset)
    final = run_claim(start.state, make_workers(client, records))
    return Replay(run_id, from_seq, final, snaps[-1].state, client.unused)


# --- command line -------------------------------------------------------------------------


def _records_for(claim_id: str) -> RecordsSource:
    """In this project the eval cases are the systems of record."""
    from casefile.agents import InMemoryRecords
    from casefile.eval.cases import DEFAULT_DIR, load_case

    case = load_case(DEFAULT_DIR / f"{claim_id}.yaml")
    return InMemoryRecords([case.policy], case.prior_claims)


def _open_store():
    from casefile.env import load_env
    from casefile.store import DATABASE_URL_ENV, PostgresStore

    load_env(RECORDINGS_DIR.parents[1] / ".env")
    store = PostgresStore.from_env()
    if store is None:
        raise SystemExit(f"{DATABASE_URL_ENV} is not set: run `make db` and see .env.example")
    return store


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
    args = parser.parse_args()
    store = _open_store()

    if args.command == "list":
        for run in store.runs():
            print(f"{run.run_id}  {_describe(latest(store, run.run_id).state)}")
    elif args.command == "show":
        for snap in store.snapshots(args.run_id):
            node = snap.state.path[-1].value if snap.state.path else "(arrived)"
            print(f"{snap.seq:>3}  {node:<13} {_describe(snap.state)}")
    elif args.command == "replay":
        run = store.run(args.run_id)
        result = replay_run(
            args.run_id, records=_records_for(run.claim_id), store=store, from_seq=args.from_seq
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
        final = resume_run(
            args.run_id,
            client=GeminiClient(run.model),
            records=_records_for(run.claim_id),
            store=store,
        )
        print(f"{run.run_id}  {_describe(final)}")


if __name__ == "__main__":
    main()
