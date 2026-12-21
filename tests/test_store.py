"""The snapshot store's rules, checked against both stores so they can't drift apart.

The Postgres half runs when ``CASEFILE_DATABASE_URL`` points at a database (CI starts one;
locally, ``make db`` then ``make test-db``), and is skipped otherwise. Each test gets its
own Postgres schema, dropped afterwards, so tests never see each other's runs.
"""

from __future__ import annotations

import os
import uuid
from urllib.parse import quote

import pytest
from factories import investigated_state, new_state
from pydantic import ValidationError

from casefile.bounds import enter
from casefile.contracts import NodeName
from casefile.store import (
    DATABASE_URL_ENV,
    MemoryStore,
    PostgresStore,
    Run,
    Snapshot,
    SnapshotConflict,
    UnknownRun,
    latest,
)

DB_URL = os.environ.get(DATABASE_URL_ENV)


@pytest.fixture
def postgres():
    if not DB_URL:
        pytest.skip(f"needs {DATABASE_URL_ENV} (run `make db`, then `make test-db`)")
    import psycopg

    schema = f"test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(DB_URL, autocommit=True) as admin:
        admin.execute(f"create schema {schema}")
        sep = "&" if "?" in DB_URL else "?"
        store = PostgresStore(f"{DB_URL}{sep}options={quote(f'-c search_path={schema}')}")
        try:
            yield store
        finally:
            store.close()
            admin.execute(f"drop schema {schema} cascade")


@pytest.fixture(params=["memory", "postgres"])
def store(request):
    if request.param == "memory":
        return MemoryStore()
    return request.getfixturevalue("postgres")


def begin(store, run_id="clm-0001-aaaa") -> str:
    store.start_run(Run(run_id, "clm-0001", "scripted", f"/tmp/{run_id}.jsonl"))
    return run_id


def test_snapshots_come_back_exactly_and_in_order(store):
    run_id = begin(store)
    states = [new_state(), enter(new_state(), NodeName.SUPERVISOR), investigated_state()]
    for seq in (2, 0, 1):  # written out of order on purpose
        store.save(Snapshot(run_id, seq, states[seq], recording_offset=seq * 2))

    snaps = store.snapshots(run_id)
    assert [s.seq for s in snaps] == [0, 1, 2]
    assert [s.state for s in snaps] == states
    assert [s.recording_offset for s in snaps] == [0, 2, 4]
    assert latest(store, run_id).state == states[2]


def test_a_snapshot_number_cannot_be_written_twice(store):
    run_id = begin(store)
    store.save(Snapshot(run_id, 0, new_state()))
    with pytest.raises(SnapshotConflict):
        store.save(Snapshot(run_id, 0, investigated_state()))
    assert store.snapshots(run_id)[0].state == new_state()  # the first write stands


def test_a_run_id_cannot_be_reused(store):
    begin(store)
    with pytest.raises(SnapshotConflict):
        begin(store)


def test_unknown_runs_are_refused(store):
    with pytest.raises(UnknownRun):
        store.save(Snapshot("nope", 0, new_state()))
    with pytest.raises(UnknownRun):
        store.snapshots("nope")
    with pytest.raises(UnknownRun):
        store.run("nope")


def test_runs_are_listed_with_their_recording(store):
    a, b = begin(store, "clm-0001-aaaa"), begin(store, "clm-0001-bbbb")
    assert [r.run_id for r in store.runs()] == [a, b]
    assert store.run(a).recording == f"/tmp/{a}.jsonl"


def test_a_run_with_no_snapshots_has_no_latest(store):
    run_id = begin(store)
    with pytest.raises(UnknownRun):
        latest(store, run_id)


# --- Postgres only ------------------------------------------------------------------------


def test_postgres_keeps_queryable_columns_in_step_with_the_state(postgres):
    run_id = begin(postgres)
    state = enter(investigated_state(), NodeName.REVIEWER)
    postgres.save(Snapshot(run_id, 0, state, recording_offset=7))
    row = postgres._conn.execute(
        "select last_node, status, steps, usd, recording_offset, state->>'claim_id' "
        "from snapshots where run_id = %s",
        (run_id,),
    ).fetchone()
    assert row == ("reviewer", "running", 1, 0.0, 7, "clm-0001")


def test_a_snapshot_edited_into_an_impossible_state_cannot_be_loaded(postgres):
    run_id = begin(postgres)
    postgres.save(Snapshot(run_id, 0, investigated_state()))
    # Someone "fixes" a claim by hand: a payout far above the policy's ceiling.
    postgres._conn.execute(
        "update snapshots set state = jsonb_set(state, "
        "'{investigation,recommendation,payout_cents}', '99000000') where run_id = %s",
        (run_id,),
    )
    with pytest.raises(ValidationError, match="exceeds ceiling"):
        postgres.snapshots(run_id)
