"""Where claim state lives between steps: one snapshot per step, never overwritten.

A run is a numbered sequence of snapshots. Snapshot 0 is the claim as it arrived; snapshot n
is the whole ``ClaimState`` after the n-th step that changed it. Nothing is ever updated in
place, so the history of a claim can be read back exactly as it happened, and any snapshot
can be the starting point of a resume or a replay.

Each snapshot also stores ``recording_offset``: how many lines of the run's model recording
had been written when it was taken. That's what lets a replay start halfway through a run and
be served the answers from that point on, not the ones the run had already used.

Two stores, one interface. ``PostgresStore`` is the real one. ``MemoryStore`` keeps the same
rules in a dict, so the graph tests run with no database. A shared test suite runs against
both, so they can't drift apart.

Why our own table and not LangGraph's Postgres checkpointer: its checkpoints are opaque,
framework-versioned blobs. Ours are plain JSON of a versioned contract, so "which claims
stopped on the dollar ceiling last week?" is one SQL query, and a snapshot outlives an
upgrade of the graph library.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import Protocol

from casefile.contracts import ClaimState

SCHEMA = """
create table if not exists runs (
    run_id      text primary key,
    claim_id    text not null,
    model       text not null,
    recording   text,
    started_at  timestamptz not null default now()
);

create table if not exists snapshots (
    run_id            text not null references runs (run_id),
    seq               integer not null check (seq >= 0),
    -- Copied out of the state so the common questions need no JSON: where is it, what did
    -- it cost. The state column stays the source of truth.
    last_node         text,
    status            text not null,
    steps             integer not null,
    usd               double precision not null,
    recording_offset  integer not null default 0,
    state             jsonb not null,
    taken_at          timestamptz not null default now(),
    primary key (run_id, seq)
);
"""


class SnapshotConflict(RuntimeError):
    """A snapshot number was written twice: two processes are driving the same run."""


class UnknownRun(KeyError):
    pass


def new_run_id(claim_id: str) -> str:
    return f"{claim_id}-{uuid.uuid4().hex[:8]}"


@dataclass(frozen=True)
class Run:
    run_id: str
    claim_id: str
    model: str
    recording: str | None


@dataclass(frozen=True)
class Snapshot:
    run_id: str
    seq: int
    state: ClaimState
    recording_offset: int = 0


class SnapshotStore(Protocol):
    def start_run(self, run: Run) -> None: ...

    def save(self, snapshot: Snapshot) -> None:
        """Append one snapshot. Raises ``SnapshotConflict`` if its number is taken."""
        ...

    def run(self, run_id: str) -> Run: ...

    def runs(self) -> list[Run]: ...

    def snapshots(self, run_id: str) -> list[Snapshot]:
        """Every snapshot of a run, in order. Each one is re-validated as it's loaded."""
        ...


def latest(store: SnapshotStore, run_id: str) -> Snapshot:
    snaps = store.snapshots(run_id)
    if not snaps:
        raise UnknownRun(f"run {run_id!r} has no snapshots")
    return snaps[-1]


# --- in memory ---------------------------------------------------------------------------


class MemoryStore:
    def __init__(self) -> None:
        self._runs: dict[str, Run] = {}
        # Per run: (seq, state as JSON, recording offset). Kept as JSON and parsed back on
        # read, exactly like Postgres, so a state that can't survive the round trip fails in
        # the tests too, not only in production.
        self._rows: dict[str, list[tuple[int, str, int]]] = {}

    def start_run(self, run: Run) -> None:
        if run.run_id in self._runs:
            raise SnapshotConflict(f"run {run.run_id!r} already exists")
        self._runs[run.run_id] = run
        self._rows[run.run_id] = []

    def save(self, snapshot: Snapshot) -> None:
        rows = self._rows.get(snapshot.run_id)
        if rows is None:
            raise UnknownRun(snapshot.run_id)
        if any(seq == snapshot.seq for seq, _, _ in rows):
            raise SnapshotConflict(f"{snapshot.run_id} snapshot {snapshot.seq} already exists")
        rows.append((snapshot.seq, snapshot.state.model_dump_json(), snapshot.recording_offset))

    def run(self, run_id: str) -> Run:
        try:
            return self._runs[run_id]
        except KeyError:
            raise UnknownRun(run_id) from None

    def runs(self) -> list[Run]:
        return list(self._runs.values())

    def snapshots(self, run_id: str) -> list[Snapshot]:
        self.run(run_id)
        return [
            Snapshot(run_id, seq, ClaimState.model_validate_json(state), offset)
            for seq, state, offset in sorted(self._rows[run_id])
        ]


# --- Postgres -----------------------------------------------------------------------------

DATABASE_URL_ENV = "CASEFILE_DATABASE_URL"
LOCAL_DATABASE_URL = "postgresql://casefile:casefile@localhost:5433/casefile"


class PostgresStore:
    def __init__(self, url: str):
        import psycopg  # only real runs need the driver loaded

        self._errors = psycopg.errors
        self._conn = psycopg.connect(url, autocommit=True)
        self._conn.execute(SCHEMA)

    @classmethod
    def from_env(cls) -> PostgresStore | None:
        url = os.environ.get(DATABASE_URL_ENV)
        return cls(url) if url else None

    def close(self) -> None:
        self._conn.close()

    def start_run(self, run: Run) -> None:
        try:
            self._conn.execute(
                "insert into runs (run_id, claim_id, model, recording) values (%s, %s, %s, %s)",
                (run.run_id, run.claim_id, run.model, run.recording),
            )
        except self._errors.UniqueViolation:
            raise SnapshotConflict(f"run {run.run_id!r} already exists") from None

    def save(self, snapshot: Snapshot) -> None:
        state = snapshot.state
        try:
            self._conn.execute(
                """
                insert into snapshots
                    (run_id, seq, last_node, status, steps, usd, recording_offset, state)
                values (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                """,
                (
                    snapshot.run_id,
                    snapshot.seq,
                    state.path[-1].value if state.path else None,
                    state.status.value,
                    state.usage.steps,
                    state.usage.usd,
                    snapshot.recording_offset,
                    state.model_dump_json(),
                ),
            )
        except self._errors.UniqueViolation:
            raise SnapshotConflict(
                f"{snapshot.run_id} snapshot {snapshot.seq} already exists"
            ) from None
        except self._errors.ForeignKeyViolation:
            raise UnknownRun(snapshot.run_id) from None

    def run(self, run_id: str) -> Run:
        row = self._conn.execute(
            "select run_id, claim_id, model, recording from runs where run_id = %s", (run_id,)
        ).fetchone()
        if row is None:
            raise UnknownRun(run_id)
        return Run(*row)

    def runs(self) -> list[Run]:
        rows = self._conn.execute(
            "select run_id, claim_id, model, recording from runs order by started_at, run_id"
        ).fetchall()
        return [Run(*row) for row in rows]

    def snapshots(self, run_id: str) -> list[Snapshot]:
        self.run(run_id)
        rows = self._conn.execute(
            "select seq, state::text, recording_offset from snapshots "
            "where run_id = %s order by seq",
            (run_id,),
        ).fetchall()
        # Re-validated on the way out: a snapshot edited by hand into an impossible state
        # (say, a payout above the limit) can't be loaded and resumed.
        return [
            Snapshot(run_id, seq, ClaimState.model_validate_json(state), offset)
            for seq, state, offset in rows
        ]
