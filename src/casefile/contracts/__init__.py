"""Typed contracts, grouped by who writes them and how far they're trusted.

- packet:   submitted by the claimant and adjuster. Untrusted.
- records:  fetched by code from systems of record. Trusted.
- handoffs: produced by agents (and the human gate). Accepted only after validation.
- state:    the envelope that holds all three, with the invariants that bind them.
"""

from casefile.contracts.handoffs import (
    Action,
    DateMeaning,
    DocumentDate,
    Extraction,
    Finding,
    FindingCode,
    HumanDecision,
    Investigation,
    LineItem,
    LineItemCategory,
    Recommendation,
    ReviewDecision,
    ReviewIssue,
    ReviewIssueCode,
    ReviewTarget,
    ReviewVerdict,
    Settlement,
    Severity,
    Vehicle,
)
from casefile.contracts.packet import ClaimPacket, Document, DocumentKind
from casefile.contracts.records import (
    Coverage,
    CoverageKind,
    LossType,
    PolicyRecord,
    PolicyStatus,
    PriorClaim,
    coverage_kind_for,
)
from casefile.contracts.state import (
    SCHEMA_VERSION,
    BudgetLimits,
    ClaimState,
    HaltReason,
    NodeName,
    RunStatus,
    Usage,
)

__all__ = [
    "SCHEMA_VERSION",
    "Action",
    "BudgetLimits",
    "ClaimPacket",
    "ClaimState",
    "Coverage",
    "CoverageKind",
    "Document",
    "DocumentKind",
    "DateMeaning",
    "DocumentDate",
    "Extraction",
    "Finding",
    "FindingCode",
    "HaltReason",
    "HumanDecision",
    "Investigation",
    "LineItem",
    "LineItemCategory",
    "LossType",
    "NodeName",
    "PolicyRecord",
    "PolicyStatus",
    "PriorClaim",
    "Recommendation",
    "ReviewDecision",
    "ReviewIssue",
    "ReviewIssueCode",
    "ReviewTarget",
    "ReviewVerdict",
    "RunStatus",
    "Settlement",
    "Severity",
    "Usage",
    "Vehicle",
    "coverage_kind_for",
]
