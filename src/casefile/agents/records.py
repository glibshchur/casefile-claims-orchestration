"""Systems of record: where trusted facts about a policy come from.

The investigator never asks a model what the policy says. Code looks the policy up by the
number the extractor read, and the record goes into the state as trusted data. A model can
misread a document; it can't invent a policy, a coverage limit or a claims history.

In production this would call the policy admin system and the claims database. Here it is an
in-memory lookup filled from the eval cases, behind the same small interface.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from casefile.contracts import PolicyRecord, PriorClaim


class RecordsSource(Protocol):
    def policy(self, policy_number: str) -> PolicyRecord | None: ...

    def prior_claims(self, policy_number: str) -> tuple[PriorClaim, ...]: ...


class InMemoryRecords:
    def __init__(self, policies: Iterable[PolicyRecord], claims: Iterable[PriorClaim] = ()):
        self._policies = {p.policy_number: p for p in policies}
        self._claims = tuple(claims)

    def policy(self, policy_number: str) -> PolicyRecord | None:
        return self._policies.get(policy_number)

    def prior_claims(self, policy_number: str) -> tuple[PriorClaim, ...]:
        found = (c for c in self._claims if c.policy_number == policy_number)
        return tuple(sorted(found, key=lambda c: c.incident_date))
