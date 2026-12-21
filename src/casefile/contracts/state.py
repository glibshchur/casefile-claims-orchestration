"""The claim state: the one object every node reads and the store snapshots after every step.

The state is immutable. A node never edits it; it returns changes, and ``evolve`` builds a
new state and re-checks every invariant on the whole object. So an invalid state can't be
built, and each step leaves behind a complete, self-contained value to snapshot and replay.

The invariants below are the rules no model output may break, whatever it says:
citations must point at real documents and records, a payout can't exceed what the policy
and the estimate allow, and nothing completes without a recorded human decision.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, model_validator

from casefile.contracts.base import Contract, Identifier
from casefile.contracts.handoffs import (
    Action,
    Extraction,
    HumanDecision,
    Investigation,
    ReviewDecision,
    ReviewTarget,
    ReviewVerdict,
    Settlement,
)
from casefile.contracts.packet import ClaimPacket
from casefile.contracts.records import PolicyRecord, PriorClaim
from casefile.contracts.rules import payout_ceiling

SCHEMA_VERSION = 2


def _upgrade_from_v1(data: dict[str, Any]) -> dict[str, Any]:
    """Version 2 added an extraction's document_dates and a review's notes (steps 14 and 15).

    Snapshots stored before then still open: the dates become an empty list, since those
    extractions never recorded any, and each review says plainly that it had no notes.
    Nothing is invented. Replaying such a run needs the code it was recorded with.
    """
    data = dict(data, schema_version=2)
    if isinstance(data.get("extraction"), dict):
        data["extraction"] = {**data["extraction"], "document_dates": []}
    data["reviews"] = [
        {"notes": V1_REVIEW_NOTES, **r} if isinstance(r, dict) else r
        for r in data.get("reviews") or ()
    ]
    return data


V1_REVIEW_NOTES = "Reviewed before verdicts carried notes (schema version 1)."


class NodeName(StrEnum):
    SUPERVISOR = "supervisor"
    EXTRACTOR = "extractor"
    INVESTIGATOR = "investigator"
    REVIEWER = "reviewer"
    HUMAN_GATE = "human_gate"


class RunStatus(StrEnum):
    RUNNING = "running"
    AWAITING_HUMAN = "awaiting_human"  # paused at the gate; resumes when a person decides
    COMPLETED = "completed"  # a person approved or rejected the recommendation
    HALTED = "halted"  # a bound tripped; the claim goes to a human adjuster as-is


class HaltReason(StrEnum):
    MAX_STEPS = "max_steps"
    TOKEN_BUDGET = "token_budget"
    USD_BUDGET = "usd_budget"
    REVIEW_LOOP = "review_loop"
    INVALID_OUTPUT = "invalid_output"


class BudgetLimits(Contract):
    """Stored in the state, not read from config at run time.

    A replay has to run under the limits the original run had. If limits lived in config,
    raising a limit next month would make last month's snapshots replay differently.
    ``max_steps`` counts every node visit, supervisor included. The longest legitimate run is
    8 steps plus 6 per send-back (a send-back to the extractor redoes extraction, investigation
    and review, each behind a supervisor step), so 20 covers two send-backs. It is a backstop:
    in a correct run the loop guard (``max_send_backs``) always stops a loop first.
    Token and dollar defaults are placeholders until step 9 measures real runs.
    """

    max_steps: int = Field(default=20, ge=1)
    max_tokens: int = Field(default=60_000, ge=1)
    max_usd: float = Field(default=0.05, gt=0)
    max_send_backs: int = Field(default=2, ge=0)


class Usage(Contract):
    steps: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    usd: float = Field(default=0.0, ge=0)


class ClaimState(Contract):
    schema_version: Literal[2] = SCHEMA_VERSION
    claim_id: Identifier
    packet: ClaimPacket
    limits: BudgetLimits = BudgetLimits()
    usage: Usage = Usage()
    path: tuple[NodeName, ...] = ()

    # Written by agents (validated handoffs).
    extraction: Extraction | None = None
    investigation: Investigation | None = None
    reviews: tuple[ReviewVerdict, ...] = ()

    # Written by code from systems of record. None means "not fetched yet";
    # an empty tuple of prior claims means "fetched, and there are none".
    policy: PolicyRecord | None = None
    prior_claims: tuple[PriorClaim, ...] | None = None

    # Written by a person.
    human_decision: HumanDecision | None = None

    # Written by the claims-system adapter, only after a person approved.
    settlement: Settlement | None = None

    status: RunStatus = RunStatus.RUNNING
    halt_reason: HaltReason | None = None

    @model_validator(mode="before")
    @classmethod
    def _upgrade(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("schema_version") == 1:
            return _upgrade_from_v1(data)
        return data

    def evolve(self, **changes: Any) -> ClaimState:
        """Return a new state with ``changes`` applied, re-validated as a whole."""
        current = {name: getattr(self, name) for name in type(self).model_fields}
        return type(self).model_validate(current | changes)

    def evidence_ids(self) -> frozenset[str]:
        """Every id an agent may cite: packet documents plus records fetched so far."""
        ids = set(self.packet.doc_ids)
        if self.policy is not None:
            ids.add(self.policy.record_id)
        ids.update(c.record_id for c in self.prior_claims or ())
        return frozenset(ids)

    @property
    def last_review(self) -> ReviewVerdict | None:
        return self.reviews[-1] if self.reviews else None

    # --- invariants -------------------------------------------------------------------

    @model_validator(mode="after")
    def _invariants(self) -> ClaimState:
        self._check_identity()
        self._check_order()
        self._check_citations()
        self._check_payout()
        self._check_steps()
        self._check_status()
        self._check_settlement()
        return self

    def _check_settlement(self) -> None:
        # Nothing reaches the claims system without a person's approval, and what reaches it
        # is exactly what was approved: same action, same amount.
        if self.settlement is None:
            return
        if self.human_decision is None or not self.human_decision.approved:
            raise ValueError("a settlement needs an approving human decision")
        assert self.investigation is not None  # a decision needs one (_check_order)
        rec = self.investigation.recommendation
        if (self.settlement.action, self.settlement.payout_cents) != (rec.action, rec.payout_cents):
            raise ValueError("settlement differs from the approved recommendation")

    def _check_steps(self) -> None:
        # The step count can't drift from the path, and no state can hold a longer path than
        # its limit allows. A driver with a bug in its guard still can't build one.
        if self.usage.steps != len(self.path):
            raise ValueError("usage.steps must equal the number of nodes in the path")
        if len(self.path) > self.limits.max_steps:
            raise ValueError(f"path is longer than max_steps ({self.limits.max_steps})")

    def _check_identity(self) -> None:
        if self.packet.claim_id != self.claim_id:
            raise ValueError("packet belongs to a different claim")
        if (
            self.policy
            and self.extraction
            and self.policy.policy_number != (self.extraction.policy_number)
        ):
            raise ValueError("policy record fetched for a different policy number")

    def _check_order(self) -> None:
        if self.investigation is not None and self.extraction is None:
            raise ValueError("investigation before extraction")
        if self.reviews and self.investigation is None and not self._redoing_extraction():
            raise ValueError("review before investigation")
        if self.human_decision is not None and self.investigation is None:
            raise ValueError("human decision with nothing to decide on")

    def _redoing_extraction(self) -> bool:
        # A send-back to the extractor discards everything built on the old extraction:
        # records fetched for its policy number and the investigation that used its figures.
        # Until the investigator runs again, the claim has reviews but no investigation.
        last = self.last_review
        return (
            last is not None
            and last.decision is ReviewDecision.SEND_BACK
            and last.send_back_to is ReviewTarget.EXTRACTOR
        )

    def _check_citations(self) -> None:
        if self.extraction is not None:
            # The extractor only sees the packet, so it may only cite packet documents.
            cited = set(self.extraction.source_doc_ids)
            cited |= {d.doc_id for d in self.extraction.document_dates}
            unknown = cited - self.packet.doc_ids
            if unknown:
                raise ValueError(f"extraction cites unknown documents: {sorted(unknown)}")
        if self.investigation is not None:
            known = self.evidence_ids()
            cited = {i for f in self.investigation.findings for i in f.evidence}
            cited |= set(self.investigation.recommendation.evidence)
            unknown = cited - known
            if unknown:
                raise ValueError(f"investigation cites unknown evidence: {sorted(unknown)}")

    def _check_payout(self) -> None:
        if self.investigation is None:
            return
        rec = self.investigation.recommendation
        if rec.action is not Action.PAY:
            return
        assert self.extraction is not None  # guaranteed by _check_order
        ceiling = payout_ceiling(
            self.policy,
            self.extraction.loss_type,
            self.extraction.incident_date,
            self.extraction.estimate_total_cents,
        )
        assert rec.payout_cents is not None  # guaranteed by Recommendation
        if rec.payout_cents > ceiling:
            raise ValueError(f"payout {rec.payout_cents} exceeds ceiling {ceiling} (cents)")

    def _check_status(self) -> None:
        if (self.status is RunStatus.HALTED) != (self.halt_reason is not None):
            raise ValueError("a halt reason is set exactly when the run is halted")
        if (self.status is RunStatus.COMPLETED) != (self.human_decision is not None):
            raise ValueError("a run completes exactly when a human has decided")
        if self.status in (RunStatus.AWAITING_HUMAN, RunStatus.COMPLETED):
            # The gate is only reachable through a reviewer approval.
            last = self.last_review
            if last is None or last.decision is not ReviewDecision.APPROVE:
                raise ValueError("the human gate needs the reviewer's latest verdict to approve")
