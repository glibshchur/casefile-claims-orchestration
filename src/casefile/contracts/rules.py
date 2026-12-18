"""Business rules that decide what a payout may be. Pure functions, no model involved.

Kept in one place so the claim state (which refuses an illegal payout) and the eval's answer
key (which states the correct payout) can never disagree about the rule.
"""

from __future__ import annotations

from datetime import date

from casefile.contracts.records import LossType, PolicyRecord, coverage_kind_for


class PayoutBlocked(ValueError):
    """Raised when no payment is allowed at all, with the reason."""


def payout_ceiling(
    policy: PolicyRecord | None,
    loss_type: LossType,
    incident_date: date,
    estimate_total_cents: int | None,
) -> int:
    """The most this claim may pay, in cents: min(limit, estimate) - deductible."""
    if policy is None:
        raise PayoutBlocked("cannot recommend payment without a policy record")
    if not policy.in_force_on(incident_date):
        raise PayoutBlocked("cannot recommend payment: policy not in force on incident date")
    coverage = policy.coverage(coverage_kind_for(loss_type))
    if coverage is None:
        raise PayoutBlocked("cannot recommend payment: loss type not covered")
    if estimate_total_cents is None:
        raise PayoutBlocked("cannot recommend payment without a repair estimate")
    ceiling = min(coverage.limit_cents, estimate_total_cents) - coverage.deductible_cents
    if ceiling <= 0:
        raise PayoutBlocked("cannot recommend payment: estimate does not exceed the deductible")
    return ceiling
