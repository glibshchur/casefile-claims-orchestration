"""Small builders for valid contract objects, so each test changes only what it's testing."""

from __future__ import annotations

from datetime import UTC, date, datetime

from casefile.contracts import (
    Action,
    ClaimPacket,
    ClaimState,
    Coverage,
    CoverageKind,
    DateMeaning,
    Document,
    DocumentDate,
    DocumentKind,
    Extraction,
    Finding,
    FindingCode,
    HumanDecision,
    Investigation,
    LineItem,
    LineItemCategory,
    LossType,
    PolicyRecord,
    PolicyStatus,
    PriorClaim,
    Recommendation,
    ReviewDecision,
    ReviewIssue,
    ReviewIssueCode,
    ReviewTarget,
    ReviewVerdict,
    Severity,
    Vehicle,
)

CLAIM_ID = "clm-0001"


def packet() -> ClaimPacket:
    return ClaimPacket(
        claim_id=CLAIM_ID,
        received_at=datetime(2026, 11, 3, 9, 30, tzinfo=UTC),
        documents=(
            Document(doc_id="doc-fnol", kind=DocumentKind.FNOL, text="Rear-ended at a light."),
            Document(
                doc_id="doc-estimate",
                kind=DocumentKind.REPAIR_ESTIMATE,
                text="Bumper $1,200.00, labor $650.00. Total $1,850.00",
            ),
        ),
    )


def extraction(**overrides) -> Extraction:
    fields = dict(
        source_doc_ids=("doc-fnol", "doc-estimate"),
        policy_number="pol-77310",
        incident_date=date(2026, 11, 1),
        reported_date=date(2026, 11, 2),
        document_dates=(
            DocumentDate(doc_id="doc-fnol", meaning=DateMeaning.LOSS, date=date(2026, 11, 1)),
        ),
        loss_type=LossType.COLLISION,
        vehicle=Vehicle(vin="1HGCM82633A004352", year=2021, make="Honda", model="Civic"),
        incident_summary="Vehicle rear-ended while stopped at a red light.",
        estimate_line_items=(
            LineItem(
                description="Rear bumper", category=LineItemCategory.PARTS, amount_cents=120_000
            ),
            LineItem(description="Labor", category=LineItemCategory.LABOR, amount_cents=65_000),
        ),
        estimate_total_cents=185_000,
        missing_documents=(),
    )
    return Extraction(**(fields | overrides))


def policy(**overrides) -> PolicyRecord:
    fields = dict(
        record_id="rec-pol-77310",
        policy_number="pol-77310",
        holder_name="Dana Example",
        status=PolicyStatus.ACTIVE,
        effective_from=date(2026, 1, 1),
        effective_to=date(2027, 1, 1),
        coverages=(
            Coverage(kind=CoverageKind.COLLISION, limit_cents=1_000_000, deductible_cents=50_000),
        ),
    )
    return PolicyRecord(**(fields | overrides))


def prior_claims() -> tuple[PriorClaim, ...]:
    return (
        PriorClaim(
            record_id="rec-clm-0907",
            policy_number="pol-77310",
            incident_date=date(2025, 6, 14),
            loss_type=LossType.GLASS,
            paid_cents=30_000,
        ),
    )


def investigation(action: Action = Action.PAY, payout_cents: int | None = 135_000) -> Investigation:
    return Investigation(
        findings=(
            Finding(
                evidence=("rec-clm-0907",),
                code=FindingCode.FREQUENT_CLAIMS,
                severity=Severity.INFO,
                detail="One prior glass claim in 18 months; not a pattern.",
            ),
        ),
        recommendation=Recommendation(
            evidence=("doc-estimate", "rec-pol-77310"),
            rationale="Covered collision, estimate within limit, $500 deductible applied.",
            action=action,
            payout_cents=payout_cents,
        ),
    )


APPROVE = ReviewVerdict(
    notes="Extraction matches the documents; pay follows the rules.",
    issues=(),
    decision=ReviewDecision.APPROVE,
    send_back_to=None,
)

SEND_BACK = ReviewVerdict(
    notes="The payout ignores the deductible.",
    issues=(
        ReviewIssue(
            code=ReviewIssueCode.WRONG_AMOUNT,
            field="recommendation.payout_cents",
            detail="Deductible not applied.",
        ),
    ),
    decision=ReviewDecision.SEND_BACK,
    send_back_to=ReviewTarget.INVESTIGATOR,
)


def human_decision(approved: bool = True) -> HumanDecision:
    return HumanDecision(
        approver="adj-ksmith",
        approved=approved,
        decided_at=datetime(2026, 11, 3, 14, 0, tzinfo=UTC),
    )


def new_state() -> ClaimState:
    return ClaimState(claim_id=CLAIM_ID, packet=packet())


def investigated_state() -> ClaimState:
    """A state with extraction, records and an investigation: ready for review."""
    return new_state().evolve(
        extraction=extraction(),
        policy=policy(),
        prior_claims=prior_claims(),
        investigation=investigation(),
    )
