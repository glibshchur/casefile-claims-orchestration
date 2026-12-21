"""What each node hands to the next.

Trust level: model output, accepted only after validation. These shapes double as the JSON
schemas the model is asked to fill, so two rules shape them:

1. Field order is generation order. A model writes JSON top to bottom, so evidence and
   reasoning come before the conclusion. A schema that asks for ``action`` first gets a
   decision followed by a justification written to fit it.
2. Closed vocabularies over prose. Findings and review issues are enums with a short
   bounded note. The next node, the loop guard and the eval can all match on the code;
   none of them has to parse a paragraph.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from casefile.contracts.base import Cents, Contract, Identifier, LongText, ShortText
from casefile.contracts.packet import DocumentKind
from casefile.contracts.records import LossType

# A non-empty list of ids that must exist in the claim (checked in state.ClaimState).
Evidence = Annotated[tuple[Identifier, ...], Field(min_length=1)]

# 17 characters, never I, O or Q: the standard VIN alphabet.
Vin = Annotated[str, StringConstraints(pattern=r"^[A-HJ-NPR-Z0-9]{17}$")]


# --- extractor -> supervisor ------------------------------------------------------------


class Vehicle(Contract):
    vin: Vin
    year: int = Field(ge=1950, le=2100)
    make: str = Field(min_length=1, max_length=40)
    model: str = Field(min_length=1, max_length=40)


class LineItemCategory(StrEnum):
    PARTS = "parts"
    LABOR = "labor"
    PAINT = "paint"
    OTHER = "other"


class LineItem(Contract):
    description: ShortText
    category: LineItemCategory
    amount_cents: Cents


class DateMeaning(StrEnum):
    LOSS = "loss"  # when the document says the loss happened
    REPORT = "report"  # when the loss was reported
    ESTIMATE = "estimate"  # when a repair estimate was written
    INSPECTION = "inspection"  # when the vehicle was inspected or brought in


class DocumentDate(Contract):
    """One date as one document states it. The model only reads dates; code compares them."""

    doc_id: Identifier
    meaning: DateMeaning
    date: date


class Extraction(Contract):
    """Facts as the documents state them. Not checked yet; that's the investigator's job."""

    source_doc_ids: Evidence
    policy_number: Identifier
    incident_date: date
    reported_date: date
    document_dates: tuple[DocumentDate, ...]
    loss_type: LossType
    vehicle: Vehicle
    incident_summary: LongText
    estimate_line_items: tuple[LineItem, ...]
    estimate_total_cents: Cents | None
    missing_documents: tuple[DocumentKind, ...]

    @model_validator(mode="after")
    def _estimate_absent_means_missing(self) -> Extraction:
        # An extractor that returns no total must say why: the estimate wasn't there.
        # Otherwise "None" could mean "missing" or "I gave up", and nobody downstream
        # can tell which.
        if (
            self.estimate_total_cents is None
            and DocumentKind.REPAIR_ESTIMATE not in self.missing_documents
        ):
            raise ValueError("no estimate total, but repair_estimate is not listed as missing")
        return self


# --- investigator -> supervisor ---------------------------------------------------------


class FindingCode(StrEnum):
    POLICY_NOT_IN_FORCE = "policy_not_in_force"
    NOT_COVERED = "not_covered"
    OVER_LIMIT = "over_limit"
    ESTIMATE_ABOVE_BENCHMARK = "estimate_above_benchmark"
    FREQUENT_CLAIMS = "frequent_claims"
    DATE_INCONSISTENCY = "date_inconsistency"
    VEHICLE_MISMATCH = "vehicle_mismatch"
    MISSING_DOCUMENT = "missing_document"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class Finding(Contract):
    evidence: Evidence
    code: FindingCode
    severity: Severity
    detail: ShortText


class Action(StrEnum):
    PAY = "pay"
    DENY = "deny"
    REFER_TO_SIU = "refer_to_siu"  # special investigations unit: suspected fraud
    REQUEST_DOCUMENTS = "request_documents"


class Recommendation(Contract):
    evidence: Evidence
    rationale: LongText
    action: Action
    payout_cents: Cents | None

    @model_validator(mode="after")
    def _payout_matches_action(self) -> Recommendation:
        if self.action is Action.PAY and not self.payout_cents:
            raise ValueError("a pay recommendation needs a payout above zero")
        if self.action is not Action.PAY and self.payout_cents is not None:
            raise ValueError(f"a {self.action.value} recommendation cannot carry a payout")
        return self


class Investigation(Contract):
    findings: tuple[Finding, ...]
    recommendation: Recommendation


# --- reviewer -> supervisor -------------------------------------------------------------


class ReviewIssueCode(StrEnum):
    UNSUPPORTED_BY_EVIDENCE = "unsupported_by_evidence"
    CONTRADICTS_EVIDENCE = "contradicts_evidence"
    MISSED_FINDING = "missed_finding"
    WRONG_AMOUNT = "wrong_amount"
    EXTRACTION_ERROR = "extraction_error"


class ReviewIssue(Contract):
    code: ReviewIssueCode
    field: str | None = Field(default=None, max_length=80)
    detail: ShortText


class ReviewTarget(StrEnum):
    EXTRACTOR = "extractor"
    INVESTIGATOR = "investigator"


class ReviewDecision(StrEnum):
    APPROVE = "approve"
    SEND_BACK = "send_back"


class ReviewVerdict(Contract):
    # First, so the reviewer works the claim through before it decides (rule 1 above). Without
    # a place to think, it thought inside an issue's detail and ran past that field's limit.
    notes: LongText
    issues: tuple[ReviewIssue, ...]
    decision: ReviewDecision
    send_back_to: ReviewTarget | None

    @model_validator(mode="after")
    def _decision_consistent(self) -> ReviewVerdict:
        if self.decision is ReviewDecision.APPROVE:
            if self.issues or self.send_back_to is not None:
                raise ValueError("an approval carries no issues and no send-back target")
        elif not self.issues or self.send_back_to is None:
            raise ValueError("a send-back names a target and at least one issue")
        return self


# --- human gate -> supervisor -----------------------------------------------------------


class HumanDecision(Contract):
    """Recorded by a person at the approval gate. The only way a claim reaches COMPLETED."""

    approver: Identifier
    approved: bool
    note: str | None = Field(default=None, max_length=600)
    decided_at: datetime


# --- claims system -> state ----------------------------------------------------------------


class Settlement(Contract):
    """The claims system's receipt for the one write a claim gets: what was recorded there.

    Only the claims-system adapter creates one, and only for a claim a person approved. The
    state checks it matches the approved recommendation exactly.
    """

    reference: Identifier  # the claims system's own id for the write
    action: Action
    payout_cents: Cents | None
    written_at: datetime
