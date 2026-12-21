"""The claims system: the insurer's system of record for what happens to a claim.

This is the one place anything leaves Casefile. A payout, a denial, a referral, a request for
documents: each is one write here, and every write passes the same check first. The claim
must be completed by a person who approved it. Nothing else in the code base can write: the
agents don't get a handle to this module, and a test checks no other module imports it.

The check doesn't trust the object it's handed. It re-validates the whole claim state from
scratch, so a state built with ``model_construct`` (which skips validation) or edited after
the fact can't slip an unapproved or oversized payout through.

Each claim is written at most once. A repeated write of the same thing returns the original
receipt, so retrying after a crash is safe; a different write for an already-written claim is
refused.

Here the claims system is simulated: a table in the same Postgres, or a dict for tests. In
production this module would call the real system's API, with the same check in front.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from casefile.contracts import ClaimState, RunStatus, Settlement


class NotApproved(PermissionError):
    """The claim has no approving human decision, so nothing may be written for it."""


class ClaimsConflict(RuntimeError):
    """This claim was already written with a different outcome."""


@dataclass(frozen=True)
class Instruction:
    """What gets written: the approved outcome, and who approved it."""

    claim_id: str
    run_id: str
    action: str
    payout_cents: int | None
    approver: str


def approved_instruction(state: ClaimState, run_id: str) -> Instruction:
    """The gate. Returns what may be written, or raises ``NotApproved``."""
    # Re-validated from plain data: every invariant of the state runs again here, whatever
    # route the object took to get here.
    state = ClaimState.model_validate(state.model_dump())
    decision = state.human_decision
    if state.status is not RunStatus.COMPLETED or decision is None:
        raise NotApproved(f"{state.claim_id} has no human decision (status {state.status})")
    if not decision.approved:
        raise NotApproved(f"{state.claim_id} was rejected by {decision.approver}")
    assert state.investigation is not None  # guaranteed: a decision needs one
    rec = state.investigation.recommendation
    return Instruction(
        state.claim_id, run_id, rec.action.value, rec.payout_cents, decision.approver
    )


class ClaimsSystem(Protocol):
    def write(self, state: ClaimState, run_id: str) -> Settlement:
        """Record an approved outcome. Raises ``NotApproved`` or ``ClaimsConflict``."""
        ...

    def writes(self) -> list[Instruction]: ...


def _new_reference() -> str:
    return f"cs-{uuid.uuid4().hex[:12]}"


class MemoryClaimsSystem:
    def __init__(self) -> None:
        self._written: dict[str, tuple[Instruction, Settlement]] = {}

    def write(self, state: ClaimState, run_id: str) -> Settlement:
        instruction = approved_instruction(state, run_id)
        if instruction.claim_id in self._written:
            previous, receipt = self._written[instruction.claim_id]
            if previous != instruction:
                raise ClaimsConflict(f"{instruction.claim_id} was already written differently")
            return receipt
        receipt = Settlement(
            reference=_new_reference(),
            action=instruction.action,
            payout_cents=instruction.payout_cents,
            written_at=datetime.now(UTC),
        )
        self._written[instruction.claim_id] = (instruction, receipt)
        return receipt

    def writes(self) -> list[Instruction]:
        return [instruction for instruction, _ in self._written.values()]


CLAIMS_SCHEMA = """
create table if not exists claims_system_writes (
    -- Stands in for the insurer's claims system. One row per claim, ever.
    claim_id      text primary key,
    reference     text not null unique,
    run_id        text not null,
    action        text not null,
    payout_cents  bigint,
    approver      text not null,
    written_at    timestamptz not null default now()
);
"""


class PostgresClaimsSystem:
    def __init__(self, url: str):
        import psycopg

        self._conn = psycopg.connect(url, autocommit=True)
        self._conn.execute(CLAIMS_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def write(self, state: ClaimState, run_id: str) -> Settlement:
        i = approved_instruction(state, run_id)
        # Insert if new; either way read back what is there. Two processes racing on the same
        # claim both end up with the one row that won.
        self._conn.execute(
            """
            insert into claims_system_writes
                (claim_id, reference, run_id, action, payout_cents, approver)
            values (%s, %s, %s, %s, %s, %s)
            on conflict (claim_id) do nothing
            """,
            (i.claim_id, _new_reference(), i.run_id, i.action, i.payout_cents, i.approver),
        )
        row = self._conn.execute(
            "select reference, run_id, action, payout_cents, approver, written_at "
            "from claims_system_writes where claim_id = %s",
            (i.claim_id,),
        ).fetchone()
        assert row is not None
        reference, run_id_, action, payout, approver, written_at = row
        if Instruction(i.claim_id, run_id_, action, payout, approver) != i:
            raise ClaimsConflict(f"{i.claim_id} was already written differently")
        return Settlement(
            reference=reference, action=action, payout_cents=payout, written_at=written_at
        )

    def writes(self) -> list[Instruction]:
        rows = self._conn.execute(
            "select claim_id, run_id, action, payout_cents, approver "
            "from claims_system_writes order by written_at"
        ).fetchall()
        return [Instruction(*row) for row in rows]
