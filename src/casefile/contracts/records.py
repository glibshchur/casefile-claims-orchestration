"""Records from the insurer's systems of record: the policy and prior claims.

Trust level: trusted. These are fetched by code through tool calls, never typed by a model.
That matters because the numbers that bound a payout (limit, deductible, whether the policy
was in force) come from here. A model can misread a PDF; it cannot misread a database row
it never touched.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum

from pydantic import model_validator

from casefile.contracts.base import Cents, Contract, Identifier


class LossType(StrEnum):
    COLLISION = "collision"
    WEATHER = "weather"
    THEFT = "theft"
    VANDALISM = "vandalism"
    GLASS = "glass"


class CoverageKind(StrEnum):
    COLLISION = "collision"
    COMPREHENSIVE = "comprehensive"


def coverage_kind_for(loss: LossType) -> CoverageKind:
    """Which coverage pays for a loss. Code, not model judgment: it's a policy rule."""
    return CoverageKind.COLLISION if loss is LossType.COLLISION else CoverageKind.COMPREHENSIVE


class PolicyStatus(StrEnum):
    ACTIVE = "active"
    LAPSED = "lapsed"
    CANCELLED = "cancelled"


class Coverage(Contract):
    kind: CoverageKind
    limit_cents: Cents
    deductible_cents: Cents


class PolicyRecord(Contract):
    record_id: Identifier
    policy_number: Identifier
    holder_name: str
    status: PolicyStatus
    effective_from: date
    effective_to: date
    coverages: tuple[Coverage, ...]

    @model_validator(mode="after")
    def _consistent(self) -> PolicyRecord:
        if self.effective_to <= self.effective_from:
            raise ValueError("policy must end after it starts")
        kinds = [c.kind for c in self.coverages]
        if len(kinds) != len(set(kinds)):
            raise ValueError("a policy lists each coverage kind at most once")
        return self

    def coverage(self, kind: CoverageKind) -> Coverage | None:
        return next((c for c in self.coverages if c.kind is kind), None)

    def in_force_on(self, day: date) -> bool:
        return self.status is PolicyStatus.ACTIVE and self.effective_from <= day < self.effective_to


class PriorClaim(Contract):
    record_id: Identifier
    policy_number: Identifier
    incident_date: date
    loss_type: LossType
    paid_cents: Cents
