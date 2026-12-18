"""The claim packet: what the claimant and the field adjuster submitted.

Trust level: untrusted input. Everything here was written by someone outside the insurer's
systems, and the claimant has a direct interest in the outcome. Agents read it; code never
takes a number from it without the investigator checking it against a system of record.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field, model_validator

from casefile.contracts.base import Contract, Identifier


class DocumentKind(StrEnum):
    FNOL = "fnol"  # first notice of loss: the claimant's report
    REPAIR_ESTIMATE = "repair_estimate"
    ADJUSTER_NOTES = "adjuster_notes"
    POLICE_REPORT = "police_report"


class Document(Contract):
    doc_id: Identifier
    kind: DocumentKind
    text: str = Field(min_length=1, max_length=20_000)


class ClaimPacket(Contract):
    claim_id: Identifier
    received_at: datetime
    documents: tuple[Document, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _doc_ids_unique(self) -> ClaimPacket:
        ids = [d.doc_id for d in self.documents]
        if len(ids) != len(set(ids)):
            raise ValueError("document ids in a packet must be unique")
        return self

    @property
    def doc_ids(self) -> frozenset[str]:
        return frozenset(d.doc_id for d in self.documents)
